"""watchpost-deploy pki init|request|sign|install|revoke."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .host import Host
from .pki import NODE_DAYS_DEFAULT, CA_DAYS_DEFAULT, Pki, PkiError, ROLES
from .runner import HelperRunner, RunnerError


def default_ca_dir() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "watchpost-ca"


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="watchpost-deploy pki", description="Internal CA (ADR-0005).")
    sub = p.add_subparsers(dest="action", required=True)
    init = sub.add_parser("init", help="create the CA on the admin machine")
    init.add_argument("--ca-dir", type=Path, default=None)
    init.add_argument("--days", type=int, default=CA_DAYS_DEFAULT)
    req = sub.add_parser("request", help="on the node: create its key and a signing request")
    req.add_argument("--role", required=True, choices=ROLES)
    req.add_argument("--node-id", required=True)
    req.add_argument("--dns", action="append", default=[], metavar="NAME",
                     help="also carry this DNS name, normally the tailnet device name; repeatable")
    req.add_argument("--pki-dir", type=Path, default=None, help="default: <state dir>/pki")
    sign = sub.add_parser("sign", help="on the admin machine: sign a request")
    sign.add_argument("--csr", type=Path, required=True)
    sign.add_argument("--ca-dir", type=Path, default=None)
    sign.add_argument("--days", type=int, default=NODE_DAYS_DEFAULT)
    sign.add_argument("--out", type=Path)
    inst = sub.add_parser("install", help="on the node: verify and install key, certificate and CA certificate")
    inst.add_argument("--cert", type=Path, required=True)
    inst.add_argument("--ca-cert", type=Path, required=True)
    inst.add_argument("--revoked", type=Path, help="revocation list to check and install")
    inst.add_argument("--pki-dir", type=Path, default=None)
    inst.add_argument("--etc-dir", default="/etc/watchpost")
    inst.add_argument("--helper")
    inst.add_argument("--state-dir", type=Path)
    inst.add_argument("--non-interactive", action="store_true")
    rev = sub.add_parser("revoke", help="on the admin machine: add a certificate to the deny list")
    rev.add_argument("--ca-dir", type=Path, default=None)
    rev.add_argument("--serial", type=int)
    rev.add_argument("--role", choices=ROLES)
    rev.add_argument("--node-id")
    rev.add_argument("--reason", default="unspecified")
    return p


def main(argv: list[str], host: Host | None = None, pki: Pki | None = None, runner=None) -> int:
    from .cli import default_state_dir, find_helper
    args = parser().parse_args(argv)
    host = host or Host()
    pki = pki or Pki(host)
    state_dir = getattr(args, "state_dir", None) or default_state_dir(None, host.euid())
    node_pki = (getattr(args, "pki_dir", None) or state_dir / "pki")
    try:
        if args.action == "init":
            ca_dir = args.ca_dir or default_ca_dir()
            crt = pki.init(ca_dir, args.days)
            print(f"CA created in {ca_dir}; its key stays on this machine (mode 0600). CA certificate: {crt}")
        elif args.action == "request":
            key, csr = pki.request(node_pki, args.role, args.node_id, tuple(args.dns))
            print(f"key written to {key} (never copy it); signing request: {csr}")
        elif args.action == "sign":
            out = pki.sign(args.ca_dir or default_ca_dir(), args.csr, args.out, args.days,
                           node_markers=(state_dir / "pki" / "node.marker",))
            print(f"certificate: {out}")
        elif args.action == "install":
            runner = runner or HelperRunner(find_helper(args.helper), state_dir / "staging",
                                            non_interactive=args.non_interactive, euid=host.euid())
            runner.check_access()
            role, node_id = pki.install(runner, node_pki, args.cert, args.ca_cert, args.revoked, args.etc_dir)
            print(f"installed certificate for {role}:{node_id} under {args.etc_dir}")
        else:
            added = pki.revoke(args.ca_dir or default_ca_dir(), args.serial, args.role, args.node_id, args.reason)
            ca_dir = args.ca_dir or default_ca_dir()
            print(f"revoked serial(s): {', '.join(map(str, added)) or 'none new'}; "
                  f"distribute {ca_dir / 'revoked.json'} with the descriptor and pass it to pki install --revoked")
    except (PkiError, RunnerError) as exc:
        print(f"watchpost-deploy pki: {exc}", file=sys.stderr)
        return 2
    return 0
