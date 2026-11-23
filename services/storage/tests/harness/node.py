"""A prepared storage node (service, index, state database) behind the throwaway-CA listener."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from watchpost_storage import config, node_routes, server
from watchpost_storage.service import Service

from . import api

ROOT = Path(__file__).resolve().parent.parent.parent
INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
FS_UUID = "0a1b2c3d-0000-4000-8000-000000000001"


class NodeFixture:
    """Service.prepare() has run; no recorder is started. ``api`` is the listener fixture."""

    def __init__(self, test: unittest.TestCase, *, extra_routes=None, cameras_text: str | None = None) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.media = self.base / "media"
        self.media.mkdir()
        (self.media / ".watchpost-media.toml").write_text(
            f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n')
        self.state_dir = self.base / "state"
        text = (ROOT / "tests/fixtures/contracts/full-example.toml").read_text()
        text = text.replace('root = "/srv/watchpost/media"', f'root = "{self.media}"')
        text = text.replace("reserve_bytes = 21474836480", "reserve_bytes = 0")
        if cameras_text is not None:
            text = text[:text.index("[[camera]]")] + cameras_text
        (self.base / "storage.toml").write_text(text)
        self.config = config.load(self.base / "storage.toml")
        self.service = Service(self.config, self.state_dir, uuid_of=lambda _path: FS_UUID, segment_seconds=300)
        self.service.prepare()
        test.addCleanup(self.close)
        self.state = self.service.state
        self.context = node_routes.NodeContext(
            config=self.config, index=self.service.index, state=self.state, root=self.media, service=self.service)
        router = server.Router()
        node_routes.register_node_routes(router)
        if extra_routes:
            extra_routes(router)
        self.api = api.ApiFixture(test, context=self.context, router=router)
        self.api.start(test)

    def call(self, *args, **kwargs):
        return self.api.call(*args, **kwargs)

    def close(self) -> None:
        self.service.stop.set()
        if self.service.index is not None:
            self.service.index.close()
            self.service.index = None
        if self.service.state is not None:
            self.service.state.close()
            self.service.state = None


def sidecar(camera: str, segment_id: str, start: str, end: str, *, kind: str = "continuous",
            origin: str | None = None, node: str = "storage-node") -> dict:
    """An index row source: only the fields the index stores."""
    folder = "continuous" if kind == "continuous" else "clips"
    source = {"node_id": node, "profile": "secondary"}
    if origin:
        source["origin"] = origin
    return {"segment_id": segment_id, "camera_id": camera, "kind": kind,
            "relative_path": f"{folder}/{camera}/{start[:4]}/{start[5:7]}/{start[8:10]}/{segment_id}.mp4",
            "start_utc": start, "end_utc": end, "duration_ms": 1000, "byte_length": 10, "sha256": "0" * 64,
            "source": source}
