"""Command line: picket-deploy preflight|plan|apply|status."""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
from pathlib import Path

from . import apply as apply_module
from . import plan as plan_module
from . import bootstrap as bootstrap_module
from . import preflight, status
from . import upgrade as upgrade_module
from . import backups as backups_module
from .descriptor import ROLES, DescriptorError, load
from .host import Host, HostAccessError
from .runner import INSTALLED_HELPER, HelperRunner, PrintRunner, RunnerError, sudoers_rule

DEFAULT_DESCRIPTOR = Path("/etc/picket/host.toml")
SIBLING_HELPER = Path(__file__).resolve().parent.parent / "picket-root-helper"


def default_state_dir(desc_value: str | None, euid: int) -> Path:
    if desc_value:
        return Path(desc_value)
    if euid == 0:
        return Path("/var/lib/picket/deploy")
    base = os.environ.get("XDG_STATE_HOME") or str(Path.home() / ".local" / "state")
    return Path(base) / "picket-deploy"


def find_helper(explicit: str | None) -> str:
    if explicit:
        return explicit
    return shutil.which("picket-root-helper") or str(SIBLING_HELPER)


def trusted_helper_problem(path: Path) -> str | None:
    """Why `path` cannot be named in a sudoers rule, or None. The file and each directory above it
    must be owned by root and not writable by group or others, so the deploying user cannot replace it."""
    for node in (path, *path.parents):
        try:
            info = node.stat()
        except OSError as exc:
            return f"{node} cannot be checked ({exc.strerror or type(exc).__name__})"
        if info.st_uid != 0:
            return f"{node} is not owned by root"
        if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
            return f"{node} is writable by group or others"
    return None


def print_sudoers(helper: str | None, owner_check=trusted_helper_problem) -> int:
    """Print the one sudoers rule, which always names INSTALLED_HELPER. Refuse any other helper path,
    and print nothing when the installed file or a directory above it is not root-owned."""
    if helper is not None and os.path.abspath(helper) != INSTALLED_HELPER:
        print(f"picket-deploy: --print-sudoers names only {INSTALLED_HELPER}; refusing {helper}", file=sys.stderr)
        return apply_module.EXIT_REFUSED
    problem = owner_check(Path(INSTALLED_HELPER))
    if problem:
        print(f"picket-deploy: refusing the sudoers rule: {problem}", file=sys.stderr)
        return apply_module.EXIT_REFUSED
    print(sudoers_rule(INSTALLED_HELPER))
    return 0


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="picket-deploy", description="Deploy a Picket role from a host descriptor.")
    p.add_argument("command", choices=["preflight", "plan", "apply", "status", "bootstrap", "upgrade", "rollback", "backup", "restore"])
    p.add_argument("-d", "--descriptor", type=Path, default=DEFAULT_DESCRIPTOR, help="host descriptor (TOML)")
    p.add_argument("--role", choices=ROLES, help="role to converge; needed when the descriptor lists more than one")
    p.add_argument("--state-dir", type=Path, help="deploy state directory (lock, history, staging)")
    p.add_argument("--helper", help="path of picket-root-helper")
    p.add_argument("--install-missing", action="store_true", help="install missing essential packages when manage_packages is false")
    p.add_argument("--non-interactive", action="store_true", help="use sudo -n and never wait for a password")
    p.add_argument("--print-root-commands", action="store_true", help="print the privileged steps as a script and change nothing")
    p.add_argument("--print-sudoers", action="store_true", help="bootstrap: print the one sudoers rule unattended runs need")
    p.add_argument("--yes", action="store_true", help="rollback: confirm that state written since the upgrade is discarded")
    p.add_argument("--online", action="store_true", help="backup: allow it while the unit runs")
    p.add_argument("--media-camera", help="backup, storage only: copy this camera's media for the range below")
    p.add_argument("--media-start", help="backup: range start, UTC with a zone, e.g. 2026-12-05T10:00:00Z")
    p.add_argument("--media-end", help="backup: range end, exclusive, UTC with a zone")
    p.add_argument("--archive", help="restore: absolute path of the backup archive")
    p.add_argument("--replace", action="store_true", help="restore: move existing state and configuration aside")
    p.add_argument("--health-timeout", type=float, default=30, help="seconds to wait for a healthy unit after a start")
    p.add_argument("--start", action="store_true", help="also start the unit")
    return p


