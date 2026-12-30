"""upgrade and rollback of a role's release (ADR-0012, data and recovery).

Every role takes a backup through its component before the upgrade; storage also migrates its
data when the new release ships a migration. Before the first start (no state) there is
nothing to back up, the release switch follows the same steps, and rollback refuses for lack
of a backup.

Upgrade order: checks, stop, back up and verify, install the new release directory, run the
component's migration if it has one, switch `current`, start, health check. A failure after
the backup restores it (when the migration had started), switches back and restarts the
previous version. The new release directory stays installed. Rollback restores the
pre-upgrade backup and switches back on request. Both take the deploy lock and append to
the deploy history.

The record holds an "upgrading" entry from before the unit stops, with whether the unit was
running, and the backup once it is verified. Recovery runs for any exception and restores the
record as it was once the previous version runs again. If the recovery itself fails, or the process
dies mid-upgrade, the entry stays. A rerun then clears it when no backup exists yet (no migration ran;
the unit is started again if it was running) and otherwise refuses. Rollback restores the
backup from either side of the link.
"""

from __future__ import annotations

import json
import time
import traceback
from pathlib import Path

from . import component, records
from .apply import EXIT_FAILED, EXIT_LOCKED, EXIT_OK, EXIT_REFUSED, LockError, append_history, deploy_lock
from .descriptor import Descriptor
from .host import RELEASE_MARKERS, Host
from .runner import RootRunner, RunnerError, Step

class Unhealthy(RuntimeError):
    pass


def _stamp(now) -> str:
    return time.strftime("%Y%m%dT%H%M%SZ", time.gmtime(now()))


def _active(host: Host, desc: Descriptor) -> bool:
    return host.exists(f"/etc/systemd/system/{desc.unit_name}") and host.unit_state(desc.unit_name)["active"] == "active"


def _systemctl(action: str, desc: Descriptor) -> Step:
    return Step(f"{action} {desc.unit_name}", "systemctl", (action, desc.unit_name))


def _begin(state_dir: Path, desc: Descriptor, prev: str, new: str, was_active: bool, now) -> None:
    """Record the upgrade before the unit stops. A process that dies after that point leaves this
    entry, which says whether the unit was running, so the next run can act on it."""
    records.update_component(state_dir, desc.role, previous=prev, pre_upgrade_backup=None,
                             upgrading={"from": prev, "to": new, "time": _stamp(now), "was_active": was_active})


def _record_backup(state_dir: Path, desc: Descriptor, prev: str, new: str, archive: str, now) -> None:
    records.update_component(state_dir, desc.role,
                             pre_upgrade_backup={"path": archive, "from": prev, "to": new, "time": _stamp(now)})


def upgrade(desc: Descriptor, host: Host, runner: RootRunner, state_dir: Path, *, start: bool = False,
            health_timeout: float = 30, out=print, now=time.time) -> int:
    try:
        with deploy_lock(state_dir):
            return _upgrade(desc, host, runner, state_dir, start, health_timeout, out, now)
    except LockError as exc:
        out(f"upgrade: {exc}")
        return EXIT_LOCKED


