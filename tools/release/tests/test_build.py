import contextlib
import gzip
import hashlib
import importlib.util
import io
import json
import os
import re
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

_TOOL = Path(__file__).resolve().parents[1] / "build.py"
_spec = importlib.util.spec_from_file_location("release_build", _TOOL)
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)

MANIFEST = """\
schema = 1
release = "unreleased"
repository = "sample"

[components.contracts]
path = "contracts"
ref = "dev"

[components.hub]
path = "apps/hub"
ref = "dev"
"""

GIT_ENV = {
    "GIT_AUTHOR_NAME": "Sample Author",
    "GIT_AUTHOR_EMAIL": "author@example.invalid",
    "GIT_COMMITTER_NAME": "Sample Author",
    "GIT_COMMITTER_EMAIL": "author@example.invalid",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def git(repo: Path, *args: str) -> str:
    env = dict(os.environ, **GIT_ENV)
    proc = subprocess.run(["git", "-C", str(repo), *args], env=env,
                          capture_output=True, text=True, check=True)
    return proc.stdout.strip()


def write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def commit_all(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", message)
    return git(repo, "rev-parse", "HEAD")


def make_repo(root: Path, manifest: str = MANIFEST) -> Path:
    repo = root / "sample"
    repo.mkdir(parents=True)
    git(repo, "init", "-q")
    write(repo, "manifest/release.toml", manifest)
    write(repo, "contracts/schema.json", '{"type": "object"}\n')
    write(repo, "contracts/README.md", "contracts\n")
    write(repo, "apps/hub/src/app.py", "print('hub')\n")
    write(repo, "apps/hub/src/run.sh", "#!/bin/sh\necho run\n")
    os.chmod(repo / "apps/hub/src/run.sh", 0o755)
    write(repo, ".gitignore", "*.log\n")
    write(repo, "README.md", "sample\n")
    commit_all(repo, "feat: initial sample")
    # Ignored and untracked-by-design files must not reach the archive.
    write(repo, "apps/hub/debug.log", "local only\n")
    return repo


def read_tar_gz(path: Path) -> dict[str, tuple[tarfile.TarInfo, bytes | None]]:
    members = {}
    with tarfile.open(path, mode="r:gz") as tf:
        for member in tf.getmembers():
            data = None
            if member.isfile():
                with tf.extractfile(member) as fh:
                    data = fh.read()
            members[member.name] = (member, data)
    return members


def read_sums(path: Path) -> dict[str, str]:
    sums = {}
    for line in path.read_text().splitlines():
        digest, name = line.split("  ", 1)
        sums[name] = digest
    return sums


class ReleaseBundleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.repo = make_repo(self.root)
        self.commit = git(self.repo, "rev-parse", "HEAD")
        self.short = self.commit[:12]

    def build(self, out_name="out", **kwargs):
        out = self.root / out_name
        bundle = build.build_bundle(self.repo, "HEAD", out, **kwargs)
        return out, bundle

    def test_bundle_lists_tracked_component_files_only(self):
        out, bundle = self.build()
        contracts = out / f"contracts-{self.short}.tar.gz"
        hub = out / f"hub-{self.short}.tar.gz"
        self.assertTrue(contracts.is_file())
        self.assertTrue(hub.is_file())

        members = read_tar_gz(hub)
        # tarfile reports directory names without the trailing slash.
        self.assertEqual(
            sorted(members),
            sorted([f"hub-{self.short}/src", f"hub-{self.short}/src/app.py",
                    f"hub-{self.short}/src/run.sh"]),
        )
        self.assertTrue(members[f"hub-{self.short}/src"][0].isdir())
        self.assertNotIn(f"hub-{self.short}/debug.log", members)
        self.assertEqual(members[f"hub-{self.short}/src/app.py"][1], b"print('hub')\n")
        self.assertEqual(members[f"hub-{self.short}/src/run.sh"][0].mode & 0o777, 0o755)
        # The root README and the other component are not part of the hub archive.
        self.assertNotIn(f"hub-{self.short}/README.md", members)

        self.assertEqual(bundle["commit"], self.commit)
        self.assertEqual(bundle["version"], self.short)
        self.assertEqual(bundle["repository"], "sample")
        self.assertFalse(bundle["source_tree_dirty"])
        self.assertRegex(bundle["built_at"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        names = [record["name"] for record in bundle["components"]]
        self.assertEqual(names, ["contracts", "hub"])

        on_disk = json.loads((out / "bundle.json").read_text())
        self.assertEqual(on_disk, bundle)
        for record in on_disk["components"]:
            archive = out / record["archive"]
            self.assertEqual(record["size"], archive.stat().st_size)
            self.assertEqual(record["sha256"], hashlib.sha256(archive.read_bytes()).hexdigest())

    def test_checksums_cover_every_archive(self):
        out, bundle = self.build()
        sums = read_sums(out / "SHA256SUMS")
        archives = sorted(record["archive"] for record in bundle["components"])
        self.assertEqual(sorted(sums), archives)
        for name, digest in sums.items():
            self.assertEqual(digest, hashlib.sha256((out / name).read_bytes()).hexdigest())

    def test_same_ref_gives_byte_identical_archives(self):
        first, _ = self.build("first")
        # Changing mtimes of the working tree must not change the archives either.
        for path in self.repo.rglob("*"):
            if path.is_file() and ".git" not in path.parts:
                os.utime(path, (1_000_000_000, 1_000_000_000))
        second, _ = self.build("second")
        for name in [f"contracts-{self.short}.tar.gz", f"hub-{self.short}.tar.gz"]:
            self.assertEqual((first / name).read_bytes(), (second / name).read_bytes(), name)
        self.assertEqual((first / "SHA256SUMS").read_bytes(), (second / "SHA256SUMS").read_bytes())

    def test_archive_headers_are_normalized(self):
        out, _ = self.build()
        archive = out / f"hub-{self.short}.tar.gz"
        raw = archive.read_bytes()
        # gzip header: magic, deflate, no FNAME flag, mtime 0.
        self.assertEqual(raw[:2], b"\x1f\x8b")
        self.assertEqual(raw[3], 0)
        self.assertEqual(raw[4:8], b"\x00\x00\x00\x00")
        for name, (member, _) in read_tar_gz(archive).items():
            self.assertEqual(member.mtime, 0, name)
            self.assertEqual((member.uid, member.gid), (0, 0), name)
            self.assertEqual((member.uname, member.gname), ("", ""), name)
        with gzip.open(archive, "rb") as fh:
            tar_bytes = fh.read()
        names = [m.name for m in tarfile.open(fileobj=io.BytesIO(tar_bytes)).getmembers()]
        self.assertEqual(names, sorted(names))

    def test_dirty_tree_is_refused_unless_allowed(self):
        write(self.repo, "contracts/schema.json", '{"type": "changed"}\n')
        with self.assertRaisesRegex(build.BuildError, "uncommitted changes"):
            self.build("refused")
        out, bundle = self.build("allowed", allow_dirty=True)
        self.assertTrue(bundle["source_tree_dirty"])
        # The archive holds the committed content, not the edited working file.
        members = read_tar_gz(out / f"contracts-{self.short}.tar.gz")
        self.assertEqual(members[f"contracts-{self.short}/schema.json"][1], b'{"type": "object"}\n')

    def test_missing_component_path_is_refused(self):
        manifest = MANIFEST + '\n[components.ghost]\npath = "services/ghost"\nref = "dev"\n'
        repo = make_repo(self.root / "missing", manifest=manifest)
        with self.assertRaisesRegex(build.BuildError, "services/ghost"):
            build.build_bundle(repo, "HEAD", self.root / "missing-out")
        self.assertFalse((self.root / "missing-out").exists())

    def test_refs_that_are_not_commits_are_refused(self):
        with self.assertRaisesRegex(build.BuildError, "does not name a commit"):
            build.build_bundle(self.repo, "HEAD^{tree}", self.root / "tree-out")
        with self.assertRaisesRegex(build.BuildError, "does not name a commit"):
            build.build_bundle(self.repo, "no-such-ref", self.root / "nope-out")

    def test_ref_selects_that_commit_not_the_working_tree(self):
        first = self.commit
        write(self.repo, "contracts/schema.json", '{"type": "v2"}\n')
        second = commit_all(self.repo, "feat: contracts v2")
        old_out = self.root / "old"
        bundle = build.build_bundle(self.repo, first, old_out)
        self.assertEqual(bundle["commit"], first)
        members = read_tar_gz(old_out / f"contracts-{first[:12]}.tar.gz")
        self.assertEqual(members[f"contracts-{first[:12]}/schema.json"][1], b'{"type": "object"}\n')

    def test_manifest_version_prefixes_the_sha(self):
        repo = make_repo(self.root / "versioned", manifest='version = "0.4.0"\n' + MANIFEST)
        sha = git(repo, "rev-parse", "HEAD")[:12]
        out = self.root / "versioned-out"
        bundle = build.build_bundle(repo, "HEAD", out)
        self.assertEqual(bundle["version"], f"0.4.0-{sha}")
        self.assertTrue((out / f"hub-0.4.0-{sha}.tar.gz").is_file())
        self.assertEqual(sorted(read_sums(out / "SHA256SUMS")),
                         sorted([f"contracts-0.4.0-{sha}.tar.gz", f"hub-0.4.0-{sha}.tar.gz"]))


class CommandLineTests(unittest.TestCase):
    def test_cli_returns_error_for_dirty_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repo = make_repo(root)
            write(repo, "contracts/README.md", "edited\n")
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = build.main(["--repo", str(repo), "--out", str(root / "cli-out")])
            self.assertEqual(code, 1)
            self.assertIn("uncommitted changes", stderr.getvalue())
            self.assertFalse((root / "cli-out").exists())


if __name__ == "__main__":
    unittest.main()
