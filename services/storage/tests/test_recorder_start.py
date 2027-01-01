"""The first frames of a recorder run.

A camera profile that sat idle can open with one frame left over from its previous session. The
media is real: FFmpeg moves every frame but the first ahead by the idle time. Nothing here needs a
camera.
"""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from harness import synthetic  # noqa: E402
from picket_storage import fmp4  # noqa: E402
from picket_storage.recorder import CameraRecorder  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
SECONDS = 12


class FirstFrames(unittest.TestCase):
    def setUp(self) -> None:
        synthetic.require_ffmpeg(self)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.clean = synthetic.make_camera_like_source(self.base / "clean.mkv", seconds=SECONDS, fps=10)

    def record(self, source: Path) -> list[Path]:
        recorder = CameraRecorder(root=self.base / source.stem, camera_id="cam01", source_url=f"file:{source}",
                                  instance_id=INSTANCE, segment_seconds=2)
        recorder.staging.mkdir(parents=True)
        command = recorder._command("run", self.base / f"{source.stem}.csv")
        at = command.index("-re")
        del command[at:at + 3]          # -re -stream_loop -1
        subprocess.run(command, check=True, timeout=60, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return sorted(recorder.staging.glob("*.mp4"))

    def check(self, files: list[Path]) -> None:
        spans = [fmp4.written_seconds(path)["video"] for path in files]
        self.assertAlmostEqual(sum(spans), SECONDS, delta=0.5, msg=str(spans))
        self.assertLessEqual(max(spans), 3.5, spans)     # a cut can wait for the next keyframe, 1 s away
        frames = sum(fmp4.scan(path).sample_count("video") for path in files)
        self.assertEqual(frames, SECONDS * 10)

    def test_a_frame_left_from_an_old_session_does_not_stretch_the_first_segment(self) -> None:
        stale = self.base / "stale.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-y", "-i", str(self.clean), "-c", "copy",
                        "-bsf:v", r"setts=ts=if(eq(N\,0)\,TS\,TS+2588/TB)", str(stale)], check=True, timeout=60)
        self.check(self.record(stale))

    def test_a_clean_start_is_left_alone(self) -> None:
        self.check(self.record(self.clean))


if __name__ == "__main__":
    unittest.main()
