#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Управление пользователями веб-приложения.

Запускать на сервере от root:
  python preop_check/manage_users.py set-password admin
  python preop_check/manage_users.py set-password врач --name "Иванова А. И."
  printf '%s\n' 'новый-пароль' | python preop_check/manage_users.py set-password admin --password-stdin
  python preop_check/manage_users.py list-users
  python preop_check/manage_users.py delete-user имя
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
from pathlib import Path

from auth import DEFAULT_USERS_FILE, hash_password

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")


def _users_path(args: argparse.Namespace) -> Path:
    return Path(args.file)


def _load(path: Path) -> dict:
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data.get("users"), dict):
            data["users"] = {}
        return data
    return {"users": {}}


def _save(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o640)
    try:
        import grp  # только Unix; на Windows модуля нет
        gid = grp.getgrnam("preop").gr_gid
        if os.geteuid() == 0:
            os.chown(tmp, 0, gid)
    except (ImportError, KeyError, AttributeError):
        pass
    os.replace(tmp, path)


def _read_password(args: argparse.Namespace) -> str:
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        first = getpass.getpass("Новый пароль: ")
        second = getpass.getpass("Повторите пароль: ")
        if first != second:
            raise SystemExit("Пароли не совпадают")
        password = first
    if len(password) < 12:
        raise SystemExit("Пароль должен содержать не менее 12 символов")
    if len(password) > 1024:
        raise SystemExit("Пароль слишком длинный")
    return password


def cmd_set_password(args: argparse.Namespace) -> None:
    username = args.username.strip().lower()
    if not USERNAME_RE.match(username):
        raise SystemExit("Логин: 3–32 символа, только латиница в нижнем регистре, цифры, . _ -")
    path = _users_path(args)
    data = _load(path)
    password = _read_password(args)
    previous = data["users"].get(username, {})
    display_name = args.name if args.name is not None else previous.get("display_name", username)
    data["users"][username] = {
        "display_name": display_name,
        "password_hash": hash_password(password),
    }
    _save(path, data)
    print("Пароль установлен для пользователя {} ({}).".format(username, display_name))


def cmd_delete_user(args: argparse.Namespace) -> None:
    username = args.username.strip().lower()
    path = _users_path(args)
    data = _load(path)
    if username not in data["users"]:
        raise SystemExit("Пользователь не найден: " + username)
    if len(data["users"]) == 1:
        raise SystemExit("Нельзя удалить последнего пользователя")
    del data["users"][username]
    _save(path, data)
    print("Пользователь удалён: " + username)


def cmd_list_users(args: argparse.Namespace) -> None:
    data = _load(_users_path(args))
    if not data["users"]:
        print("Пользователи не настроены")
        return
    for username in sorted(data["users"]):
        item = data["users"][username]
        print("{}\t{}".format(username, item.get("display_name", "")))


def main() -> None:
    parser = argparse.ArgumentParser(description="Пользователи PreOpControl")
    parser.add_argument("--file", default=os.getenv("PREOP_USERS_FILE", DEFAULT_USERS_FILE),
                        help="путь к users.json (по умолчанию /etc/preop-check/users.json)")
    sub = parser.add_subparsers(dest="command", required=True)

    p_set = sub.add_parser("set-password", help="создать пользователя или сменить пароль")
    p_set.add_argument("username")
    p_set.add_argument("--name", help="отображаемое имя")
    p_set.add_argument("--password-stdin", action="store_true",
                       help="прочитать пароль из stdin (для автоматизации)")
    p_set.set_defaults(func=cmd_set_password)

    p_del = sub.add_parser("delete-user", help="удалить пользователя")
    p_del.add_argument("username")
    p_del.set_defaults(func=cmd_delete_user)

    p_list = sub.add_parser("list-users", help="показать пользователей")
    p_list.set_defaults(func=cmd_list_users)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
