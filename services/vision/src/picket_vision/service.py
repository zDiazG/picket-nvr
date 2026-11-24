"""The vision node service: one process that owns capture, recording and the spool.

Start-up order, each step refusing to continue on failure:

  1. the configuration loads and the client certificate for storage can be read
  2. the cache and spool directories exist; the spool is scanned, so footage that was
     waiting before a restart is still delivered
  3. the restreamer starts (when a binary is set) and is supervised
  4. one capture per camera starts; a camera that cannot connect backs off by itself and
     never stops the others
  5. a drain thread uploads the spool, a maintenance tick decides segments, applies bounds,
     evaluates alerts and writes a status file

SIGTERM and SIGINT close the open segments, hand them to recording and stop. Detection is
off: frames are decoded only when ``decode_frames`` is set, which nothing consumes yet.
Camera credentials stay with the restreamer; capture reads loopback streams only.

Run: ``python3 -m picket_vision.service --config /etc/picket/vision.toml``
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import threading
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import alerts, config as config_module
from .capture import CameraCapture, CaptureSettings, SegmentFile, choose_preset
from .recording import RecordingManager, Spool
from .restreamer import Restreamer, stream_name
from .uploader import HttpsUploader, Uploader

TICK_SECONDS = 5.0
DRAIN_SECONDS = 2.0
RESTREAMER_DOWN_LIMIT_S = 120.0
DEFAULT_WORKING_SIZE = (1280, 720)


def restream_url(port: int, camera: config_module.Camera) -> str:
    """Loopback restreamer address for a camera's main profile."""
    return f"rtsp://127.0.0.1:{port}/{stream_name(camera)}"


class StartRefused(RuntimeError):
    """The node cannot start safely; the message never holds a secret."""