def main(argv: list[str] | None = None, host: Host | None = None) -> int:
    try:
        return _main(argv, host)
    except HostAccessError as exc:
        print(f"picket-deploy: {exc}; run this command with sudo", file=sys.stderr)
        return apply_module.EXIT_REFUSED


def _main(argv: list[str] | None = None, host: Host | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "pki":
        from . import pki_cli
        return pki_cli.main(argv[1:], host)
    args = parser().parse_args(argv)
    host = host or Host()
    if args.command == "bootstrap" and args.print_sudoers:
        return print_sudoers(args.helper)
    try:
        desc = load(args.descriptor, args.role)
    except DescriptorError as exc:
        print(f"picket-deploy: descriptor: {exc}", file=sys.stderr)
        return apply_module.EXIT_REFUSED

    if args.command == "preflight":
        checks = preflight.run(desc, host, install_missing=desc.manage_packages or args.install_missing)
        print(preflight.render(checks))
        return apply_module.EXIT_REFUSED if preflight.has_errors(checks) else 0
    if args.command == "plan":
        items = plan_module.build(desc, host, plan_module.choose_instance_id(desc, host), start=args.start)
        print(plan_module.render(desc, items))
        return 0
    if args.command == "status":
        print("\n".join(status.collect(desc, host, args.state_dir or default_state_dir(desc.deploy_state_dir, host.euid()))))
        return 0

    state_dir = (args.state_dir or default_state_dir(desc.deploy_state_dir, host.euid())).absolute()
    if args.command == "bootstrap":
        return _bootstrap(args, desc, host, state_dir)
    if args.command in ("upgrade", "rollback", "backup", "restore"):
        return _lifecycle(args, desc, host, state_dir)
    if args.print_root_commands:
        runner = PrintRunner("picket-root-helper")
        code = apply_module.run(desc, host, runner, state_dir, install_missing=args.install_missing,
                                start=args.start, print_only=True, out=lambda m: print(m, file=sys.stderr))
        if code == 0:
            print(runner.script(), end="")
        return code
    runner = HelperRunner(find_helper(args.helper), state_dir / "staging", non_interactive=args.non_interactive,
                          euid=host.euid())
    return apply_module.run(desc, host, runner, state_dir, install_missing=args.install_missing, start=args.start)


def _bootstrap(args, desc, host, state_dir) -> int:
    out = lambda m: print(m, file=sys.stderr)  # noqa: E731
    if args.print_root_commands:
        runner = PrintRunner("picket-root-helper")
        code = bootstrap_module.run(desc, host, runner, state_dir, install_missing=args.install_missing,
                                    non_interactive=True, print_only=True, out=out)
        if code == 0:
            print(runner.script(), end="")
        return code
    runner = HelperRunner(find_helper(args.helper), state_dir / "staging", non_interactive=args.non_interactive,
                          euid=host.euid())
    return bootstrap_module.run(desc, host, runner, state_dir, install_missing=args.install_missing,
                                non_interactive=args.non_interactive, out=out)


def _lifecycle(args, desc, host, state_dir) -> int:
    out = lambda m: print(m, file=sys.stderr)  # noqa: E731
    if args.print_root_commands:
        out(f"{args.command}: --print-root-commands is not available; the steps depend on the running system")
        return apply_module.EXIT_REFUSED
    runner = HelperRunner(find_helper(args.helper), state_dir / "staging", non_interactive=args.non_interactive,
                          euid=host.euid())
    try:
        runner.check_access()
    except RunnerError as exc:
        out(f"{args.command}: {exc}")
        return apply_module.EXIT_REFUSED
    if args.command == "backup":
        given = [args.media_camera, args.media_start, args.media_end]
        if any(given) and not all(given):
            out("backup: --media-camera, --media-start and --media-end go together")
            return apply_module.EXIT_REFUSED
        media = tuple(given) if all(given) else None
        return backups_module.backup(desc, host, runner, state_dir, online=args.online, out=out, media=media)
    if args.command == "restore":
        if not args.archive:
            out("restore: --archive is required")
            return apply_module.EXIT_REFUSED
        return backups_module.restore(desc, host, runner, state_dir, args.archive, replace=args.replace, out=out)
    if args.command == "upgrade":
        return upgrade_module.upgrade(desc, host, runner, state_dir, start=args.start,
                                      health_timeout=args.health_timeout, out=out)
    return upgrade_module.rollback(desc, host, runner, state_dir, yes=args.yes,
                                   health_timeout=args.health_timeout, out=out)
