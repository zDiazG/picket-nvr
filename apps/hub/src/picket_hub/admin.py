"""Administration from the host: python -m picket_hub.admin --config hub.toml <command>

  create-user NAME --role admin|viewer [--email ADDRESS]
                                         password read from the terminal, or PICKET_PASSWORD_FILE
  set-password NAME
  grant NAME CAMERA                      view_live and view_archive on one camera
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

from .access_journal import JournalError
from .auth import AccountError, Accounts, DEFAULT_GRANT
from .config import ConfigError, load
from .db import Database


def read_password(confirm: bool) -> str:
    path = os.environ.get("PICKET_PASSWORD_FILE")
    if path:
        return Path(path).read_text(encoding="utf-8").rstrip("\n")
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\n")
    first = getpass.getpass("Password: ")
    if confirm and getpass.getpass("Repeat: ") != first:
        raise AccountError("the passwords differ")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="picket_hub.admin", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--config", required=True)
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-user")
    create.add_argument("name")
    create.add_argument("--role", choices=("admin", "viewer"), default="viewer")
    create.add_argument("--display-name")
    create.add_argument("--email")
    sub.add_parser("set-password").add_argument("name")
    grant = sub.add_parser("grant")
    grant.add_argument("name")
    grant.add_argument("camera")
    args = parser.parse_args(argv)
    try:
        config = load(args.config)
        accounts = Accounts(Database(config.data_dir / "hub.sqlite3"), config.session)
        if args.command == "create-user":
            user = accounts.create_user(args.name, read_password(True), args.role, args.display_name,
                                        email=args.email)
            print(f"created {user.role} {user.user_name}")
        elif args.command == "set-password":
            accounts.set_password(args.name, read_password(True))
            print(f"password changed for {args.name}; its sessions were ended")
        else:
            if config.camera(args.camera) is None:
                raise AccountError("that camera is not in the configuration")
            accounts.grant(args.name, args.camera, DEFAULT_GRANT)
            print(f"granted {', '.join(DEFAULT_GRANT)} on {args.camera} to {args.name}")
    except (ConfigError, AccountError, JournalError) as exc:
        print(f"picket_hub.admin: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
