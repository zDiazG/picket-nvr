"""Converge the host to the descriptor: lock, preflight, privileged steps, history."""

from __future__ import annotations

import contextlib
import fcntl
import getpass
import json
import os
import time
from pathlib import Path
from typing import Iterator

from . import plan as plan_module
from . import preflight
from . import restreamer as restreamer_module
from .descriptor import Descriptor
from .host import Host
from .runner import PrintRunner, RootRunner, RunnerError, Step

EXIT_OK, EXIT_FAILED, EXIT_REFUSED, EXIT_LOCKED = 0, 1, 2, 3


class LockError(RuntimeError):
    pass


@contextlib.contextmanager
def deploy_lock(state_dir: Path) -> Iterator[None]:
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = open(state_dir / "lock", "a+")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise LockError("another watchpost-deploy run holds the lock") from None
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        yield
    finally:
        handle.close()


def append_history(state_dir: Path, command: str, outcome: str, steps: list[Step], detail: str = "") -> None:
    entry = {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "command": command,
        "user": getpass.getuser(),
        "outcome": outcome,
        "verbs": [s.label() for s in steps],
    }
    if detail:
        entry["detail"] = detail
    fd = os.open(state_dir / "history.jsonl", os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")


def _steps(items: list[plan_module.Item]) -> list[Step]:
    return [s for i in plan_module.pending(items) for s in i.steps]


def run(desc: Descriptor, host: Host, runner: RootRunner, state_dir: Path, *, install_missing: bool = False,
        start: bool = False, print_only: bool = False, out=print, restreamer=None, fetch=None) -> int:
    """Returns an exit code. print_only: the runner collects steps; no lock, no history, no writes."""
    if print_only:
        return _converge(desc, host, runner, None, install_missing, start, out, restreamer, fetch)
    try:
        with deploy_lock(state_dir):
            return _converge(desc, host, runner, state_dir, install_missing, start, out, restreamer, fetch)
    except LockError as exc:
        out(f"apply: {exc}")
        return EXIT_LOCKED


def _converge(desc, host, runner, state_dir, install_missing, start, out, restreamer=None, fetch=None) -> int:
    done: list[Step] = []

    def record(outcome: str, detail: str = "") -> None:
        if state_dir is not None:
            append_history(state_dir, "apply", outcome, done, detail)

    packages_ok = desc.manage_packages or install_missing
    checks = preflight.run(desc, host, install_missing=packages_ok)
    out(preflight.render(checks))
    if preflight.has_errors(checks):
        record("refused", "preflight errors")
        out("apply: refused, fix the errors above")
        return EXIT_REFUSED

    instance_id = plan_module.choose_instance_id(desc, host) or host.new_uuid()
    downloads = str(state_dir / "downloads") if state_dir is not None else None
    extra = dict(restreamer=restreamer, download_dir=downloads, fetch=fetch)
    items = plan_module.build(desc, host, instance_id, start=start, **extra)
    if any(i.state == "blocked" for i in items):
        for item in items:
            if item.state == "blocked":
                out(f"apply: blocked: {item.description}")
        record("refused", "blocked plan item")
        out("apply: refused, the plan has a blocked item")
        return EXIT_REFUSED
    steps = _steps(items)
    try:
        for item in plan_module.pending(items):
            out(f"apply: {item.description}")
            if item.prepare is not None:
                item.prepare()
            for step in item.steps:
                runner.run(step)
                done.append(step)
            # Packages change what the host offers, so check again before the next step.
            if item.steps and item.steps[0].verb == "install-packages" and state_dir is not None:
                again = preflight.run(desc, host)
                if preflight.has_errors(again):
                    out(preflight.render(again))
                    record("failed", "preflight errors after package install")
                    return EXIT_FAILED
        runner.finish()
    except (RunnerError, restreamer_module.RestreamerError, OSError) as exc:
        record("failed", str(exc))
        out(f"apply: failed: {exc}")
        return EXIT_FAILED

    if isinstance(runner, PrintRunner):
        return EXIT_OK
    left = plan_module.pending(plan_module.build(desc, host, instance_id, start=start, **extra))
    if left:
        record("failed", "not converged: " + "; ".join(i.description for i in left))
        out("apply: not converged: " + "; ".join(i.description for i in left))
        return EXIT_FAILED
    record("ok")
    out(f"apply: converged, {len(steps)} privileged step(s)")
    return EXIT_OK
