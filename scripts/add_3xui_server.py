#!/usr/bin/env python3
"""Влить фрагмент записи нового xray-сервера в vault-словарь и запушить.

Руками, после первого деплоя: роль генерирует значения нового хоста и
оставляет фрагмент на эталонной машине (configs/new-<host>-fragment.yml);
этот скрипт вливает его в three_ui_servers (inventory/group_vars/vps/secrets.yml,
сабмодуль inventory), коммитит и пушит инвентарь, затем пинит его в основном
репозитории и пушит основной. Сам роль vault и git не трогает.

Плейнтекст существует секунды: расшифровка во временный файл, мерж,
шифрование обратно. Пароль vault - из ansible.cfg репозитория, флагами его
не дублировать (иначе ansible видит два vault-id "default" и падает).

Запуск на эталонной машине (moro), нужен python с PyYAML (venv ansible):
    <python-ansible> scripts/add_3xui_server.py <domain_name> <fragment.yml>
"""
import os
import subprocess
import sys
import tempfile

import yaml

REPO = "/Users/m/code/ansible"
INVENTORY = os.path.join(REPO, "inventory")          # submodule
SECRETS_REL = "group_vars/vps/secrets.yml"           # inside the submodule
SECRETS = os.path.join(INVENTORY, SECRETS_REL)


def run(cmd, **kw):
    return subprocess.run(cmd, check=True, cwd=REPO, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True, **kw)


def main():
    if len(sys.argv) != 3:
        sys.exit("usage: add_3xui_server.py <domain_name> <fragment.yml>")
    domain, fragment = sys.argv[1], sys.argv[2]

    inv = ["git", "-C", INVENTORY]
    # submodule checkouts are detached HEAD: no `git pull` here, fetch + rebase
    run(inv + ["fetch", "-q", "origin", "main"])

    with open(fragment) as fh:
        entry = yaml.safe_load(fh)

    # vault roundtrip: расшифровали во временный файл, обновили, зашифровали
    with tempfile.NamedTemporaryFile("w+", dir=REPO, suffix=".yml", delete=False) as tmp:
        tmppath = tmp.name
    try:
        run(["ansible-vault", "decrypt", "--output", tmppath, SECRETS])
        with open(tmppath) as fh:
            data = yaml.safe_load(fh) or {}
        if domain in data.setdefault("three_ui_servers", {}):
            sys.exit(f"{domain} is already in three_ui_servers - refusing to overwrite")
        data["three_ui_servers"][domain] = entry
        with open(tmppath, "w") as fh:
            yaml.safe_dump(data, fh, allow_unicode=True, default_flow_style=False, sort_keys=True)
        run(["ansible-vault", "encrypt", "--encrypt-vault-id", "default", tmppath])
        os.chmod(tmppath, 0o644)
        os.replace(tmppath, SECRETS)
    finally:
        if os.path.exists(tmppath):
            os.unlink(tmppath)
    os.unlink(fragment)

    # инвентарь (сабмодуль): коммит точным pathspec поверх origin/main, пуш
    run(inv + ["add", "--", SECRETS_REL])
    run(inv + ["commit", "-m", f"vpnserver: register {domain} in the vault dict", "--", SECRETS_REL])
    run(inv + ["rebase", "--autostash", "FETCH_HEAD"])
    run(inv + ["push", "origin", "HEAD:main"])

    # основной репозиторий: пин на новый коммит инвентаря и пуш
    run(["git", "pull", "--rebase", "--autostash", "origin", "main"])
    run(["git", "add", "--", "inventory"])
    run(["git", "commit", "-m", f"pin inventory ({domain} registered)", "--", "inventory"])
    run(["bash", "scripts/check-submodules.sh"])
    run(["git", "push", "origin", "HEAD:main"])
    print(f"merged, committed and pushed: {domain}")


if __name__ == "__main__":
    main()