@dataclass
class Service:
    config: config_module.Config
    state_dir: Path
    restream_port: int | None = None
    restreamer_binary: str | None = None     # None: no restreamer is supervised (tests, direct sources)
    credentials_dir: Path | None = None
    ffmpeg: str = "ffmpeg"
    hwaccel: str | None = None
    device: str | None = None
    decode_frames: bool = False
    segment_seconds: int = 10
    uploader: Uploader | None = None         # None: HTTPS client built from the configuration
    channels: list[alerts.Channel] = field(default_factory=list)
    source_for: Callable[[config_module.Camera], str] | None = None
    capture_overrides: dict = field(default_factory=dict)
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)

    def __post_init__(self) -> None:
        self.stop = threading.Event()
        self.started_at = self.clock()
        self.restream_port = self.restream_port or self.config.restream_port
        self.restreamer: Restreamer | None = None
        self.captures: dict[str, CameraCapture] = {}
        self.threads: list[threading.Thread] = []
        self.manager: RecordingManager | None = None
        self.alert_state = alerts.AlertState(self.state_dir / "alerts.json")
        self.last_tick: dict = {}

    # -- start-up -------------------------------------------------------------------------

    def _build_uploader(self) -> Uploader:
        listen = self.config.listen
        key = self.credentials_dir / listen.tls_key_credential if self.credentials_dir else None
        if key is None or not key.is_file():
            raise StartRefused("the TLS key credential for storage uploads is not available")
        if not self.config.storage.node_id:
            raise StartRefused("storage.node_id is required: the storage certificate is checked against "
                               "urn:picket:node:storage:<node_id>")
        try:
            return HttpsUploader(self.config.storage.url, self.config.storage.node_id,
                                 certificate=listen.tls_certificate, key=key, ca=listen.client_ca)
        except (OSError, ValueError) as exc:
            raise StartRefused(f"cannot load the client certificate for storage ({type(exc).__name__})") from None

    def prepare(self) -> dict:
        config = self.config
        uploader = self.uploader or self._build_uploader()
        self.state_dir.mkdir(parents=True, exist_ok=True)
        cache_dir = config.cache.path or self.state_dir / "cache"
        if config_module.nested(config.spool.path, cache_dir):
            raise StartRefused("the spool and the cache directory must not contain one another: "
                               "the cache removes every file it does not know")
        spool = Spool(config.spool.path, config.spool.max_bytes, config.spool.max_age_seconds, self.clock)
        self.manager = RecordingManager(
            node_id=config.node_id, producer_id=config.instance_id,
            policies={camera.id: camera.recording for camera in config.cameras},
            cache_dir=cache_dir, spool=spool, uploader=uploader, cache_max_bytes=config.cache.max_bytes,
            cache_max_age_seconds=config.cache.max_age_seconds, headroom_seconds=config.cache.headroom_seconds,
            fallback_after_seconds=config.spool.fallback_after_seconds, clock=self.clock,
            **{f"outbox_{key}": value for key, value in config.raw.get("outbox", {}).items()})
        return {"spooled": len(spool.items()), "cameras": len(config.cameras)}

    def start_restreamer(self) -> None:
        if self.restreamer_binary is None or not self.config.cameras:
            return
        self.restreamer = Restreamer(binary=self.restreamer_binary, state_dir=self.state_dir,
                                     cameras=self.config.cameras, credentials_dir=self.credentials_dir,
                                     port=self.restream_port)
        self.restreamer.start()

    def _settings(self, camera: config_module.Camera) -> CaptureSettings:
        detection = self.config.raw.get("detection", {})
        width = detection.get("working_width", DEFAULT_WORKING_SIZE[0])
        height = detection.get("working_height", DEFAULT_WORKING_SIZE[1])
        fps = camera.raw.get("detection", {}).get("target_fps", 5.0)
        values = dict(width=width, height=height, fps=fps, segment_seconds=self.segment_seconds,
                      decode=self.decode_frames, hwaccel=self.hwaccel, device=self.device, ffmpeg=self.ffmpeg)
        values.update(self.capture_overrides)
        return CaptureSettings(**values)

    def start_captures(self) -> None:
        assert self.manager is not None, "prepare() first"
        for camera in self.config.cameras:
            source = self.source_for(camera) if self.source_for else restream_url(self.restream_port, camera)

            def hand_over(segment: SegmentFile) -> None:
                self.manager.ingest(segment.camera_id, segment.path, segment.closed_utc)
            capture = CameraCapture(camera.id, source, self._settings(camera), self.manager.segment_dir(camera.id),
                                    on_segment=hand_over)
            self.captures[camera.id] = capture
            capture.start()
        drain = threading.Thread(target=self._drain_loop, name="drain", daemon=True)
        self.threads.append(drain)
        drain.start()

    def _drain_loop(self) -> None:
        assert self.manager is not None
        while not self.stop.wait(DRAIN_SECONDS):
            try:
                self.manager.drain()
            except Exception as exc:  # a drain bug must show up as an alert, not vanish with the thread
                self.manager.stats.last_error = f"drain failed: {type(exc).__name__}"

    # -- maintenance ----------------------------------------------------------------------

    def conditions(self, now: datetime) -> list[alerts.Condition]:
        found = [alerts.Condition(key, message) for key, message in self.manager.conditions(now)]
        for camera_id, capture in self.captures.items():
            if capture.health()["state"] == "failed":
                found.append(alerts.Condition(f"capture-failed:{camera_id}",
                                              f"Capture for {camera_id} keeps failing; retrying slowly."))
        down = self.restreamer.down_since if self.restreamer else None
        if down is not None and now - down > timedelta(seconds=RESTREAMER_DOWN_LIMIT_S):
            found.append(alerts.Condition("restreamer-stopped", "The local restreamer has been down for several minutes."))
        return found

    def maintenance(self, now: datetime | None = None) -> dict:
        """One tick: decisions and bounds, alerts, status file. Safe to call from tests."""
        assert self.manager is not None, "prepare() first"
        now = now or self.clock()
        self.manager.tick(now)
        events = alerts.evaluate(self.alert_state, self.conditions(now), now)
        alerts.dispatch(events, self.channels, self.alert_state)
        self.alert_state.save()
        cameras = {}
        for camera in self.config.cameras:
            covered, gaps = self.manager.coverage(camera.id)
            capture = self.captures.get(camera.id)
            cameras[camera.id] = {"capture": capture.health() if capture else {"state": "stopped"},
                                  "local_footage_intervals": len(covered), "local_footage_gaps": len(gaps)}
        status = {
            "instance_id": self.config.instance_id,
            "node_id": self.config.node_id,
            "updated_utc": now.isoformat(),
            "started_utc": self.started_at.isoformat(),
            "cameras": cameras,
            "recording": self.manager.state(now),
            "detection": {"enabled": False, "state": "off"},
            "open_alerts": sorted(self.alert_state.data["open"]),
            "channels": self.alert_state.data["channels"],
            "restreamer": ({"enabled": True, **self.restreamer.state()} if self.restreamer else {"enabled": False}),
        }
        self._write_status(status)
        self.last_tick = status
        return status

    def _write_status(self, status: dict) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        target = self.state_dir / "status.json"
        temporary = target.with_suffix(".tmp")
        temporary.write_text(json.dumps(status, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, target)

    # -- running --------------------------------------------------------------------------

    def run(self, tick_seconds: float = TICK_SECONDS) -> int:
        report = self.prepare()
        print(f"ready: spooled={report['spooled']} cameras={report['cameras']}", flush=True)
        self.start_restreamer()
        self.start_captures()
        try:
            while not self.stop.wait(tick_seconds):
                self.maintenance()
        finally:
            self.shutdown()
        return 0

    def shutdown(self) -> None:
        self.stop.set()
        for capture in self.captures.values():
            capture.stop()          # closes the open segment and hands it to recording
        for thread in self.threads:
            thread.join(timeout=30)
        if self.restreamer is not None:
            self.restreamer.stop()  # after capture, so the last segments close against a live source
        if self.manager is not None:
            self.maintenance()


def ntfy_channel(config: config_module.Config, credentials_dir: Path | None) -> alerts.Channel | None:
    if not config.ntfy:
        return None
    token = None
    if credentials_dir is not None:
        candidate = credentials_dir / config.ntfy["token_credential"]
        token = candidate if candidate.is_file() else None
    return alerts.NtfyChannel(config.ntfy["server"], config.ntfy["topic"], token)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the Picket vision node.")
    parser.add_argument("--config", type=Path, default=Path("/etc/picket/vision.toml"))
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/picket/vision"))
    parser.add_argument("--credentials-dir", type=Path, default=None,
                        help="directory of credential files; defaults to $CREDENTIALS_DIRECTORY")
    parser.add_argument("--restream-port", type=int, default=None, help="overrides restreamer.port")
    parser.add_argument("--restreamer-binary", default="go2rtc", help="restreamer executable; 'none' runs without one")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--hwaccel", choices=("vaapi",), default=None,
                        help="decode on the GPU; needs --vaapi-device (unmeasured, off by default)")
    parser.add_argument("--vaapi-device", default=None, help="for example /dev/dri/renderD128")
    parser.add_argument("--segment-seconds", type=int, default=10)
    parser.add_argument("--desktop-alerts", action="store_true")
    parser.add_argument("--tick-seconds", type=float, default=TICK_SECONDS)
    args = parser.parse_args(argv)

    try:
        choose_preset(args.hwaccel, args.vaapi_device)
        if args.hwaccel and not args.vaapi_device:
            raise ValueError("--hwaccel needs --vaapi-device")
    except ValueError as exc:
        print(f"refusing to start: {exc}", file=sys.stderr)
        return 78
    try:
        loaded = config_module.load(args.config)
    except config_module.ConfigError as exc:
        print(f"configuration refused: {exc}", file=sys.stderr)
        return 78   # EX_CONFIG
    credentials = args.credentials_dir or (Path(os.environ["CREDENTIALS_DIRECTORY"])
                                            if os.environ.get("CREDENTIALS_DIRECTORY") else None)
    channels: list[alerts.Channel] = []
    if args.desktop_alerts:
        channels.append(alerts.DesktopChannel())
    ntfy = ntfy_channel(loaded, credentials)
    if ntfy:
        channels.append(ntfy)
    service = Service(loaded, args.state_dir, restream_port=args.restream_port, channels=channels,
                      restreamer_binary=None if args.restreamer_binary == "none" else args.restreamer_binary,
                      credentials_dir=credentials, ffmpeg=args.ffmpeg, hwaccel=args.hwaccel,
                      device=args.vaapi_device, segment_seconds=args.segment_seconds)

    def terminate(_signum, _frame) -> None:
        service.stop.set()

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    try:
        return service.run(args.tick_seconds)
    except StartRefused as exc:
        print(f"refusing to start: {exc}", file=sys.stderr)
        return 78


if __name__ == "__main__":
    sys.exit(main())