def _checks(desc: Descriptor, host: Host, out, reader=None) -> tuple[int, int] | None:
    """The release layout and the layout of the data, or None after printing why the upgrade is refused."""
    for name in desc.all_credentials:
        path = f"{desc.credentials_dir}/{name}"
        if host.file_seen(path) is False:      # None: only root can look, and the unit checks at start
            out(f"upgrade: refused, required credential file is missing: {path}")
            return None
    source = f"{desc.release_source}/src"
    package = component.package(desc.role)
    if not host.is_dir(f"{source}/{package}"):
        out(f"upgrade: refused, the release source has no src/{package}")
        return None
    if desc.uses_venv and not host.exists(component.lock_source(desc)):
        out(f"upgrade: refused, python = \"venv\" and {desc.release_source} has no requirements.lock")
        return None
    installed = host.read_text(f"{desc.install_dir}/.tree-sha256")
    if installed is not None:
        try:
            same = installed.strip() == host.tree_digest(source)
        except ValueError as exc:
            out(f"upgrade: refused, {exc}")
            return None
        if not same:
            out(f"upgrade: refused, version {desc.release_version} is installed with other content; "
                f"bump {desc.role}.release_version")
            return None
    if host.exists(desc.install_dir):
        # The helper keeps an existing release directory only if it still matches its record. Checking here
        # refuses before the unit stops; the helper checks again when it installs.
        if installed is None:
            out(f"upgrade: refused, {desc.install_dir} exists without its .tree-sha256 record; "
                "move it aside or check it by hand")
            return None
        try:
            intact = host.tree_digest(desc.install_dir, RELEASE_MARKERS) == installed.strip()
        except ValueError as exc:
            out(f"upgrade: refused, {desc.install_dir} cannot be verified: {exc}")
            return None
        if not intact:
            out(f"upgrade: refused, {desc.install_dir} differs from its .tree-sha256 record")
            return None
    new_layout = component.release_layout(host, source, desc.role)
    if new_layout is None:
        out("upgrade: note: the release declares no layout version, assuming 1")
        new_layout = 1
    state = component.state_layout(host, desc, reader)
    media = component.media_layout(host, desc)
    if host.is_dir(desc.state_dir) and state is None:
        out("upgrade: note: the state directory has no FORMAT file, assuming layout 1")
        state = 1
    found = max(state or 0, media or 0)
    if found > new_layout:
        out(f"upgrade: refused, the data is layout {found} and the release reads layout {new_layout}. "
            "Downgrades are not supported; restore a backup or install a newer release")
        return None
    if (state or new_layout) < new_layout and not component.has_migrate(host, source, desc.role):
        out(f"upgrade: refused, the data is layout {state} and the release needs {new_layout} but ships no migration")
        return None
    return new_layout, state or new_layout


def _root_reader(runner):
    """Reads a component's FORMAT or status.json through the root helper when the operator cannot."""
    def read(path: str) -> dict:
        return json.loads(runner.run(Step(f"read {path}", "read-state-file", (path,))))
    return read


def _upgrade(desc, host, runner, state_dir, start, health_timeout, out, now) -> int:
    prev_dir = host.readlink(desc.current_link)
    if not prev_dir:
        out("upgrade: refused, no release is installed; run apply first")
        return EXIT_REFUSED
    prev, new, new_dir = component.version_of(prev_dir), desc.release_version, desc.install_dir
    record = records.load(state_dir).get(desc.role)
    marker = (record or {}).get("upgrading")
    if marker:
        return _unfinished(desc, host, runner, state_dir, record, marker, prev, health_timeout, out, now)
    if record and record.get("current") not in (None, prev):
        out(f"upgrade: refused, the link points at {prev} and the record says {record['current']}; "
            "reconcile the link or the record")
        append_history(state_dir, "upgrade", "refused", [], "link and record disagree")
        return EXIT_REFUSED
    if prev_dir == new_dir:
        out(f"upgrade: already at {new}, nothing to do")
        return EXIT_OK
    layouts = _checks(desc, host, out, _root_reader(runner))
    if layouts is None:
        append_history(state_dir, "upgrade", "refused", [], "checks failed")
        return EXIT_REFUSED
    new_layout, old_layout = layouts

    was_active = _active(host, desc)
    has_state = host.is_dir(desc.state_dir)
    archive = f"{desc.backup_dir}/pre-upgrade-{_stamp(now)}-{prev}.tar"
    source = f"{desc.release_source}/src"
    progress = {"stopped": False, "backup": False, "migrating": False, "switched": False, "started": False}
    done: list[Step] = []
    before = record   # the record as it was; recovery puts it back when the previous version is running again

    def do(step: Step) -> str:
        out(f"upgrade: {step.description}")
        result = runner.run(step)
        done.append(step)
        return result

    try:
        _begin(state_dir, desc, prev, new, was_active, now)
        if has_state:
            for step in component.backup_dir_steps(desc, host):
                do(step)
        if was_active:
            do(_systemctl("stop", desc))
            progress["stopped"] = True
        if has_state:
            do(component.backup_step(desc, prev_dir, archive))
            do(component.verify_step(desc, prev_dir, archive))
            progress["backup"] = True
            _record_backup(state_dir, desc, prev, new, archive, now)
        do(Step(f"install release {new}", "install-tree", (source, new_dir)))
        if desc.uses_venv:
            for step in component.venv_steps(desc, new_dir):
                do(step)
        if has_state and component.has_migrate(host, new_dir, desc.role):
            progress["migrating"] = True
            do(component.migrate_step(desc, new_dir))
        # Set before the step runs: a step that fails after moving the link still needs the switch back.
        progress["switched"] = True
        do(Step(f"point {desc.current_link} at {new_dir}", "set-symlink", (desc.current_link, new_dir)))
        if was_active or start:
            began = now()
            progress["started"] = True
            do(_systemctl("start", desc))
            ok, detail = component.health(host, desc, began, health_timeout, reader=_root_reader(runner))
            if not ok:
                raise Unhealthy(f"health check failed: {detail}")
    except Exception as exc:
        if not isinstance(exc, (RunnerError, Unhealthy)):
            out("upgrade: unexpected error, traceback follows")
            out(traceback.format_exc().rstrip())
        return _recover(desc, host, runner, state_dir, exc, prev_dir, archive, was_active, progress, done,
                        health_timeout, out, now, before)

    entry = {"current": new, "previous": prev, "layout": new_layout, "upgraded": _stamp(now), "upgrading": None}
    if progress["backup"]:
        entry["pre_upgrade_backup"] = {"path": archive, "from": prev, "to": new, "time": _stamp(now)}
        entry["last_backup"] = {"path": archive, "kind": "pre-upgrade", "time": _stamp(now)}
    records.update_component(state_dir, desc.role, **entry)
    migrated = f", layout {old_layout} to {new_layout}" if new_layout != old_layout else ""
    append_history(state_dir, "upgrade", "ok", done, f"{prev} to {new}{migrated}")
    out(f"upgrade: {prev} to {new} done{migrated}" + ("" if was_active or start else "; the unit was not running and was left stopped"))
    return EXIT_OK


