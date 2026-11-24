"""When the storage node does not answer, the hub fails later requests at once for a short hold
instead of making every page wait for the connect timeout. The health poll still probes the
node and a successful answer ends the hold."""

import asyncio

from tests.conftest import make_config
from tests.harness.stub_storage import StubStorage
from picket_hub import storage_client as module
from picket_hub.storage_client import StorageClient, StorageUnavailable

import pytest


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def counting(client):
    calls = []
    send = client._client.send

    async def wrapped(request, **kwargs):
        calls.append(request.url.path)
        return await send(request, **kwargs)
    client._client.send = wrapped
    return calls


def test_requests_fail_at_once_while_the_node_is_held_down(tmp_path, pki):
    async def run():
        clock = Clock()
        client = StorageClient(make_config(tmp_path, pki, "https://127.0.0.1:9").storage, clock=clock)
        calls = counting(client)
        try:
            with pytest.raises(StorageUnavailable):
                await client.health()
            assert calls == ["/v1/health"]
            with pytest.raises(StorageUnavailable, match="a moment ago"):
                await client.cameras()
            assert calls == ["/v1/health"]              # no network attempt during the hold
            with pytest.raises(StorageUnavailable):
                await client.health_with_fingerprint()  # the poll still probes
            assert len(calls) == 2
            clock.now += module.DOWN_HOLD_SECONDS + 1
            with pytest.raises(StorageUnavailable):
                await client.health()
            assert len(calls) == 3                      # the hold expired: a real attempt again
        finally:
            await client.aclose()
    asyncio.run(run())


def test_a_successful_probe_ends_the_hold(tmp_path, pki, media):
    async def run(url):
        clock = Clock()
        client = StorageClient(make_config(tmp_path, pki, url).storage, clock=clock)
        try:
            client._down_until = clock.now + 600
            with pytest.raises(StorageUnavailable, match="a moment ago"):
                await client.health()
            data, _ = await client.health_with_fingerprint()
            assert isinstance(data, dict)
            assert isinstance(await client.health(), dict)
        finally:
            await client.aclose()
    with StubStorage(pki.server_cert, pki.server_key, pki.ca, media.files, media.intervals) as stub:
        asyncio.run(run(stub.url))
