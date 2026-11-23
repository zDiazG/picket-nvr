"""A stream that cannot be read says why: the cause ffprobe named, never the URL or a secret."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from watchpost_storage import cameras  # noqa: E402


class StreamReasonTest(unittest.TestCase):
    def test_a_rejected_login_is_named_without_the_url(self) -> None:
        text = cameras.stream_reason("rtsp://admin:hunter2@192.0.2.10:554/onvif1: 401 Unauthorized", ["hunter2"])
        self.assertEqual(text, "the stream could not be read: the camera rejected the stream login (401 or 403)")
        self.assertNotIn("hunter2", text)
        self.assertNotIn("192.0.2.10", text)

    def test_the_common_causes_have_their_own_sentence(self) -> None:
        cases = {
            "method DESCRIBE failed: 404 Not Found": "the camera has no stream at that path (404)",
            "Connection to tcp://192.0.2.10:554 failed: Connection refused": "the connection to the camera was refused",
            "Operation timed out": "the camera did not start the stream in time",
            "Network is unreachable": "the camera could not be reached on the network",
        }
        for stderr, reason in cases.items():
            with self.subTest(stderr=stderr):
                self.assertEqual(cameras.stream_reason(stderr), f"the stream could not be read: {reason}")

    def test_an_unknown_error_shows_its_last_line_shortened_and_redacted(self) -> None:
        stderr = "info\nsome unexpected failure with token abc123 " + "x" * 400
        text = cameras.stream_reason(stderr, ["abc123"])
        self.assertTrue(text.startswith("the stream could not be read: some unexpected failure with token [REDACTED]"))
        self.assertLessEqual(len(text), len("the stream could not be read: ") + 160)
        self.assertNotIn("abc123", text)

    def test_no_output_gives_the_plain_sentence(self) -> None:
        self.assertEqual(cameras.stream_reason(""), "the stream could not be read")


if __name__ == "__main__":
    unittest.main()
