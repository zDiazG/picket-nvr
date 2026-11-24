"""Unit tests for the soak loop: argument parsing, the stop rule and the JSON lines format.

The cycle runner is a fake that returns scripted results and advances a fake clock, so the
tests exercise the loop, not the storage or hub code. Two tests start a real shell script in
place of the integration check, to cover the process runner's exit code and timeout.
"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

DRILLS = Path(__file__).resolve().parents[1]

_spec = importlib.util.spec_from_file_location("drill_soak", DRILLS / "soak.py")
soak = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = soak   # dataclasses look the module up by name while it loads
_spec.loader.exec_module(soak)

CYCLE_SECONDS = 60.0


class FakeClock:
    """Time moves only when a fake cycle runs: each cycle takes CYCLE_SECONDS."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class ScriptedRunner:
    """Returns the scripted results in order, one per cycle, and records each call."""

    def __init__(self, clock: FakeClock, results: list) -> None:
        self.clock = clock
        self.results = list(results)
        self.calls = 0

    def __call__(self, tree: Path, timeout: float) -> soak.CycleResult:
        self.calls += 1
        self.clock.now += CYCLE_SECONDS
        if not self.results:
            raise AssertionError("the soak ran more cycles than the script allows")
        item = self.results.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


PASS = soak.CycleResult(0, "ok\n")


def fail(output: str = "boom\n") -> soak.CycleResult:
    return soak.CycleResult(1, output)


def make_tree(root: Path) -> Path:
    check = root / "tests" / "integration" / "ci" / "check"
    check.parent.mkdir(parents=True)
    check.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    return root


def plan_for(tree: Path, log: Path, *, minutes=None, cycles=None, dry_run=False) -> soak.Plan:
    return soak.Plan(tree=tree, log=log, minutes=minutes, cycles=cycles,
                     cycle_timeout=soak.DEFAULT_CYCLE_TIMEOUT, dry_run=dry_run)


def run_loop(plan: soak.Plan, runner: ScriptedRunner, clock: FakeClock):
    """Run the loop with records collected in a list. Returns (exit code, records)."""
    records: list[dict] = []
    code = soak.soak(plan, run_cycle=runner, log=records.append, clock=clock,
                     stamp=lambda: "2026-11-24T00:00:00.000+00:00")
    return code, records


