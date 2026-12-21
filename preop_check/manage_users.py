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
import os
import sys
from pathlib import Path

from auth import (
    DEFAULT_USERS_FILE,
    hash_password,
    load_users,
    normalize_username,
    save_users,
    utc_now_iso,
    validate_password,
    validate_username,
)
import history


def _users_path(args: argparse.Namespace) -> Path:
    return Path(args.file)


def _load(path: Path) -> dict:
    if not path.exists():
        return {}
    return load_users(path)


def _read_password(args: argparse.Namespace) -> str:
    if args.password_stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        first = getpass.getpass("Новый пароль: ")
        second = getpass.getpass("Повторите пароль: ")
        if first != second:
            raise SystemExit("Пароли не совпадают")
        password = first
    return password


def cmd_set_password(args: argparse.Namespace) -> None:
    try:
        username = validate_username(args.username)
    except ValueError as exc:
        raise SystemExit(str(exc))
    path = _users_path(args)
    users = _load(path)
    password = _read_password(args)
    try:
        validate_password(password, username)
    except ValueError as exc:
        raise SystemExit(str(exc))
    previous = users.get(username, {})
    display_name = args.name if args.name is not None else previous.get("display_name", username)
    if not display_name.strip():
        display_name = username
    entry = dict(previous)
    entry.update({
        "display_name": display_name,
        "password_hash": hash_password(password),
    })
    entry.setdefault("created_at", utc_now_iso())
    entry.setdefault("role", "user")
    entry["password_changed_at"] = utc_now_iso()
    users[username] = entry
    save_users(users, path)
    print("Пароль установлен для пользователя {} ({}).".format(username, display_name))


def cmd_delete_user(args: argparse.Namespace) -> None:
    username = normalize_username(args.username)
    path = _users_path(args)
    users = _load(path)
    if username not in users:
        raise SystemExit("Пользователь не найден: " + username)
    if len(users) == 1:
        raise SystemExit("Нельзя удалить последнего пользователя")
    del users[username]
    save_users(users, path)
    try:
        removed = history.delete_user_history(username)
        if removed:
            print("Удалено записей истории: {}".format(removed))
    except Exception as exc:
        print("Предупреждение: не удалось очистить историю пользователя: {}".format(exc), file=sys.stderr)
    print("Пользователь удалён: " + username)


def cmd_list_users(args: argparse.Namespace) -> None:
    users = _load(_users_path(args))
    if not users:
        print("Пользователи не настроены")
        return
    for username in sorted(users):
        item = users[username]
        print("{}\t{}".format(username, item.get("display_name", "")))


def main() -> None:
    parser = argparse.ArgumentParser(description="Пользователи PreOpControl")
    parser.add_argument("--file", default=os.getenv("PREOP_USERS_FILE", DEFAULT_USERS_FILE),
                        help="путь к users.json (по умолчанию /var/lib/preop-check/auth/users.json)")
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
