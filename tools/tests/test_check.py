import importlib.machinery
import importlib.util
import stat
import sys
import tempfile
import unittest
from pathlib import Path

# tools/check has no .py suffix, so load it by path.
_TOOL = Path(__file__).resolve().parents[1] / "check"
_loader = importlib.machinery.SourceFileLoader("picket_check", str(_TOOL))
check = importlib.util.module_from_spec(importlib.util.spec_from_loader("picket_check", _loader))
_loader.exec_module(check)


def make_component(root: Path, rel: str, script: str | None):
    component = root / rel
    (component / "ci").mkdir(parents=True, exist_ok=True)
    if script is not None:
        path = component / "ci" / "check"
        path.write_text("#!/bin/sh\n" + script + "\n")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)


class CheckEntryTests(unittest.TestCase):
    def run_in(self, components):
        lines = []
        with tempfile.TemporaryDirectory() as tmp:
            code = check.run_checks(Path(tmp), components, out=lines.append)
        return code, lines

    def test_nothing_present_passes_and_says_so(self):
        code, lines = self.run_in(["apps/hub"])
        self.assertEqual(code, 0)
        self.assertIn("no components present; nothing to check", lines)

    def test_passing_component_is_reported_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_component(root, "apps/hub", "exit 0")
            lines = []
            self.assertEqual(check.run_checks(root, ["apps/hub"], out=lines.append), 0)
            self.assertEqual(lines, ["ok    apps/hub"])

    def test_failing_component_fails_the_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_component(root, "services/storage", "exit 3")
            lines = []
            self.assertEqual(check.run_checks(root, ["services/storage"], out=lines.append), 1)
            self.assertEqual(lines, ["FAIL  services/storage"])

    def test_present_directory_without_check_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "apps/web").mkdir(parents=True)
            lines = []
            self.assertEqual(check.run_checks(root, ["apps/web"], out=lines.append), 1)
            self.assertIn("FAIL  apps/web: no executable ci/check", lines)

    def test_non_executable_check_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_component(root, "contracts", "exit 0")
            (root / "contracts/ci/check").chmod(0o644)
            lines = []
            self.assertEqual(check.run_checks(root, ["contracts"], out=lines.append), 1)

    def test_every_failing_component_is_listed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            make_component(root, "contracts", "exit 1")
            make_component(root, "apps/hub", "exit 0")
            make_component(root, "apps/web", "exit 1")
            lines = []
            code = check.run_checks(root, ["contracts", "apps/hub", "apps/web"], out=lines.append)
            self.assertEqual(code, 1)
            self.assertIn("FAIL  contracts", lines)
            self.assertIn("ok    apps/hub", lines)
            self.assertIn("FAIL  apps/web", lines)


class RootStepTests(unittest.TestCase):
    def test_every_root_step_passing_gives_zero(self) -> None:
        lines: list[str] = []
        steps = [[sys.executable, "-c", "import sys; sys.exit(0)"]]
        self.assertEqual(check.run_root_steps(steps=steps, out=lines.append), 0)
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("ok"))

    def test_a_failing_root_step_gives_one_and_is_named(self) -> None:
        lines: list[str] = []
        steps = [[sys.executable, "-c", "import sys; sys.exit(0)"],
                 [sys.executable, "-c", "import sys; sys.exit(3)"]]
        self.assertEqual(check.run_root_steps(steps=steps, out=lines.append), 1)
        self.assertEqual(sum(line.startswith("FAIL") for line in lines), 1)


if __name__ == "__main__":
    unittest.main()
