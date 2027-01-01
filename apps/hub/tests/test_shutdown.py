"""Stopping the hub while a live stream is open must still reach the application shutdown."""

from __future__ import annotations

import asyncio
import socket
import time

import httpx
import uvicorn

from picket_hub import __main__ as entry


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_the_server_is_started_with_a_graceful_shutdown_limit(monkeypatch, tmp_path):
    seen = {}
    monkeypatch.setattr(entry, "load", lambda path: type("C", (), {"listen_host": "127.0.0.1", "listen_port": 1})())
    monkeypatch.setattr(entry, "create_app", lambda config: object())
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kw: seen.update(kw))
    assert entry.main(["--config", str(tmp_path / "hub.toml")]) == 0
    assert seen["timeout_graceful_shutdown"] == entry.SHUTDOWN_GRACE_SECONDS
    assert 0 < entry.SHUTDOWN_GRACE_SECONDS <= 30


def test_an_open_stream_does_not_hold_the_shutdown_past_the_limit():
    events = []

    async def app(scope, receive, send):
        """A stream that never ends and never looks at the client, like a relay waiting on FFmpeg."""
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                if message["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                else:
                    events.append("application shutdown")
                    await send({"type": "lifespan.shutdown.complete"})
                    return
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"video/mp4")]})
        await send({"type": "http.response.body", "body": b"x", "more_body": True})
        await asyncio.sleep(3600)

    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           timeout_graceful_shutdown=1))

    async def scenario() -> float:
        serving = asyncio.create_task(server.serve())
        while not server.started:
            await asyncio.sleep(0.02)
        async with httpx.AsyncClient() as client:
            async with client.stream("GET", f"http://127.0.0.1:{port}/live") as response:
                await response.aiter_raw().__anext__()
                began = time.monotonic()
                server.should_exit = True
                await asyncio.wait_for(serving, 10)
                return time.monotonic() - began

    elapsed = asyncio.run(scenario())
    assert events == ["application shutdown"]
    assert elapsed < 5
