"""An open low-latency stream asks again whether its viewer may still watch (ADR-0036). A revoked
grant, a disabled account or a closed browser session ends the stream within REAUTH_SECONDS."""

import asyncio
import subprocess
from pathlib import Path

import pytest

from picket_hub import live as live_module
from picket_hub.config import LiveConfig
from picket_hub.live import LiveManager, LiveSession
from tests.test_live_feed import FakeResponse, FakeStorage


@pytest.fixture(scope="module")
def stream(need_ffmpeg) -> bytes:
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "lavfi", "-i",
         "testsrc=size=160x120:rate=10", "-t", "60", "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", "-g", "10", "-f", "mp4", "-movflags",
         "frag_keyframe+empty_moov+default_base_moof", "-frag_duration", "100000", "pipe:1"],
        capture_output=True, check=True)
    return out.stdout


STEP = 5.0   # equal to the viewer's renewal interval, so the session never lapses


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def manager(stream: bytes, clock: Clock, gate: asyncio.Event) -> tuple[LiveManager, LiveSession]:
    live = LiveManager(Path("/nonexistent"), lambda _id: None, FakeStorage(FakeResponse(stream, gate)),
                       LiveConfig(), clock=clock)
    session = LiveSession(id="s1", camera_id="cam01", user_id="u1", codec="h264", last_seen=clock())
    live.sessions[session.id] = session
    return live, session


def test_a_revoked_grant_ends_the_open_stream_and_its_session(stream):
    async def scenario():
        clock, gate, answers = Clock(), asyncio.Event(), []

        async def allowed() -> bool:
            answers.append(clock())
            return len(answers) < 2   # allowed once, then revoked

        live, session = manager(stream, clock, gate)
        received = 0
        async for _fragment in live.fragments(session, allowed):
            received += 1
            clock.now += STEP   # each fragment arrives STEP seconds after the last; a session lives 30 s unrenewed
            if received > 55:
                pytest.fail("the stream kept going after the grant was revoked")
        assert len(answers) == 2, "the check ran once per interval, not on every fragment"
        assert "s1" not in live.sessions, "the live session ended with the stream"
        assert received >= 2
        await live.feeds.close()

    asyncio.run(scenario())


def test_the_check_waits_for_its_interval(stream):
    async def scenario():
        clock, gate, calls = Clock(), asyncio.Event(), []

        async def allowed() -> bool:
            calls.append(1)
            return True

        live, session = manager(stream, clock, gate)
        count = 0
        async for _fragment in live.fragments(session, allowed):
            count += 1
            clock.now += STEP
            if count >= 25:
                break
        # 25 fragments span 125 s: at most one check per 30 s, so four at most and not one per fragment
        assert 2 <= len(calls) <= 4, f"asked {len(calls)} times in {count} fragments"
        assert "s1" in live.sessions
        await live.feeds.close()

    asyncio.run(scenario())


def test_without_a_check_the_stream_is_unchanged(stream):
    async def scenario():
        clock, gate = Clock(), asyncio.Event()
        live, session = manager(stream, clock, gate)
        received = 0
        async for _fragment in live.fragments(session):
            received += 1
            if received >= 10:
                break
        assert received == 10 and "s1" in live.sessions
        await live.feeds.close()

    asyncio.run(scenario())


def test_ending_a_session_without_a_packager_stream_does_not_fail(stream):
    live, session = manager(stream, Clock(), asyncio.Event())
    assert live.end("s1") is session
    assert live.end("s1") is None
