import importlib.machinery
import importlib.util
import subprocess
import tempfile
import unittest
from pathlib import Path

# tools/ci/release-archive-check has no .py suffix, so load it by path.
_TOOL = Path(__file__).resolve().parents[1] / "ci" / "release-archive-check"
_loader = importlib.machinery.SourceFileLoader("picket_release_archive", str(_TOOL))
archive = importlib.util.module_from_spec(importlib.util.spec_from_loader("picket_release_archive", _loader))
_loader.exec_module(archive)


class RuleMatching(unittest.TestCase):
    def test_a_name_without_a_slash_matches_any_directory_of_that_name(self) -> None:
        self.assertTrue(archive.rule_matches("tests", "tests/test_a.py"))
        self.assertTrue(archive.rule_matches("tests", "services/storage/tests/test_a.py"))
        self.assertFalse(archive.rule_matches("tests", "services/storage/testsuite/a.py"))

    def test_a_glob_without_a_slash_matches_the_file_name(self) -> None:
        self.assertTrue(archive.rule_matches("*.test.tsx", "apps/web/src/App.test.tsx"))
        self.assertFalse(archive.rule_matches("*.test.tsx", "apps/web/src/App.tsx"))

    def test_a_path_with_a_slash_matches_that_path_and_what_is_under_it(self) -> None:
        self.assertTrue(archive.rule_matches("tools/check", "tools/check"))
        self.assertTrue(archive.rule_matches("apps/web/src/test", "apps/web/src/test/setup.ts"))
        self.assertFalse(archive.rule_matches("tools/check", "tools/checkers/a.py"))
        self.assertFalse(archive.rule_matches("tools/check", "other/tools/check"))


class ArchiveCheck(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.write("README.md", "readme\n")
        self.write("src/app.py", "print('app')\n")
        self.write("tests/test_app.py", "def test_app():\n    pass\n")
        self.write(".gitattributes", "tests export-ignore\n")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "init")
        self.lines: list[str] = []

    def git(self, *args: str) -> None:
        subprocess.run(["git", "-C", str(self.repo), *args], check=True, capture_output=True)

    def write(self, rel: str, text: str) -> None:
        path = self.repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def run_check(self, required: list[str]) -> int:
        return archive.check_archive(self.repo, "HEAD", required=required, descriptor=False,
                                     out=self.lines.append)

    def test_an_archive_without_tests_passes(self) -> None:
        self.assertEqual(self.run_check(["README.md", "src/app.py"]), 0)
        self.assertIn("ok: release archive", self.lines)

    def test_a_tests_directory_that_no_rule_excludes_fails(self) -> None:
        self.git("rm", "-q", ".gitattributes")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "drop rule")
        self.assertEqual(self.run_check(["README.md", "src/app.py"]), 1)
        self.assertTrue(any("test, ci or qa directory" in line for line in self.lines))

    def test_a_missing_runtime_path_fails(self) -> None:
        self.assertEqual(self.run_check(["README.md", "src/missing.py"]), 1)
        self.assertTrue(any("src/missing.py" in line for line in self.lines))


if __name__ == "__main__":
    unittest.main()
