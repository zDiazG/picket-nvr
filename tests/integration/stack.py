"""The storage node and the hub, started together for the integration test.

The node runs in this process: the real Service, its recorder, index and HTTPS API, with
a synthetic camera. Its recorder reads a file that FFmpeg plays at real-time speed (the
`file:` source the recorder accepts for direct sources). The restreamer is the test double
from the storage suite; it serves the live relay from a file. The hub runs as its own
process, `python -m picket_hub`, and reaches the node over mutual TLS with the certificates
issued here. Nothing in this module touches a real camera, a real host or a real account.
"""

from __future__ import annotations

import os
import shutil

import socket
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

TESTS = Path(__file__).resolve().parent
ROOT = TESTS.parents[1]
STORAGE_SRC = ROOT / "services/storage/src"
STORAGE_TESTS = ROOT / "services/storage/tests"
HUB_SRC = ROOT / "apps/hub/src"

# Test doubles and the storage package come from the component trees, not copies.
sys.path[:0] = [str(STORAGE_SRC), str(STORAGE_TESTS)]
from harness import fake_restreamer, pki, synthetic  # noqa: E402
from picket_storage import config as storage_config  # noqa: E402
from picket_storage.service import Service  # noqa: E402

INSTANCE = "3f6c0e0a-7c1e-4a55-9a43-1c2c9d8a5b10"
FILESYSTEM = "0a1b2c3d-0000-4000-8000-000000000001"
NODE_ID = "storage-01"
CAMERA = "cam01"
HUB_ORIGIN = "https://picket.integration.test"
ADMIN = "integration-admin"
ADMIN_PASSWORD = "Lantern-Gravel-Quorum-82"
SEGMENT_SECONDS = 3


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def utc_text(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class Stack:
    """Storage node plus hub. ``start`` returns when the hub answers its health route."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.media = base / "media"
        # The restreamer's control socket must fit the 100-byte Unix socket path limit, so the
        # node's state directory is short. Its contents are removed on close.
        self.state = Path(tempfile.mkdtemp(prefix="pk-state-"))
        self.credentials = base / "credentials"
        self.record = base / "restreamer-record"
        self.hub_dir = base / "hub"
        self.hub_port = free_port()
        self.node_port = free_port()
        self.service: Service | None = None
        self.hub_process: subprocess.Popen | None = None
        self.hub_log = base / "hub.log"
        self.started_utc: datetime | None = None

    @property
    def hub_url(self) -> str:
        return f"http://127.0.0.1:{self.hub_port}"

    @property
    def node_url(self) -> str:
        return f"https://127.0.0.1:{self.node_port}"

    # -- certificates and files ------------------------------------------------------------

    def issue_certificates(self) -> None:
        pki_dir = self.base / "pki"
        authority = pki.Authority(pki_dir, "picket-integration-ca")
        server_cert, server_key = authority.issue(
            "storage", f"/CN={NODE_ID}", usage="serverAuth",
            san=f"IP:127.0.0.1,URI:urn:picket:node:storage:{NODE_ID}")
        hub_cert, hub_key = authority.issue("hub", "/OU=hub/CN=hub-01")
        self.ca = authority.certificate
        self.server_cert = server_cert
        self.hub_cert = hub_cert
        self.hub_key = hub_key
        self.credentials.mkdir(mode=0o700)
        # The node reads its TLS key from a credential named in the configuration.
        shutil.copyfile(server_key, self.credentials / "storage-tls-key")
        os.chmod(self.credentials / "storage-tls-key", 0o600)
        # The camera login the configuration names. It is a placeholder: the file source never
        # opens the camera, and no camera is contacted.
        (self.credentials / "camera-cam01").write_text("picket-test:not-a-camera-password\n")
        os.chmod(self.credentials / "camera-cam01", 0o600)

    def write_storage_config(self) -> Path:
        self.media.mkdir()
        (self.media / ".picket-media.toml").write_text(
            f'version = 1\ncomponent = "storage"\ninstance_id = "{INSTANCE}"\ncreation_release = "0.1.0"\n')
        path = self.base / "storage.toml"
        path.write_text(f"""schema = 1
instance_id = "{INSTANCE}"

[media]
root = "{self.media}"
filesystem_uuid = "{FILESYSTEM}"
reserve_bytes = 0
segment_seconds = 10

[retention.continuous]
max_age_days = 1
max_bytes_per_camera = 1073741824

[retention.clips]
max_age_days = 1
max_bytes = 1073741824

[listen]
address = "127.0.0.1"
port = {self.node_port}
tls_certificate = "{self.server_cert}"
tls_key_credential = "storage-tls-key"
client_ca = "{self.ca}"
public_origin = "https://127.0.0.1:{self.node_port}"

[restream]
port = {free_port()}
live_relays = 4

[[camera]]
id = "{CAMERA}"
name = "Synthetic camera"
vendor = "synthetic"
onvif = "192.0.2.21:5000"
profile = "main"
credential = "camera-cam01"
main_path = "/live/main"
""")
        return path

    # -- storage node ----------------------------------------------------------------------

    def start_node(self) -> None:
        self.issue_certificates()
        config = storage_config.load(self.write_storage_config())
        # One synthetic camera source: a clip FFmpeg plays in real time, looped.
        source = synthetic.make_camera_like_source(self.base / "camera-source.mkv", seconds=8, audio=True)
        # The live relay reads the restreamer's stream of the same camera from a file.
        self.record.mkdir()
        live_source = synthetic.make_fragmented_mp4(self.record / f"stream-{CAMERA}_main.mp4", seconds=6)
        assert live_source.is_file()
        # The hub opens SD first. It is another stream name on the restreamer.
        shutil.copyfile(live_source, self.record / f"stream-{CAMERA}_live_sd.mp4")
        # With "hold", the fake keeps the connection open after the file's bytes, so the live path
        # sees no end of stream. The bytes it then sends are filler, not MP4: the hub reads only the
        # first fragments, and the test stops there.
        (self.record / "hold").write_text("")
        (self.base / "restreamer-bin").mkdir()
        binary = fake_restreamer.make(self.base / "restreamer-bin", self.record)
        self.source = source
        self.service = Service(
            config, self.state, uuid_of=lambda _path: FILESYSTEM,
            restream_port=config.restream_port, restreamer_binary=str(binary),
            credentials_dir=self.credentials, source_for=lambda _camera: f"file:{source}",
            segment_seconds=SEGMENT_SECONDS, api_port=self.node_port)
        self.service.prepare()
        self.service.start_restreamer()
        self.service.start_recorders()
        self.service.start_scrub()
        if not self.service.start_api():
            raise RuntimeError("the storage node API did not start")
        self.started_utc = datetime.now(timezone.utc)

    # -- hub -------------------------------------------------------------------------------

    def write_hub_config(self) -> Path:
        self.hub_dir.mkdir(mode=0o700)
        path = self.base / "hub.toml"
        path.write_text(f"""data_dir = "{self.hub_dir}"
public_origin = "{HUB_ORIGIN}"
trust_forwarded_for = false

[listen]
host = "127.0.0.1"
port = {self.hub_port}

[storage]
base_url = "{self.node_url}"
node_id = "{NODE_ID}"
client_cert = "{self.hub_cert}"
client_key = "{self.hub_key}"
ca = "{self.ca}"

# The hub lists the cameras in its own configuration and those added through its API. The
# node's camera is named here; its stream still comes from the node's relay.
[[cameras]]
id = "{CAMERA}"
name = "Synthetic camera"
""")
        return path

    def create_admin(self, config: Path) -> None:
        password_file = self.base / "admin-password"
        password_file.write_text(ADMIN_PASSWORD + "\n")
        os.chmod(password_file, 0o600)
        env = {**os.environ, "PYTHONPATH": str(HUB_SRC), "PICKET_PASSWORD_FILE": str(password_file)}
        done = subprocess.run(
            [sys.executable, "-m", "picket_hub.admin", "--config", str(config),
             "create-user", ADMIN, "--role", "admin"],
            env=env, capture_output=True, text=True, timeout=120)
        if done.returncode != 0:
            raise RuntimeError(f"create-user failed: {done.stderr.strip()}")

    def start_hub(self, python: Path) -> None:
        config = self.write_hub_config()
        self.create_admin(config)
        env = {**os.environ, "PYTHONPATH": str(HUB_SRC)}
        log = self.hub_log.open("w")
        self.hub_process = subprocess.Popen(
            [str(python), "-m", "picket_hub", "--config", str(config)],
            env=env, stdout=log, stderr=subprocess.STDOUT, cwd=self.base)
        log.close()
        self.wait_for_hub()

    def wait_for_hub(self, timeout: float = 60.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.hub_process is not None and self.hub_process.poll() is not None:
                raise RuntimeError(f"the hub exited early; see {self.hub_log}")
            try:
                if httpx.get(f"{self.hub_url}/api/v1/health", timeout=2).status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        raise RuntimeError(f"the hub did not answer its health route; see {self.hub_log}")

    # -- teardown --------------------------------------------------------------------------

    def close(self) -> None:
        if self.hub_process is not None and self.hub_process.poll() is None:
            self.hub_process.terminate()
            try:
                self.hub_process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                self.hub_process.kill()
                self.hub_process.wait(timeout=15)
        if self.service is not None:
            self.service.shutdown()
            self.service = None
        shutil.rmtree(self.state, ignore_errors=True)


def sign_in(base_url: str) -> tuple[str, str]:
    """Sign in as the admin. Returns the session cookie value and the CSRF token."""
    response = httpx.post(f"{base_url}/api/v1/session", headers={"Origin": HUB_ORIGIN},
                          json={"user_name": ADMIN, "password": ADMIN_PASSWORD}, timeout=30)
    if response.status_code != 200:
        raise RuntimeError(f"sign-in answered {response.status_code}: {response.text[:200]}")
    cookie = response.cookies.get("__Host-picket-session")
    if not cookie:
        raise RuntimeError("sign-in set no session cookie")
    return cookie, response.json()["csrf_token"]