class ParseArgsTests(unittest.TestCase):
    def parse(self, *argv: str):
        return soak.build_parser().parse_args(list(argv))

    def test_no_limit_flag_leaves_both_limits_unset(self) -> None:
        args = self.parse("--log-dir", "/tmp/somewhere")
        self.assertIsNone(args.minutes)
        self.assertIsNone(args.cycles)
        self.assertFalse(args.dry_run)

    def test_cycles_and_minutes_are_exclusive(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
            self.parse("--log-dir", "d", "--cycles", "2", "--minutes", "5")
        self.assertEqual(caught.exception.code, 2)

    def test_cycles_must_be_a_positive_integer(self) -> None:
        for bad in ("0", "-3", "two", "1.5"):
            with self.subTest(value=bad), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                self.parse("--log-dir", "d", "--cycles", bad)

    def test_minutes_must_be_a_positive_finite_number(self) -> None:
        for bad in ("0", "-1", "nan", "inf", "soon"):
            with self.subTest(value=bad), contextlib.redirect_stderr(io.StringIO()), \
                    self.assertRaises(SystemExit):
                self.parse("--log-dir", "d", "--minutes", bad)
        self.assertEqual(self.parse("--log-dir", "d", "--minutes", "0.5").minutes, 0.5)

    def test_log_or_log_dir_is_required(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.parse("--cycles", "1")

    def test_log_and_log_dir_are_exclusive(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.parse("--log", "a.jsonl", "--log-dir", "d")

    def test_dry_run_flag_is_read(self) -> None:
        self.assertTrue(self.parse("--log-dir", "d", "--dry-run").dry_run)


class MakePlanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.tree = make_tree(self.base / "release")
        self.logs = self.base / "logs"

    def args(self, *extra: str):
        return soak.build_parser().parse_args(["--tree", str(self.tree), *extra])

    def test_default_limit_is_sixty_minutes(self) -> None:
        plan = soak.make_plan(self.args("--log-dir", str(self.logs)), stamp="STAMP")
        self.assertEqual(plan.minutes, 60.0)
        self.assertIsNone(plan.cycles)
        self.assertEqual(plan.mode, "minutes")

    def test_log_dir_gives_a_timestamped_name(self) -> None:
        plan = soak.make_plan(self.args("--log-dir", str(self.logs)), stamp="STAMP")
        self.assertEqual(plan.log, self.logs.resolve() / "soak-STAMP.jsonl")

    def test_log_inside_the_tree_is_refused(self) -> None:
        with self.assertRaisesRegex(soak.UsageError, "outside the tree"):
            soak.make_plan(self.args("--log", str(self.tree / "soak.jsonl")), stamp="S")

    def test_tree_under_an_install_path_is_refused(self) -> None:
        args = soak.build_parser().parse_args(
            ["--tree", "/opt/picket/storage/0.1.0", "--log-dir", str(self.logs)])
        with self.assertRaisesRegex(soak.UsageError, "install path"):
            soak.make_plan(args, stamp="S")

    def test_tree_without_the_integration_check_is_refused(self) -> None:
        empty = self.base / "empty"
        empty.mkdir()
        args = soak.build_parser().parse_args(["--tree", str(empty), "--log-dir", str(self.logs)])
        with self.assertRaisesRegex(soak.UsageError, "no integration check"):
            soak.make_plan(args, stamp="S")

    def test_existing_log_is_not_overwritten(self) -> None:
        self.logs.mkdir()
        existing = self.logs / "run.jsonl"
        existing.write_text("earlier\n", encoding="utf-8")
        with self.assertRaisesRegex(soak.UsageError, "already exists"):
            soak.make_plan(self.args("--log", str(existing)), stamp="S")
        self.assertEqual(existing.read_text(encoding="utf-8"), "earlier\n")


class StopRuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.tree = Path("/nonexistent/release")   # the fake runner never touches it

    def test_runs_the_requested_cycles_when_all_pass(self) -> None:
        runner = ScriptedRunner(self.clock, [PASS, PASS, PASS])
        code, records = run_loop(plan_for(self.tree, Path("x"), cycles=3), runner, self.clock)
        self.assertEqual(code, soak.EXIT_PASS)
        self.assertEqual(runner.calls, 3)
        self.assertEqual(records[-1]["status"], "pass")
        self.assertEqual(records[-1]["passed"], 3)

    def test_stops_at_the_first_failure(self) -> None:
        runner = ScriptedRunner(self.clock, [PASS, fail("trace here\n")])
        code, records = run_loop(plan_for(self.tree, Path("x"), cycles=5), runner, self.clock)
        self.assertEqual(code, soak.EXIT_FAIL)
        self.assertEqual(runner.calls, 2, "no cycle may start after the failing one")
        self.assertEqual(records[-1]["status"], "fail")
        self.assertEqual(records[-1]["cycles_recorded"], 2)
        self.assertEqual(records[-1]["passed"], 1)
        self.assertEqual(records[-1]["failed"], 1)

    def test_minutes_mode_starts_cycles_until_the_limit_passes(self) -> None:
        runner = ScriptedRunner(self.clock, [PASS, PASS, PASS])
        code, _ = run_loop(plan_for(self.tree, Path("x"), minutes=3), runner, self.clock)
        self.assertEqual(code, soak.EXIT_PASS)
        self.assertEqual(runner.calls, 3)   # 3 cycles of 60 s reach the 180 s limit

    def test_minutes_mode_always_runs_one_cycle(self) -> None:
        runner = ScriptedRunner(self.clock, [PASS])
        code, _ = run_loop(plan_for(self.tree, Path("x"), minutes=0.001), runner, self.clock)
        self.assertEqual(code, soak.EXIT_PASS)
        self.assertEqual(runner.calls, 1)

    def test_a_runner_exception_is_a_failed_cycle(self) -> None:
        runner = ScriptedRunner(self.clock, [OSError("sh not found")])
        code, records = run_loop(plan_for(self.tree, Path("x"), cycles=4), runner, self.clock)
        self.assertEqual(code, soak.EXIT_FAIL)
        cycle = records[1]
        self.assertEqual(cycle["event"], "cycle")
        self.assertEqual(cycle["result"], "fail")
        self.assertEqual(cycle["exit_code"], soak.ERROR_EXIT)
        self.assertIn("sh not found", cycle["output_tail"])

    def test_interrupt_ends_the_soak_as_interrupted(self) -> None:
        runner = ScriptedRunner(self.clock, [PASS, KeyboardInterrupt()])
        code, records = run_loop(plan_for(self.tree, Path("x"), cycles=4), runner, self.clock)
        self.assertEqual(code, soak.EXIT_INTERRUPTED)
        self.assertEqual(records[-1]["status"], "interrupted")
        self.assertEqual(records[-1]["cycles_recorded"], 1)


class JsonLinesFormatTests(unittest.TestCase):
    def setUp(self) -> None:
        self.clock = FakeClock()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log_path = Path(self.tmp.name) / "soak.jsonl"

    def run_to_file(self, results: list, cycles: int) -> int:
        runner = ScriptedRunner(self.clock, results)
        plan = plan_for(Path("/nonexistent/release"), self.log_path, cycles=cycles)
        with self.log_path.open("x", encoding="utf-8") as stream:
            return soak.soak(plan, run_cycle=runner, log=soak.JsonlLog(stream).write,
                             clock=self.clock, stamp=lambda: "2026-11-24T00:00:00.000+00:00")

    def read_lines(self) -> list[dict]:
        text = self.log_path.read_text(encoding="utf-8")
        self.assertTrue(text.endswith("\n"))
        return [json.loads(line) for line in text.splitlines()]

    def test_one_object_per_line_with_start_cycles_and_end(self) -> None:
        self.assertEqual(self.run_to_file([PASS, PASS], cycles=2), soak.EXIT_PASS)
        lines = self.read_lines()
        self.assertEqual([line["event"] for line in lines], ["start", "cycle", "cycle", "end"])
        for number, cycle in enumerate(lines[1:3], start=1):
            self.assertEqual(cycle["cycle"], number)
            self.assertEqual(cycle["result"], "pass")
            self.assertEqual(cycle["exit_code"], 0)
            self.assertEqual(cycle["duration_s"], CYCLE_SECONDS)
            self.assertIn("started", cycle)
            self.assertIn("finished", cycle)
            self.assertNotIn("output_tail", cycle, "a passing cycle keeps no output")

    def test_failed_cycle_keeps_its_output_tail(self) -> None:
        self.assertEqual(self.run_to_file([fail("line one\nlast line\n")], cycles=3), soak.EXIT_FAIL)
        cycle = self.read_lines()[1]
        self.assertEqual(cycle["result"], "fail")
        self.assertEqual(cycle["exit_code"], 1)
        self.assertEqual(cycle["output_tail"], "line one\nlast line\n")

    def test_output_tail_is_bounded(self) -> None:
        noisy = "x" * (soak.TAIL_CHARS * 2) + "END"
        self.run_to_file([fail(noisy)], cycles=1)
        tail_text = self.read_lines()[1]["output_tail"]
        self.assertEqual(len(tail_text), soak.TAIL_CHARS)
        self.assertTrue(tail_text.endswith("END"))

    def test_end_record_counts_match_the_cycles(self) -> None:
        self.run_to_file([PASS, fail(), PASS], cycles=3)
        end = self.read_lines()[-1]
        self.assertEqual(end["event"], "end")
        self.assertEqual(end["status"], "fail")
        self.assertEqual((end["cycles_recorded"], end["passed"], end["failed"]), (2, 1, 1))


class MainTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.tree = make_tree(self.base / "release")

    def test_dry_run_prints_the_plan_and_runs_nothing(self) -> None:
        logs = self.base / "logs"
        out = io.StringIO()
        runner = ScriptedRunner(FakeClock(), [])   # any call would fail the test
        code = soak.main(["--tree", str(self.tree), "--cycles", "2", "--log-dir", str(logs), "--dry-run"],
                         run_cycle=runner, out=out, err=io.StringIO())
        self.assertEqual(code, soak.EXIT_PASS)
        self.assertEqual(runner.calls, 0)
        self.assertFalse(logs.exists(), "a dry run creates no log directory")
        self.assertIn("sh tests/integration/ci/check", out.getvalue())
        self.assertIn("2 cycles", out.getvalue())

    def test_usage_error_exits_two_with_a_message(self) -> None:
        err = io.StringIO()
        code = soak.main(["--tree", str(self.tree), "--cycles", "1",
                          "--log", str(self.tree / "inside.jsonl")],
                         run_cycle=ScriptedRunner(FakeClock(), []), out=io.StringIO(), err=err)
        self.assertEqual(code, soak.EXIT_USAGE)
        self.assertIn("outside the tree", err.getvalue())

    def test_run_writes_the_log_and_returns_the_failure_code(self) -> None:
        log = self.base / "logs" / "run.jsonl"
        clock = FakeClock()
        code = soak.main(["--tree", str(self.tree), "--cycles", "3", "--log", str(log)],
                         run_cycle=ScriptedRunner(clock, [PASS, fail()]), clock=clock,
                         out=io.StringIO(), err=io.StringIO())
        self.assertEqual(code, soak.EXIT_FAIL)
        events = [json.loads(line)["event"] for line in log.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(events, ["start", "cycle", "cycle", "end"])


class ProcessRunnerTests(unittest.TestCase):
    """The real runner, pointed at a stand-in check script. The script is not the integration check."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.tree = Path(self.tmp.name)

    def write_check(self, body: str) -> None:
        check = self.tree / "tests" / "integration" / "ci" / "check"
        check.parent.mkdir(parents=True, exist_ok=True)
        check.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")

    def test_exit_code_and_output_are_reported(self) -> None:
        self.write_check("echo started; echo oops >&2; exit 3")
        result = soak.run_process_cycle(self.tree, timeout=30)
        self.assertEqual(result.exit_code, 3)
        self.assertIn("started", result.output)
        self.assertIn("oops", result.output)

    def test_timeout_kills_the_cycle_and_counts_as_a_failure(self) -> None:
        self.write_check("sleep 30")
        started = time.monotonic()
        result = soak.run_process_cycle(self.tree, timeout=1)
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(result.exit_code, soak.TIMEOUT_EXIT)
        self.assertIn("timed out", result.output)


if __name__ == "__main__":
    unittest.main()
