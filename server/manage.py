"""Operator CLI for the hosted server: ``python -m server.manage``.

Accounts are created here, by the operator, from the command line. There is no
public sign-up endpoint.
"""

from __future__ import annotations

import argparse
import getpass
import sqlite3
import sys
from typing import Callable

from . import auth, db
from .config import load_config

PasswordReader = Callable[[], str]


def _stdin_password() -> str:
    line = sys.stdin.readline()
    if not line:
        raise EOFError("no password on stdin")
    return line.rstrip("\r\n")


def _prompt_twice(reader: PasswordReader) -> str:
    first = reader()
    second = reader()
    if first != second:
        raise ValueError("passwords do not match")
    auth.validate_password(first)
    return first


def _getpass_reader(prompt: str) -> PasswordReader:
    return lambda: getpass.getpass(prompt)


def _add_user(
    conn: sqlite3.Connection, username: str, password: str
) -> int:
    existing = db.get_user_by_username(conn, username)
    if existing is not None:
        print(f"user already exists: {username}", file=sys.stderr)
        return 1
    db.create_user(conn, username, auth.hash_password(password))
    print(f"created user {username}")
    return 0


def _change_password(
    conn: sqlite3.Connection, username: str, password: str
) -> int:
    user = db.get_user_by_username(conn, username)
    if user is None:
        print(f"no such user: {username}", file=sys.stderr)
        return 1
    user_id = int(user["id"])
    db.set_password(conn, user_id, auth.hash_password(password))
    db.delete_user_sessions(conn, user_id)
    db.revoke_user_api_tokens(conn, user_id)
    print(f"password changed for {username}")
    return 0


def _list_users(conn: sqlite3.Connection) -> int:
    for row in db.list_users(conn):
        print(f"{row['username']}\t{row['created_at']}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m server.manage",
        description="Manage hosted Myna accounts.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    adduser = subparsers.add_parser("adduser", help="create an account")
    adduser.add_argument("username")
    adduser.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the password as one line from stdin instead of prompting",
    )

    passwd = subparsers.add_parser("passwd", help="change an account's password")
    passwd.add_argument("username")

    subparsers.add_parser("users", help="list accounts")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    username = getattr(args, "username", "").strip()
    if args.command in ("adduser", "passwd") and not username:
        print("username must not be empty", file=sys.stderr)
        return 2

    config = load_config()
    config.ensure_dirs()
    conn = db.connect(config.db_path)
    try:
        db.init_db(conn)
        if args.command == "users":
            return _list_users(conn)

        try:
            if getattr(args, "password_stdin", False):
                password = _stdin_password()
                auth.validate_password(password)
            else:
                password = _prompt_twice(_getpass_reader("Password: "))
        except (ValueError, EOFError) as exc:
            print(f"{exc}", file=sys.stderr)
            return 2

        if args.command == "adduser":
            return _add_user(conn, username, password)
        return _change_password(conn, username, password)
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