def _unfinished(desc, host, runner, state_dir, record, marker, prev, health_timeout, out, now) -> int:
    """A previous upgrade did not finish. Before its backup no migration ran: the unit runs again as it
    was and the entry goes. After the backup the data may have been migrated, so this run
    refuses and rollback restores the backup."""
    span = f"upgrade from {marker.get('from')} to {marker.get('to')} (recorded {marker.get('time')})"
    if prev == marker.get("from") and not record.get("pre_upgrade_backup"):
        out(f"upgrade: the {span} stopped before its backup; no migration ran; the new release directory may exist")
        if marker.get("was_active"):
            began = now()
            out(f"upgrade: start {desc.unit_name}")
            runner.run(_systemctl("start", desc))
            ok, detail = component.health(host, desc, began, health_timeout, reader=_root_reader(runner))
            if not ok:
                append_history(state_dir, "upgrade", "resume-unhealthy", [], detail)
                out(f"upgrade: {desc.unit_name} is not healthy ({detail}); the entry stays, check the unit")
                return EXIT_FAILED
        records.update_component(state_dir, desc.role, previous=None, upgrading=None)
        append_history(state_dir, "upgrade", "resumed", [], f"cleared the unfinished upgrade to {marker.get('to')}")
        out("upgrade: cleared the unfinished upgrade; run upgrade again to retry")
        return EXIT_REFUSED
    out(f"upgrade: refused, the {span} did not finish; the link points at {prev}")
    if record.get("pre_upgrade_backup") and prev in (marker.get("from"), marker.get("to")):
        out(f"upgrade: rollback --yes restores the backup taken before the upgrade and returns to {marker.get('from')}")
    elif record.get("pre_upgrade_backup"):
        out("upgrade: the link points at neither version; check the unit and the data against the backup "
            "named in pre_upgrade_backup in deploy.json, then remove the \"upgrading\" entry by hand")
    else:
        out("upgrade: no backup was recorded; check the unit and the data, then remove the \"upgrading\" "
            "entry from deploy.json by hand")
    append_history(state_dir, "upgrade", "refused", [], "unfinished upgrade")
    return EXIT_REFUSED


