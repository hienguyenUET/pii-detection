#!/usr/bin/env python3
"""Quản lý tài khoản đăng nhập Admin UI (accounts.users). Mật khẩu hỏi qua getpass, không nhận từ tham số dòng lệnh.

    cd network
    uv run admin/users.py list
    uv run admin/users.py add <tên> --role admin|viewer
    uv run admin/users.py passwd <tên>
    uv run admin/users.py role <tên> admin|viewer
    uv run admin/users.py disable <tên>  |  enable <tên>
"""
import argparse
import getpass
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from proxy.envfile import ENV_FILE, load_env_file  # noqa: E402

load_env_file(ENV_FILE)

from admin.accounts import ROLES, Accounts  # noqa: E402


def ask_password() -> str:
    first = getpass.getpass("Mật khẩu (tối thiểu 12 ký tự): ")
    if first != getpass.getpass("Nhập lại: "):
        raise ValueError("hai lần nhập không khớp")
    return first


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Tài khoản Admin UI")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    add = sub.add_parser("add")
    add.add_argument("username")
    add.add_argument("--role", choices=ROLES, required=True)
    for name in ("passwd", "disable", "enable"):
        sub.add_parser(name).add_argument("username")
    role = sub.add_parser("role")
    role.add_argument("username")
    role.add_argument("role", choices=ROLES)
    args = parser.parse_args(argv)
    accounts = Accounts(key=b"-").open()  # CLI không cấp phiên: không cần khoá phiên
    try:
        if args.cmd == "list":
            for user in accounts.users():
                state = "khoá" if user["disabled"] else "mở"
                print(f"{user['username']:<24} {user['role']:<7} {state:<5} đăng nhập lần cuối: "
                      f"{user['last_login_at'] or '-'}")
        elif args.cmd == "add":
            accounts.add(args.username, ask_password(), args.role)
            print(f"đã tạo {args.username} ({args.role})")
        elif args.cmd == "passwd":
            accounts.set_password(args.username, ask_password())
            print(f"đã đổi mật khẩu {args.username}; phiên cũ hết hiệu lực")
        elif args.cmd == "role":
            accounts.set_role(args.username, args.role)
            print(f"{args.username}: {args.role}")
        else:
            accounts.set_disabled(args.username, args.cmd == "disable")
            print(f"{args.username}: {'khoá' if args.cmd == 'disable' else 'mở'}")
    except ValueError as error:
        print(f"lỗi: {error}", file=sys.stderr)
        return 1
    finally:
        accounts.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
