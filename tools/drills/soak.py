#!/usr/bin/env python3
"""Soak drill: run the storage and hub integration check repeatedly and log each cycle.

A cycle runs ``sh tests/integration/ci/check`` in the tree given by ``--tree`` (default: the
checkout that holds this script). That check starts a storage node and a hub with one
synthetic camera, in the harness's own temporary directories, and removes them afterwards.
A cycle passes when the command exits 0.

The soak stops at the first failing cycle and exits 1. Every cycle is written to the log as
one JSON object per line. A failed cycle also keeps the tail of its output.

What a soak does not do: it does not run for days, does not contact a camera or a host, and
does not read ``~/.config``. The tool refuses a tree under an install path (``/opt/picket``,
``/var/lib/picket``, ``/etc/picket``), so a soak runs on a copy of the release. The log must lie
outside the tree.

Usage:

  python3 tools/drills/soak.py --cycles 3 --log-dir DIR
  python3 tools/drills/soak.py --minutes 60 --log-dir DIR
  python3 tools/drills/soak.py --dry-run --log-dir DIR

Exit codes: 0 every cycle passed, 1 a cycle failed and the soak stopped there, 2 usage error,
130 interrupted.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

TOOL_ROOT = Path(__file__).resolve().parents[2]
CHECK_RELATIVE = Path("tests/integration/ci/check")
CYCLE_COMMAND = ("sh", "tests/integration/ci/check")
INSTALL_PREFIXES = (Path("/opt/picket"), Path("/var/lib/picket"), Path("/etc/picket"))
DEFAULT_MINUTES = 60.0
DEFAULT_CYCLE_TIMEOUT = 1800.0
TAIL_CHARS = 4000
ENV_DROPPED = ("PICKET_INTEGRATION_WORKDIR",)   # keeps the harness's files removed after each cycle

EXIT_PASS, EXIT_FAIL, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 130
TIMEOUT_EXIT = 124
ERROR_EXIT = -1


class UsageError(Exception):
    """A rejected argument or a tree or log path that the soak must not use."""


@dataclass(frozen=True)
class CycleResult:
    exit_code: int
    output: str = ""


@dataclass(frozen=True)
class Plan:
    tree: Path
    log: Path
    minutes: float | None
    cycles: int | None
    cycle_timeout: float
    dry_run: bool

    @property
    def mode(self) -> str:
        return "cycles" if self.cycles is not None else "minutes"


class JsonlLog:
    """Writes one JSON object per line and flushes each line, so a stopped run keeps its records."""

    def __init__(self, stream: TextIO) -> None:
        self._stream = stream

    def write(self, record: dict) -> None:
        self._stream.write(json.dumps(record) + "\n")
        self._stream.flush()


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def tail(text: str, limit: int = TAIL_CHARS) -> str:
    return text[-limit:] if len(text) > limit else text


def positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def positive_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError("must be a positive number")
    return value


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the storage and hub integration check repeatedly. "
                    "The first failing cycle stops the soak.")
    limit = parser.add_mutually_exclusive_group()
    limit.add_argument("--minutes", type=positive_float,
                       help=f"start cycles until this many minutes have passed (default {DEFAULT_MINUTES:g})")
    limit.add_argument("--cycles", type=positive_int, help="run this many cycles, unless one fails")
    where = parser.add_mutually_exclusive_group(required=True)
    where.add_argument("--log", type=Path, help="JSON lines file to create (must not exist)")
    where.add_argument("--log-dir", type=Path,
                       help="directory for a new soak-<UTC time>.jsonl file")
    parser.add_argument("--tree", type=Path, default=TOOL_ROOT,
                        help="copy of the release to test (default: the checkout holding this script)")
    parser.add_argument("--cycle-timeout", type=positive_float, default=DEFAULT_CYCLE_TIMEOUT,
                        help=f"seconds before one cycle is killed and counted as failed (default {DEFAULT_CYCLE_TIMEOUT:g})")
    parser.add_argument("--dry-run", action="store_true",
                        help="print the planned command and log path, then exit 0 without running anything")
    return parser


def make_plan(args: argparse.Namespace, *, stamp: str) -> Plan:
    tree = args.tree.resolve()
    for prefix in INSTALL_PREFIXES:
        if tree == prefix or prefix in tree.parents:
            raise UsageError(f"{tree} is under an install path; run the soak on a copy of the release")
    check = tree / CHECK_RELATIVE
    if not check.is_file():
        raise UsageError(f"no integration check at {check}")

    log = args.log.resolve() if args.log is not None else (args.log_dir.resolve() / f"soak-{stamp}.jsonl")
    if log == tree or tree in log.parents:
        raise UsageError("the log must lie outside the tree being tested")
    if log.exists():
        raise UsageError(f"{log} already exists; pick another name so earlier runs are kept")

    if args.cycles is not None:
        return Plan(tree, log, None, args.cycles, args.cycle_timeout, args.dry_run)
    minutes = args.minutes if args.minutes is not None else DEFAULT_MINUTES
    return Plan(tree, log, minutes, None, args.cycle_timeout, args.dry_run)


def run_process_cycle(tree: Path, timeout: float) -> CycleResult:
    """Run one cycle as a child process in its own session, so a timeout kills the whole harness."""
    env = {key: value for key, value in os.environ.items() if key not in ENV_DROPPED}
    proc = subprocess.Popen(CYCLE_COMMAND, cwd=tree, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace",
                            start_new_session=True)
    try:
        output, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        output, _ = proc.communicate()
        return CycleResult(TIMEOUT_EXIT, f"{output}\ncycle timed out after {timeout:g} s\n")
    except KeyboardInterrupt:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise
    return CycleResult(proc.returncode, output)


def soak(plan: Plan, *, run_cycle: Callable[[Path, float], CycleResult],
         log: Callable[[dict], None], say: Callable[[str], None] = lambda message: None,
         clock: Callable[[], float] = time.monotonic, stamp: Callable[[], str] = utc_now) -> int:
    """Run cycles until the limit or the first failure. Returns the exit code.

    The loop checks the limit before each cycle, so a cycle that starts before the limit
    runs to its end. ``run_cycle`` and ``clock`` are injected so tests can drive the loop.
    """
    began_at = clock()
    log({"event": "start", "started": stamp(), "mode": plan.mode, "minutes": plan.minutes,
         "cycles": plan.cycles, "tree": str(plan.tree), "command": list(CYCLE_COMMAND),
         "cycle_timeout_s": plan.cycle_timeout})
    recorded = 0
    passed = 0
    status, exit_code = "pass", EXIT_PASS
    try:
        while True:
            if plan.cycles is not None and recorded >= plan.cycles:
                break
            if plan.minutes is not None and clock() - began_at >= plan.minutes * 60:
                break
            number = recorded + 1
            cycle_started = stamp()
            cycle_clock = clock()
            try:
                result = run_cycle(plan.tree, plan.cycle_timeout)
            except Exception as exc:  # the harness did not run: a failed cycle, recorded as such
                result = CycleResult(ERROR_EXIT, f"{type(exc).__name__}: {exc}")
            ok = result.exit_code == 0
            record = {"event": "cycle", "cycle": number, "started": cycle_started,
                      "finished": stamp(), "duration_s": round(clock() - cycle_clock, 3),
                      "result": "pass" if ok else "fail", "exit_code": result.exit_code}
            if not ok:
                record["output_tail"] = tail(result.output)
            log(record)
            recorded += 1
            say(f"cycle {number}: {record['result']} in {record['duration_s']:g} s")
            if ok:
                passed += 1
            else:
                status, exit_code = "fail", EXIT_FAIL
                break
    except KeyboardInterrupt:
        status, exit_code = "interrupted", EXIT_INTERRUPTED
    log({"event": "end", "finished": stamp(), "status": status, "cycles_recorded": recorded,
         "passed": passed, "failed": recorded - passed,
         "duration_s": round(clock() - began_at, 3)})
    say(f"soak {status}: {passed} of {recorded} cycles passed")
    return exit_code


def print_plan(plan: Plan, out: TextIO) -> None:
    limit = f"{plan.minutes:g} minutes" if plan.cycles is None else f"{plan.cycles} cycles"
    print("soak plan (dry run: nothing was executed)", file=out)
    print(f"  tree:          {plan.tree}", file=out)
    print(f"  command:       cd {plan.tree} && {' '.join(CYCLE_COMMAND)}", file=out)
    print(f"  limit:         {limit}", file=out)
    print(f"  cycle timeout: {plan.cycle_timeout:g} s", file=out)
    print("  pass rule:     a cycle passes when the command exits 0", file=out)
    print("  stop rule:     the first failing cycle stops the soak (exit 1)", file=out)
    print(f"  log:           {plan.log}", file=out)


def main(argv: list[str] | None = None, *,
         run_cycle: Callable[[Path, float], CycleResult] = run_process_cycle,
         clock: Callable[[], float] = time.monotonic,
         out: TextIO = sys.stdout, err: TextIO = sys.stderr) -> int:
    args = build_parser().parse_args(argv)
    try:
        plan = make_plan(args, stamp=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    except UsageError as exc:
        print(f"soak: {exc}", file=err)
        return EXIT_USAGE
    if plan.dry_run:
        print_plan(plan, out)
        return EXIT_PASS
    plan.log.parent.mkdir(parents=True, exist_ok=True)
    with plan.log.open("x", encoding="utf-8") as stream:
        return soak(plan, run_cycle=run_cycle, log=JsonlLog(stream).write,
                    say=lambda message: print(message, file=out, flush=True), clock=clock)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
