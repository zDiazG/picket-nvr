"""The hub refuses a storage node whose certificate serial is on the revocation list beside its
CA certificate, over real mutual TLS against the stub node."""

import asyncio
import json
import os
import shutil
import ssl

import pytest

from tests.conftest import make_config
from tests.harness.stub_storage import StubStorage
from picket_hub.storage_client import StorageClient, StorageUnavailable


def serial_of(certificate) -> int:
    return int(ssl._ssl._test_decode_cert(str(certificate))["serialNumber"], 16)


@pytest.fixture
def trust(tmp_path, pki):
    """A config whose CA certificate sits in its own directory, so the list beside it is per test."""
    store = tmp_path / "pki"
    store.mkdir()
    shutil.copy(pki.ca, store / "ca.crt")

    def configure(url):
        config = make_config(tmp_path, pki, url)
        object.__setattr__(config.storage, "ca", store / "ca.crt")
        return config
    return store / "revoked.json", configure


def write_list(path, *serials, raw=None):
    """Write the list the way ``pki revoke`` does: a new file renamed over the old one."""
    if raw is None:
        entries = [{"serial": s, "role": "storage", "node_id": "storage-test", "fingerprint": "", "reason": "test",
                    "revoked": "2026-11-24T10:00:00+0000"} for s in serials]
        raw = json.dumps({"schema": 1, "revoked": entries}, indent=1) + "\n"
    scratch = path.with_suffix(".tmp")
    scratch.write_text(raw)
    os.replace(scratch, path)


def health(config):
    async def run():
        client = StorageClient(config.storage)
        try:
            return await client.health()
        finally:
            await client.aclose()
    return asyncio.run(run())


def test_a_revoked_storage_node_is_refused_before_any_request(trust, pki, media):
    path, configure = trust
    write_list(path, serial_of(pki.server_cert))
    with StubStorage(pki.server_cert, pki.server_key, pki.ca, media.files, media.intervals) as stub:
        with pytest.raises(StorageUnavailable, match="revoked"):
            health(configure(stub.url))
        assert stub.requests == []
        write_list(path, serial_of(pki.server_cert) + 1000)   # another serial: the node passes
        assert health(configure(stub.url))["role"] == "storage"


def test_the_node_passes_again_once_the_list_is_removed(trust, pki, media):
    path, configure = trust
    write_list(path, serial_of(pki.server_cert))
    with StubStorage(pki.server_cert, pki.server_key, pki.ca, media.files, media.intervals) as stub:
        with pytest.raises(StorageUnavailable, match="revoked"):
            health(configure(stub.url))
        path.unlink()
        assert health(configure(stub.url))["role"] == "storage"


def test_a_corrupted_list_refuses_the_node(trust, pki, media, caplog):
    path, configure = trust
    write_list(path, raw='{"schema": 1, "revoked": [')
    with StubStorage(pki.server_cert, pki.server_key, pki.ca, media.files, media.intervals) as stub:
        with caplog.at_level("ERROR", logger="picket_hub.revocation"):
            with pytest.raises(StorageUnavailable, match="revoked"):
                health(configure(stub.url))
        assert "not valid JSON" in caplog.text
        assert stub.requests == []


def test_a_revoke_written_while_the_hub_runs_takes_effect_on_a_pooled_connection(trust, pki, media):
    path, configure = trust
    with StubStorage(pki.server_cert, pki.server_key, pki.ca, media.files, media.intervals) as stub:
        config = configure(stub.url)

        async def run():
            client = StorageClient(config.storage)
            try:
                assert (await client.health())["role"] == "storage"
                write_list(path, serial_of(pki.server_cert))
                with pytest.raises(StorageUnavailable, match="revoked"):
                    await client.health()
                with pytest.raises(StorageUnavailable, match="revoked"):   # a fresh handshake too
                    await client.health()
            finally:
                await client.aclose()
        asyncio.run(run())
        # the pooled connection carried the second request; the third never left the hub
        assert [r["path"] for r in stub.requests] == ["/v1/health", "/v1/health"]
