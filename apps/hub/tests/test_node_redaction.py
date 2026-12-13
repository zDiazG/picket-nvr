"""A node message that carries a camera login in a URL never reaches a browser, whatever the status."""

import pytest

from picket_hub.camera_admin import node_parts
from picket_hub.node_errors import failure_parts, redact
from picket_hub.storage_client import StorageStatus

LEAK = "the stream rtsp://admin:secret@192.0.2.10:554/live failed"


def test_every_status_redacts_the_node_message():
    for status in (400, 404, 409, 422, 500, 503):
        _, _, message, _ = failure_parts(StorageStatus(status, "probe_failed", LEAK))
        assert "secret" not in message, status
        assert "rtsp://***@192.0.2.10:554/live" in message, status


def test_a_camera_change_keeps_the_node_code_and_redacts_the_message():
    status, code, message, _ = node_parts(StorageStatus(422, "address_invalid", LEAK))
    assert (status, code) == (422, "address_invalid")
    assert "secret" not in message


def test_redact_leaves_text_without_a_login_alone():
    assert redact("plain text, host 192.0.2.10:554") == "plain text, host 192.0.2.10:554"


@pytest.mark.parametrize("url, leaked, shown", [
    ("rtsp://admin:pa@ss@192.0.2.10:554/live", "pa@ss", "rtsp://***@192.0.2.10:554/live"),
    ("rtsp://admin:pa%2Fss@192.0.2.10:554/live", "pa%2Fss", "rtsp://***@192.0.2.10:554/live"),
    ("rtsp://admin:pa@ss%2Fword@192.0.2.10:554/live?x=1", "pa@ss%2Fword", "rtsp://***@192.0.2.10:554/live?x=1"),
])
def test_a_password_with_an_at_sign_or_a_slash_is_redacted(url, leaked, shown):
    got = redact(f"the stream {url} failed")
    assert leaked not in got
    assert f"the stream {shown} failed" == got


def test_an_at_sign_after_the_path_is_not_taken_for_a_login():
    text = "see rtsp://192.0.2.10:554/live@night"
    assert redact(text) == text
