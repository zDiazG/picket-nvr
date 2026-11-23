"""M1.4 acceptance tests on the recorder: kill at each publication boundary, and a
second camera that keeps recording while the first is offline.

The media source is a synthetic file read at real-time speed. When the environment
variable WATCHPOST_RESTREAM_URL names a loopback restreamer for the real camera, the
two-camera test also records that camera alongside the synthetic one.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from watchpost_storage import media, recovery  # noqa: E402
from watchpost_storage.publish import FAILPOINTS  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
KILLED = 137


def prepare_root(root: Path) -> Path:
    """Create a media root the way initialization would: a directory with the marker."""
    root.mkdir(parents=True, exist_ok=True)
    (root / ".watchpost-media.toml").write_text(
        f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n',
        encoding="utf-8")
    return root


def recorder_command(root: Path, camera: str, source: str, run_seconds: float, failpoint: str | None = None) -> list[str]:
    prepare_root(root)
    command = [
        sys.executable, "-m", "watchpost_storage.recorder",
        "--root", str(root), "--camera", camera, "--source", source,
        "--instance", INSTANCE, "--segment-seconds", "3", "--run-seconds", str(run_seconds),
    ]
    if failpoint:
        command += ["--failpoint", failpoint]
    return command


def start(command: list[str], log: Path) -> subprocess.Popen:
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"))
    handle = log.open("w")
    proc = subprocess.Popen(command, cwd=ROOT, env=env, start_new_session=True,
                            stdout=handle, stderr=subprocess.STDOUT)
    proc.log_handle = handle  # closed by stop_group, after the process has exited
    return proc


def stop_group(proc: subprocess.Popen) -> None:
    """Stop the recorder and the FFmpeg child in its process group, as a power cut would."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait(timeout=30)
    handle = getattr(proc, "log_handle", None)
    if handle is not None:
        handle.close()


def continuous_media_without_sidecar(root: Path) -> list[Path]:
    base = root / "continuous"
    if not base.is_dir():
        return []
    return [p for p in base.rglob("*.mp4") if not p.with_suffix(".json").exists()]