def _recover(desc, host, runner, state_dir, exc, prev_dir, archive, was_active, progress, done, health_timeout, out,
             now, before) -> int:
    out(f"upgrade: failed: {exc}")
    out("upgrade: recovering the previous version")
    prev = component.version_of(prev_dir)

    def step(s: Step) -> None:
        out(f"upgrade: recover: {s.description}")
        runner.run(s)
        done.append(s)

    try:
        if progress["stopped"] or progress["started"]:
            try:
                step(_systemctl("stop", desc))
            except RunnerError:
                pass  # a flapping unit may already be down; the restore below needs it stopped, not this call to succeed
        if progress["migrating"] and progress["backup"]:
            step(component.restore_step(desc, prev_dir, archive, replace=True))
        if progress["switched"]:
            step(Step(f"point {desc.current_link} at {prev_dir}", "set-symlink", (desc.current_link, prev_dir)))
        if was_active:
            began = now()
            step(_systemctl("start", desc))
            ok, detail = component.health(host, desc, began, health_timeout, reader=_root_reader(runner))
            if not ok:
                append_history(state_dir, "upgrade", "rollback-unhealthy", done, f"{exc}; previous version: {detail}")
                out(f"upgrade: the previous version {prev} is back but not healthy ({detail}); check the unit")
                return EXIT_FAILED
    except Exception as second:
        append_history(state_dir, "upgrade", "recovery-failed", done, f"{exc}; recovery: {second}")
        out(f"upgrade: recovery failed: {second}. State and links are uncertain; the unit is left stopped. "
            f"The backup is {archive if progress['backup'] else 'not available'}. The record keeps the "
            "unfinished upgrade until it is resolved")
        return EXIT_FAILED
    records.set_component(state_dir, desc.role, before)
    append_history(state_dir, "upgrade", "rolled-back", done, str(exc))
    out(f"upgrade: rolled back to {prev}")
    return EXIT_FAILED


def rollback(desc: Descriptor, host: Host, runner: RootRunner, state_dir: Path, *, yes: bool = False,
             health_timeout: float = 30, out=print, now=time.time) -> int:
    try:
        with deploy_lock(state_dir):
            return _rollback(desc, host, runner, state_dir, yes, health_timeout, out, now)
    except LockError as exc:
        out(f"rollback: {exc}")
        return EXIT_LOCKED


def _rollback(desc, host, runner, state_dir, yes, health_timeout, out, now) -> int:
    entry = records.load(state_dir).get(desc.role, {})
    pre, previous, marker = entry.get("pre_upgrade_backup"), entry.get("previous"), entry.get("upgrading")
    if not pre or not previous:
        out("rollback: refused, no pre-upgrade backup is recorded")
        return EXIT_REFUSED
    current = component.version_of(host.readlink(desc.current_link))
    # An unfinished upgrade may stop with the link on either side: rollback restores from both.
    allowed = (pre.get("from"), pre.get("to")) if marker else (pre.get("to"),)
    if current not in allowed:
        out(f"rollback: refused, the backup belongs to the upgrade to {pre.get('to')} and the current version is {current}")
        return EXIT_REFUSED
    prev_dir = f"{desc.install_root}/{previous}"
    if not host.is_dir(prev_dir):
        out(f"rollback: refused, {prev_dir} is no longer installed")
        return EXIT_REFUSED
    if desc.uses_venv and not host.exists(f"{prev_dir}/venv/pyvenv.cfg"):
        out(f"rollback: refused, {previous} has no venv and the unit runs the venv interpreter")
        return EXIT_REFUSED
    if not yes:
        out(f"rollback: refused without --yes. It restores the backup taken before the upgrade ({pre['time']}) and "
            f"discards everything the node wrote since, then switches back to {previous}")
        return EXIT_REFUSED
    running = _active(host, desc)
    # An unfinished upgrade records whether the unit ran before its stop; the restore starts it again.
    restart = bool(marker.get("was_active")) if marker else running
    done: list[Step] = []
    try:
        for step in ([_systemctl("stop", desc)] if running else []) + [
                component.restore_step(desc, prev_dir, pre["path"], replace=True),
                Step(f"point {desc.current_link} at {prev_dir}", "set-symlink", (desc.current_link, prev_dir))]:
            out(f"rollback: {step.description}")
            runner.run(step)
            done.append(step)
        if restart:
            began = now()
            out(f"rollback: start {desc.unit_name}")
            runner.run(_systemctl("start", desc))
            done.append(_systemctl("start", desc))
            ok, detail = component.health(host, desc, began, health_timeout, reader=_root_reader(runner))
            if not ok:
                raise Unhealthy(f"health check failed: {detail}")
    except (RunnerError, Unhealthy) as exc:
        append_history(state_dir, "rollback", "failed", done, str(exc))
        out(f"rollback: failed: {exc}. State and links are uncertain; check before starting the unit")
        return EXIT_FAILED
    records.update_component(state_dir, desc.role, current=previous, previous=None, pre_upgrade_backup=None,
                             upgrading=None, rolled_back_from=pre["to"], rolled_back=_stamp(now))
    append_history(state_dir, "rollback", "ok", done, f"{pre['to']} to {previous}")
    out(f"rollback: back on {previous}")
    return EXIT_OK
