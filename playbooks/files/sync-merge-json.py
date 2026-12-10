#!/usr/bin/env python3
"""Поключевой merge двух JSON-файлов настроек (Cursor settings.json и др.).

Использование: sync-merge-json.py <auth> <secondary>

auth      — приоритетный файл (moro / роль);
secondary — подчинённый (citrus / живой файл приёмника).

Семантика (инцидент 2026-09-17: файл-уровневый pull затирал ключи плагинов):
- объединение множеств ключей на всех уровнях;
- конфликт значения → auth побеждает;
- ключи только у secondary — СОХРАНЯЮТСЯ (едут к auth);
- удаления не синкаются (как во всей схеме);
- массивы/скаляры у обоих → auth.

Оба файла перезаписываются одинаковым каноничным JSON (Cursor его принимает),
через временный файл с переименованием: прерванная запись не оставит половину.
Файлы парсятся так, как их читает Cursor: комментарии, хвостовые и пропущенные
запятые допустимы, содержимое строк не трогается. Не разобралось — merge
пропускается с ошибкой в stderr, файлы не трогаются (безопасный отказ, rc=1).

Только стандартная библиотека: скрипт ездит на оба мака (python 3.9 и 3.15).
"""
import json
import os
import shutil
import sys

_WS = " \t\r\n\f\v\ufeff"


def _no_const(name):
    # NaN/Infinity python принимает, Cursor — нет: безопасный отказ
    raise ValueError(f"недопустимая константа {name}")


def tolerant_loads(text):
    """Строгий JSON; не вышло — толерантный разбор. Исключение = не разобралось."""
    try:
        return json.loads(text, parse_constant=_no_const)
    except json.JSONDecodeError:
        pass
    return _Parser(_tokenize(text)).parse()


# Токены: ("str", значение) / ("num", значение) / ("lit", значение) / ("{"|"}"|"["|"]"|":", ...)
# и ("end", None). Запятые не токенизируются вовсе: так и хвостовые, и пропущенные
# запятые получаются сами собой. Комментарии выкидываются, строки — до декодирования
# json.loads-ом — не расчленяются: «//» внутри «https://…» остаётся на месте
# (прежняя регулярка резала его, и merge всегда заканчивался SKIP).
def _tokenize(text):
    toks = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in _WS:
            i += 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                raise ValueError("незакрытый комментарий /*")
            i = j + 2
        elif c == '"':
            j = i + 1
            while True:
                if j >= n:
                    raise ValueError("незакрытая строка")
                if text[j] == "\\":
                    j += 2
                    continue
                if text[j] == '"':
                    break
                j += 1
            toks.append(("str", json.loads(text[i : j + 1])))
            i = j + 1
        elif c in "-0123456789":
            j = i
            while j < n and (text[j] in "+-.eE" or text[j].isdigit()):
                j += 1
            toks.append(("num", json.loads(text[i:j])))
            i = j
        elif text.startswith("true", i):
            toks.append(("lit", True))
            i += 4
        elif text.startswith("false", i):
            toks.append(("lit", False))
            i += 5
        elif text.startswith("null", i):
            toks.append(("lit", None))
            i += 4
        elif c in "{}[]:":
            toks.append((c, c))
            i += 1
        elif c == ",":
            i += 1
        else:
            raise ValueError(f"неожиданный символ {c!r} на позиции {i}")
    toks.append(("end", None))
    return toks


class _Parser:
    def __init__(self, toks):
        self.toks = toks
        self.i = 0

    def peek(self):
        return self.toks[self.i][0]

    def take(self, kind=None):
        tok = self.toks[self.i]
        if kind is not None and tok[0] != kind:
            raise ValueError(f"ожидался {kind}, получен {tok[0]}")
        self.i += 1
        return tok[1]

    def parse(self):
        value = self.value()
        if self.peek() != "end":
            raise ValueError("мусор после значения")
        return value

    def value(self):
        kind = self.peek()
        if kind == "{":
            return self.obj()
        if kind == "[":
            return self.arr()
        if kind in ("str", "num", "lit"):
            return self.take()
        raise ValueError(f"ожидалось значение, получен {kind}")

    def obj(self):
        self.take("{")
        out = {}
        while self.peek() != "}":
            key = self.take("str")
            self.take(":")
            out[key] = self.value()
        self.take("}")
        return out

    def arr(self):
        self.take("[")
        out = []
        while self.peek() != "]":
            out.append(self.value())
        self.take("]")
        return out


def merge(a, b):
    """union ключей; конфликт → a (auth)."""
    if isinstance(a, dict) and isinstance(b, dict):
        out = dict(a)
        for k, v in b.items():
            out[k] = merge(a[k], v) if k in a else v
        return out
    return a


def write(path, text):
    """Атомарная запись: тот же каталог, тот же режим файла."""
    tmp = f"{path}.tmp-{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)
    shutil.copymode(path, tmp)
    os.replace(tmp, path)


def main():
    pa, pb = sys.argv[1], sys.argv[2]
    try:
        a = tolerant_loads(open(pa, encoding="utf-8").read()) if os.path.exists(pa) else None
        b = tolerant_loads(open(pb, encoding="utf-8").read()) if os.path.exists(pb) else None
    except Exception as e:  # noqa: BLE001 — безопасный отказ
        print(f"SKIP: не распарсился JSON ({e}); файлы не тронуты", file=sys.stderr)
        sys.exit(1)
    if a is None and b is None:
        print("SKIP: оба файла отсутствуют", file=sys.stderr)
        sys.exit(1)
    merged = merge(a, b) if (a is not None and b is not None) else (a if a is not None else b)
    text = json.dumps(merged, ensure_ascii=False, indent=4) + "\n"
    canonical = json.dumps(merged, ensure_ascii=False, sort_keys=True)
    for p, orig in ((pa, a), (pb, b)):
        if orig is None or json.dumps(orig, ensure_ascii=False, sort_keys=True) != canonical:
            write(p, text)
            print(f"MERGED {p}")
        else:
            print(f"unchanged {p}")


if __name__ == "__main__":
    main()