class KillAtEachBoundary(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.source = synthetic.make_fragmented_mp4(self.base / "source.mp4", seconds=30.0)
        self.source_url = f"file:{self.source}"

    def run_until_killed(self, root: Path, failpoint: str) -> None:
        log = self.base / f"run-{failpoint}.log"
        proc = start(recorder_command(root, "cam01", self.source_url, 60, failpoint), log)
        try:
            code = proc.wait(timeout=90)
        except subprocess.TimeoutExpired:
            stop_group(proc)
            self.fail(f"recorder did not reach {failpoint} within the time limit")
        finally:
            stop_group(proc)
        self.assertEqual(code, KILLED, log.read_text(errors="replace")[-500:])

    def assert_invariants(self, root: Path) -> recovery.Report:
        report = recovery.reconcile(root, INSTANCE, camera_id="cam01")
        self.assertEqual(continuous_media_without_sidecar(root), [],
                         "every media file left in place must have a sidecar")
        leftovers = list((root / ".staging" / "cam01").glob("*")) if (root / ".staging" / "cam01").exists() else []
        self.assertEqual(leftovers, [], "nothing remains in staging after reconciliation")
        for path in report.valid:
            digest, size = media.sha256_and_size(path)
            sidecar = path.with_suffix(".json")
            self.assertIn(digest, sidecar.read_text())
            self.assertGreater(size, 0)
        return report

    def test_kill_before_publication_salvages_the_closed_segment(self) -> None:
        root = self.base / "root-before"
        self.run_until_killed(root, "before_publish")
        report = self.assert_invariants(root)
        self.assertGreaterEqual(len(report.valid), 1, "a playable staging leftover is published, not lost")

    def test_kill_after_media_rename_leaves_quarantined_media_not_a_recording(self) -> None:
        root = self.base / "root-media"
        self.run_until_killed(root, "after_media_rename")
        report = self.assert_invariants(root)
        self.assertEqual(report.valid, [])

    def test_kill_after_temporary_sidecar_records_nothing(self) -> None:
        root = self.base / "root-tmp"
        self.run_until_killed(root, "after_sidecar_tmp")
        report = self.assert_invariants(root)
        self.assertEqual(report.valid, [])

    def test_kill_after_commit_keeps_the_segment(self) -> None:
        root = self.base / "root-commit"
        self.run_until_killed(root, "after_sidecar_rename")
        report = self.assert_invariants(root)
        self.assertGreaterEqual(len(report.valid), 1, "a committed segment survives the crash")

    def test_recording_resumes_after_a_crash(self) -> None:
        root = self.base / "root-resume"
        self.run_until_killed(root, "after_media_rename")
        log = self.base / "resume.log"
        proc = start(recorder_command(root, "cam01", self.source_url, 10), log)
        try:
            proc.wait(timeout=60)
        finally:
            stop_group(proc)
        self.assertEqual(proc.returncode, 0, log.read_text(errors="replace")[-500:])
        text = log.read_text()
        self.assertRegex(text, r"reconcile: valid=0 quarantined=[1-9]")
        report = self.assert_invariants(root)
        self.assertGreaterEqual(len(report.valid), 1)

    def test_every_failpoint_is_covered(self) -> None:
        self.assertEqual(set(FAILPOINTS), {"before_publish", "after_media_rename",
                                           "after_sidecar_tmp", "after_sidecar_rename"})


class TwoCameras(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "root"
        self.source = synthetic.make_fragmented_mp4(self.base / "source.mp4", seconds=30.0)

    def test_offline_camera_does_not_stop_the_other(self) -> None:
        # Camera cam02 is offline: a loopback port with nothing listening.
        offline = start(recorder_command(self.root, "cam02", "rtsp://127.0.0.1:9/offline", 14), self.base / "cam02.log")
        online = start(recorder_command(self.root, "cam01", f"file:{self.source}", 14), self.base / "cam01.log")
        try:
            offline_code = offline.wait(timeout=90)
            online_code = online.wait(timeout=90)
        finally:
            stop_group(offline)
            stop_group(online)
        self.assertEqual(online_code, 0, (self.base / "cam01.log").read_text(errors="replace")[-500:])
        self.assertEqual(offline_code, 0)
        online_text = (self.base / "cam01.log").read_text()
        offline_text = (self.base / "cam02.log").read_text()
        self.assertRegex(online_text, r"published=[1-9]")
        self.assertRegex(offline_text, r"published=0 .*restarts=[1-9]")

        cam01 = recovery.reconcile(self.root, INSTANCE, camera_id="cam01")
        self.assertGreaterEqual(len(cam01.valid), 2, "the online camera kept publishing segments")
        cam02 = recovery.reconcile(self.root, INSTANCE, camera_id="cam02")
        self.assertEqual(cam02.valid, [], "the offline camera published nothing")

    @unittest.skipUnless(os.environ.get("WATCHPOST_RESTREAM_URL"),
                         "set WATCHPOST_RESTREAM_URL to a loopback restreamer for the real camera")
    def test_real_camera_records_alongside_the_synthetic_one(self) -> None:
        real_url = os.environ["WATCHPOST_RESTREAM_URL"]
        if not real_url.startswith(("rtsp://127.0.0.1:", "rtsp://localhost:")):
            self.fail("WATCHPOST_RESTREAM_URL must be a loopback restreamer address")
        real = start(recorder_command(self.root, "cam01", real_url, 25), self.base / "real.log")
        synthetic_proc = start(recorder_command(self.root, "cam03", f"file:{self.source}", 25), self.base / "synthetic.log")
        try:
            real_code = real.wait(timeout=120)
            synthetic_code = synthetic_proc.wait(timeout=120)
        finally:
            stop_group(real)
            stop_group(synthetic_proc)
        self.assertEqual(real_code, 0)
        self.assertEqual(synthetic_code, 0)
        self.assertRegex((self.base / "real.log").read_text(), r"published=[1-9]")
        self.assertGreaterEqual(len(recovery.reconcile(self.root, INSTANCE, camera_id="cam01").valid), 2)


class RootGuard(unittest.TestCase):
    def test_recorder_refuses_a_root_of_another_instance_and_changes_nothing(self) -> None:
        synthetic.require_ffmpeg(self)
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "root"
            root.mkdir()
            (root / ".watchpost-media.toml").write_text(
                'version = 1\ncomponent = "storage"\ninstance_id = "11111111-2222-4333-8444-555555555555"\n'
                'creation_release = "0.1.0"\n', encoding="utf-8")
            marker_before = (root / ".watchpost-media.toml").read_bytes()
            source = synthetic.make_fragmented_mp4(base / "src.mp4", seconds=4.0)
            command = recorder_command(root, "cam01", f"file:{source}", 5)
            # The node is configured with INSTANCE; the root belongs to another instance.
            # recorder_command() prepared the root with INSTANCE, so the foreign marker is put back.
            (root / ".watchpost-media.toml").write_bytes(marker_before)
            result = subprocess.run(command, cwd=ROOT, env=dict(os.environ, PYTHONPATH=str(ROOT / "src")),
                                    capture_output=True, text=True, timeout=60)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("RootRefused", result.stderr)
            self.assertFalse((root / "continuous").exists())
            self.assertFalse((root / ".staging").exists())


if __name__ == "__main__":
    unittest.main()
