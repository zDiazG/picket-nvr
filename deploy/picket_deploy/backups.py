"""backup and restore: wrappers around each component's own backup CLI.

The component writes and reads the archive; this module only supplies the right paths through
the root helper, refuses while the service runs, records the result and prints the report.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

from . import component, records
from .apply import EXIT_FAILED, EXIT_LOCKED, EXIT_OK, EXIT_REFUSED, LockError, append_history, deploy_lock
from .descriptor import Descriptor
from .host import Host
from .runner import RootRunner, RunnerError, Step

EXIT_WARNINGS = 3


def _running(host: Host, desc: Descriptor) -> bool:
    return host.exists(f"/etc/systemd/system/{desc.unit_name}") and host.unit_state(desc.unit_name)["active"] == "active"


def _release_dir(desc: Descriptor, host: Host, out, command: str) -> str | None:
    current = host.readlink(desc.current_link)
    if not current:
        out(f"{command}: refused, no release is installed; run apply first")
    return current


def _report(text: str) -> dict:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def backup(desc: Descriptor, host: Host, runner: RootRunner, state_dir: Path, *, online: bool = False,
           out=print, now=time.time, media: tuple[str, str, str] | None = None) -> int:
    try:
        with deploy_lock(state_dir):
            return _backup(desc, host, runner, state_dir, online, out, now, media)
    except LockError as exc:
        out(f"backup: {exc}")
        return EXIT_LOCKED


def _backup(desc, host, runner, state_dir, online, out, now, media=None) -> int:
    if media and desc.role != "storage":
        out("backup: a media range is only for the storage role")
        return EXIT_REFUSED
    release = _release_dir(desc, host, out, "backup")
    if release is None:
        return EXIT_REFUSED
    if not host.is_dir(desc.state_dir):
        out("backup: refused, there is no state directory yet")
        return EXIT_REFUSED
    if _running(host, desc) and not online:
        out(f"backup: refused, {desc.unit_name} is running. Stop it, or pass --online to back up while it runs "
            "(an online backup is a checkpoint of this node, not an atomic snapshot)")
        return EXIT_REFUSED
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now()))
    archive = f"{desc.backup_dir}/manual-{stamp}-{component.version_of(release)}.tar"
    done: list[Step] = []
    try:
        for step in component.backup_dir_steps(desc, host) + [component.backup_step(desc, release, archive, media),
                                                              component.verify_step(desc, release, archive)]:
            out(f"backup: {step.description}")
            result = runner.run(step)
            done.append(step)
            if step.description == "back up configuration and state":
                created = _report(result)
        verified = _report(result)
    except RunnerError as exc:
        append_history(state_dir, "backup", "failed", done, str(exc))
        out(f"backup: failed: {exc}")
        return EXIT_FAILED
    records.update_component(state_dir, desc.role, last_backup={
        "path": archive, "kind": "manual", "time": stamp, "files": created.get("files"),
        "backup_id": created.get("backup_id")})
    append_history(state_dir, "backup", "ok", done, archive)
    out(f"backup: {archive}")
    out(f"backup: files {created.get('files', '?')}, id {created.get('backup_id', '?')}, "
        f"verified {'yes' if verified.get('ok') else 'no'}, instance {verified.get('instance_id', '?')}")
    return EXIT_OK


def restore(desc: Descriptor, host: Host, runner: RootRunner, state_dir: Path, archive: str, *, replace: bool = False,
            out=print) -> int:
    try:
        with deploy_lock(state_dir):
            return _restore(desc, host, runner, state_dir, archive, replace, out)
    except LockError as exc:
        out(f"restore: {exc}")
        return EXIT_LOCKED


def _restore(desc, host, runner, state_dir, archive, replace, out) -> int:
    release = _release_dir(desc, host, out, "restore")
    if release is None:
        return EXIT_REFUSED
    if not archive.startswith("/var/lib/picket/"):
        out(f"restore: refused, the archive must be inside /var/lib/picket (the backup directory is {desc.backup_dir})")
        return EXIT_REFUSED
    if _running(host, desc):
        out(f"restore: refused, {desc.unit_name} is running. Stop it first; restore must not race the service")
        return EXIT_REFUSED
    done: list[Step] = []
    try:
        for step in (component.verify_step(desc, release, archive), component.restore_step(desc, release, archive, replace)):
            out(f"restore: {step.description}")
            result = runner.run(step)
            done.append(step)
    except RunnerError as exc:
        append_history(state_dir, "restore", "failed", done, str(exc))
        out(f"restore: failed: {exc}")
        return EXIT_FAILED
    report = _report(result)
    warnings = report.get("warnings") or []
    append_history(state_dir, "restore", "warnings" if warnings else "ok", done, archive)
    if desc.role == "storage":
        out(f"restore: instance {report.get('instance_id', '?')}, media {report.get('media', {}).get('state', '?')}, "
            f"databases {report.get('restored', {}).get('databases', '?')}, reindex {report.get('reindex', '?')}")
    else:
        out(f"restore: databases {report.get('restored', {}).get('databases', '?')}, "
            f"configuration files {report.get('restored', {}).get('config_files', '?')}")
    for warning in warnings:
        out(f"restore: warning: {warning}")
    out("restore: the unit was not started; check credentials and media, then start it")
    return EXIT_WARNINGS if warnings else EXIT_OK
