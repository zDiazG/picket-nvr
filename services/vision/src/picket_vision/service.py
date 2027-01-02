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

Motion detection reads the closed segments of the cameras that enable it (motion.py) and reports
activity windows. SIGTERM and SIGINT close the open segments, hand them to recording and stop.
Object detection is not built: frames are decoded only when ``decode_frames`` is set, which nothing consumes yet.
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
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import IO, Callable

from . import alerts, camera_check, config as config_module, motion as motion_module
from .capture import CameraCapture, CaptureSettings, SegmentFile, choose_preset
from .health_server import HealthServer
from .recording import RecordingManager, Spool
from .restreamer import CAMERA_RTSP_PORT, Restreamer, camera_stream_path, raw_stream_name, stream_name
from .uploader import HttpsUploader, Uploader

TICK_SECONDS = 5.0
DRAIN_SECONDS = 2.0
RESTREAMER_DOWN_LIMIT_S = 120.0
DEFAULT_WORKING_SIZE = (1280, 720)
# Each retry reopens the capture, which costs a few seconds of picture, so a camera without sound is
# asked less and less often.
FALLBACK_AUDIO_RETRY_SECONDS = 300
FALLBACK_AUDIO_RETRY_MAX_SECONDS = 3600


def restream_url(port: int, camera: config_module.Camera) -> str:
    """Loopback restreamer address for a camera's configured profile."""
    return f"rtsp://127.0.0.1:{port}/{stream_name(camera)}"


def raw_profile_url(port: int, camera: config_module.Camera, profile: str) -> str:
    """Loopback address for an unmodified profile built by the Vision restreamer."""
    return f"rtsp://127.0.0.1:{port}/{raw_stream_name(camera, profile)}"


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
    fallback_picture_source_for: Callable[[config_module.Camera], str] | None = None
    capture_overrides: dict = field(default_factory=dict)
    clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)

    def __post_init__(self) -> None:
        self.stop = threading.Event()
        self.started_at = self.clock()
        self.restream_port = self.restream_port or self.config.restream_port
        self.restreamer: Restreamer | None = None
        self.health_server: HealthServer | None = None
        self.captures: dict[str, CameraCapture] = {}
        self.fallback_recovered_at: dict[str, datetime] = {}
        self.fallback_audio_state: dict[str, str] = {}
        self.fallback_audio_mode: dict[str, str] = {}
        self.fallback_audio_retry_at: dict[str, datetime | None] = {}
        self.fallback_audio_misses: dict[str, int] = {}
        self._fallback_audio_lock = threading.Lock()
        self.threads: list[threading.Thread] = []
        self.manager: RecordingManager | None = None
        self.motion: motion_module.MotionWorker | None = None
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
            profiles={camera.id: camera.profile for camera in config.cameras},
            cache_dir=cache_dir, spool=spool, uploader=uploader, cache_max_bytes=config.cache.max_bytes,
            cache_max_age_seconds=config.cache.max_age_seconds, headroom_seconds=config.cache.headroom_seconds,
            fallback_after_seconds=config.spool.fallback_after_seconds, clock=self.clock,
            **{f"outbox_{key}": value for key, value in config.raw.get("outbox", {}).items()})
        watched = {camera.id: settings for camera in config.cameras
                   if (settings := motion_module.settings_of(camera.raw.get("motion", {}))) is not None}
        if watched:
            self.motion = motion_module.MotionWorker(watched, self._note_motion, self.ffmpeg)
            self.motion.start()
        return {"spooled": len(spool.items()), "cameras": len(config.cameras)}

    def _note_motion(self, camera_id: str, start: datetime, end: datetime, score: float) -> None:
        assert self.manager is not None
        self.manager.mark_active(camera_id, start, end, "motion", {"motion_score": score})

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
            if camera.fallback_only:
                continue
            self._start_capture(camera)
        drain = threading.Thread(target=self._drain_loop, name="drain", daemon=True)
        self.threads.append(drain)
        drain.start()

    def _camera_check(self, camera: config_module.Camera) -> Callable[[], bool] | None:
        """Ask the camera itself before the restreamer opens its stream. None when the source is not the restreamer."""
        if self.restreamer is None or self.source_for is not None:
            return None
        host = camera.onvif.rsplit(":", 1)[0]
        return lambda: camera_check.answers(host, CAMERA_RTSP_PORT, camera_stream_path(camera))

    def _start_capture(self, camera: config_module.Camera, audio_mode: str = "configured") -> None:
        if camera.id in self.captures:
            return
        source = self.source_for(camera) if self.source_for else restream_url(self.restream_port, camera)
        if camera.fallback_only and camera.profile == "sub" and audio_mode == "picture_only":
            source = (self.fallback_picture_source_for(camera) if self.fallback_picture_source_for
                      else raw_profile_url(self.restream_port, camera, "sub"))

        def hand_over(segment: SegmentFile) -> None:
            assert self.manager is not None
            # Opened before the hand-over: the upload may remove the file before motion reads it.
            media = self._open_for_motion(segment)
            accepted = self.manager.ingest(segment.camera_id, segment.path, segment.closed_utc)
            if media is not None and accepted is not None:
                self.motion.submit(camera.id, media, accepted.start, accepted.end)
            elif media is not None:
                media.close()
            if accepted is not None and camera.fallback_only:
                self._note_fallback_audio(camera, segment.has_sound)

        settings = self._settings(camera)
        if camera.fallback_only:
            settings = replace(settings, require_audio=False, backoff_start=1.0, backoff_max=30.0,
                               failed_retry=300.0)
        capture = CameraCapture(camera.id, source, settings, self.manager.segment_dir(camera.id),
                                on_segment=hand_over, camera_answers=self._camera_check(camera))
        self.captures[camera.id] = capture
        if camera.fallback_only:
            with self._fallback_audio_lock:
                self.fallback_audio_mode[camera.id] = audio_mode
                self.fallback_audio_state[camera.id] = "video_only" if audio_mode == "picture_only" else "waiting"
                self.fallback_audio_retry_at[camera.id] = None
        capture.start()

    def _open_for_motion(self, segment: SegmentFile) -> IO[bytes] | None:
        if self.motion is None or segment.camera_id not in self.motion.cameras:
            return None
        try:
            return segment.path.open("rb")
        except OSError:
            return None        # ingest reports a file it cannot read

    def _note_fallback_audio(self, camera: config_module.Camera, complete: bool | None) -> None:
        if complete is None:
            return
        now = self.clock()
        with self._fallback_audio_lock:
            self.fallback_audio_state[camera.id] = "with_audio" if complete else "video_only"
            if complete:
                self.fallback_audio_misses.pop(camera.id, None)
                self.fallback_audio_retry_at[camera.id] = None
            elif camera.profile == "main" and self.fallback_audio_retry_at.get(camera.id) is None:
                self.fallback_audio_retry_at[camera.id] = now + self._next_audio_retry(camera.id)

    def _next_audio_retry(self, camera_id: str) -> timedelta:
        """Wait before the next attempt at sound: doubles while attempts fail. Call with the lock held."""
        misses = self.fallback_audio_misses.get(camera_id, 0)
        self.fallback_audio_misses[camera_id] = misses + 1
        return timedelta(seconds=min(FALLBACK_AUDIO_RETRY_MAX_SECONDS, FALLBACK_AUDIO_RETRY_SECONDS * 2 ** min(misses, 10)))

    def _switch_fallback_audio(self, camera: config_module.Camera, mode: str, now: datetime) -> None:
        active = self.captures.get(camera.id)
        if active is not None:
            active.stop()
            self.captures.pop(camera.id, None)
        self._start_capture(camera, mode)
        if mode == "picture_only":
            with self._fallback_audio_lock:
                self.fallback_audio_retry_at[camera.id] = now + self._next_audio_retry(camera.id)
        else:
            with self._fallback_audio_lock:
                self.fallback_audio_state[camera.id] = "retrying"

    def _sync_fallback_captures(self, now: datetime) -> None:
        assert self.manager is not None, "prepare() first"
        for camera in self.config.cameras:
            if not camera.fallback_only or camera.fallback_sessions == 0:
                continue
            active = self.captures.get(camera.id)
            outage_elapsed = (self.manager.down_since is not None
                              and now - self.manager.down_since >= self.manager.fallback_after)
            if outage_elapsed:
                self.fallback_recovered_at.pop(camera.id, None)
                if active is None:
                    self._start_capture(camera)
                    continue
                with self._fallback_audio_lock:
                    mode = self.fallback_audio_mode.get(camera.id, "configured")
                    audio_state = self.fallback_audio_state.get(camera.id, "waiting")
                    retry_at = self.fallback_audio_retry_at.get(camera.id)
                failed = active.health()["state"] in ("backoff", "stalled", "failed")
                if active.health()["state"] == "silent":
                    continue    # the camera answers nothing: another source would not help
                if camera.profile == "sub" and mode == "configured" and (failed or audio_state == "video_only"):
                    self._switch_fallback_audio(camera, "picture_only", now)
                elif mode == "picture_only" and retry_at is not None and now >= retry_at:
                    self._switch_fallback_audio(camera, "configured", now)
                elif camera.profile == "main" and retry_at is not None and now >= retry_at:
                    self._switch_fallback_audio(camera, "configured", now)
                continue
            if active is None:
                self.fallback_recovered_at.pop(camera.id, None)
                continue
            if self.manager.down_since is not None:
                self.fallback_recovered_at.pop(camera.id, None)
                continue
            recovered_at = self.fallback_recovered_at.setdefault(camera.id, now)
            if now - recovered_at >= timedelta(seconds=self.segment_seconds):
                active.stop()
                del self.captures[camera.id]
                self.fallback_recovered_at.pop(camera.id, None)

    def _fallback_status(self, camera: config_module.Camera, now: datetime) -> dict:
        enabled = camera.fallback_only and camera.fallback_sessions > 0
        result = {"enabled": enabled, "sessions": camera.fallback_sessions, "profile": camera.profile}
        if not enabled:
            result["state"] = "disabled"
            return result
        with self._fallback_audio_lock:
            result["audio_state"] = self.fallback_audio_state.get(camera.id, "waiting")
        capture = self.captures.get(camera.id)
        if capture is None:
            pending = self.manager.spool.items() if self.manager else []
            result["state"] = ("draining" if any(item.camera_id == camera.id for item in pending)
                               and self.manager is not None and self.manager.down_since is None else "waiting")
            return result
        health = capture.health()
        if self.manager and self.manager.down_since is None and camera.id in self.fallback_recovered_at:
            result["state"] = "draining"
        elif health["state"] == "silent":
            result["state"] = "refused"
            result["retry_after_seconds"] = 60
        elif health["state"] in ("backoff", "stalled", "failed"):
            result["state"] = "refused"
            result["retry_after_seconds"] = min(300, max(30, 30 * 2 ** max(0, health["consecutive_failures"] - 1)))
        else:
            result["state"] = "recording"
        return result

    def health_snapshot(self) -> dict:
        try:
            status = json.loads((self.state_dir / "status.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            status = {}
        if not isinstance(status, dict):
            status = {}
        recording = status.get("recording", {})
        if not isinstance(recording, dict):
            recording = {}
        camera_statuses = status.get("cameras", {})
        if not isinstance(camera_statuses, dict):
            camera_statuses = {}
        manager_down = bool(recording.get("storage_down_since_utc"))
        cameras = []
        for camera in self.config.cameras:
            camera_status = camera_statuses.get(camera.id, {})
            if not isinstance(camera_status, dict):
                camera_status = {}
            capture = camera_status.get("capture", {})
            if not isinstance(capture, dict):
                capture = {}
            capture_state = capture.get("state", "stopped")
            fallback = camera_status.get("fallback")
            if not isinstance(fallback, dict):
                enabled = camera.fallback_only and camera.fallback_sessions > 0
                fallback = {"enabled": enabled, "sessions": camera.fallback_sessions, "profile": camera.profile,
                            "state": "waiting" if enabled else "disabled"}
            if capture_state == "running":
                capture_public = "capturing"
            elif capture_state in ("backoff", "stalled"):
                capture_public = "stalled"
            elif capture_state in ("failed", "silent"):
                capture_public = "unreachable"
            else:
                capture_public = "stopped"
            if fallback["state"] in ("recording", "draining"):
                recording_public = "spooling"
            elif capture_state == "running":
                recording_public = "recording"
            else:
                recording_public = "stopped"
            entry = {"camera_id": camera.id, "capture": capture_public, "recording": recording_public,
                     "detection": "off", "last_frame_utc": capture.get("last_frame_utc") or None,
                     "fallback": fallback}
            cameras.append(entry)
        return {"role": "vision", "instance_id": self.config.instance_id, "version": "unreleased",
                "ready": bool(status), "cameras": cameras,
                "spool": {"used_bytes": recording.get("spool", {}).get("bytes", 0),
                          "max_bytes": self.config.spool.max_bytes, "storage_reachable": not manager_down,
                          "fallback_active": bool(recording.get("fallback_active", False))},
                "open_alerts": len(status.get("open_alerts", [])) if isinstance(status.get("open_alerts", []), list) else 0}

    def start_health_server(self) -> None:
        if self.credentials_dir is None:
            return
        key = self.credentials_dir / self.config.listen.tls_key_credential
        if not self.config.listen.tls_certificate.is_file() or not key.is_file():
            return
        self.health_server = HealthServer(self.config, key, self.health_snapshot)
        self.health_server.start()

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
            if capture.health()["state"] == "silent":
                found.append(alerts.Condition(f"camera-silent:{camera_id}",
                                              f"Camera {camera_id} gives no answer; nothing is recorded from it."))
            if capture.health()["state"] == "failed":
                found.append(alerts.Condition(f"capture-failed:{camera_id}",
                                              f"Capture for {camera_id} keeps failing; retrying slowly."))
            camera = next((item for item in self.config.cameras if item.id == camera_id), None)
            if camera and camera.fallback_only and capture.health()["state"] in ("backoff", "stalled", "failed"):
                found.append(alerts.Condition(f"fallback-camera-refused:{camera_id}",
                                              f"Fallback capture for {camera_id} cannot open its camera stream; retrying with backoff."))
        down = self.restreamer.down_since if self.restreamer else None
        if down is not None and now - down > timedelta(seconds=RESTREAMER_DOWN_LIMIT_S):
            found.append(alerts.Condition("restreamer-stopped", "The local restreamer has been down for several minutes."))
        return found

    def maintenance(self, now: datetime | None = None) -> dict:
        """One tick: decisions and bounds, alerts, status file. Safe to call from tests."""
        assert self.manager is not None, "prepare() first"
        now = now or self.clock()
        self.manager.tick(now)
        self._sync_fallback_captures(now)
        events = alerts.evaluate(self.alert_state, self.conditions(now), now)
        alerts.dispatch(events, self.channels, self.alert_state)
        self.alert_state.save()
        cameras = {}
        for camera in self.config.cameras:
            covered, gaps = self.manager.coverage(camera.id)
            capture = self.captures.get(camera.id)
            cameras[camera.id] = {"capture": capture.health() if capture else {"state": "stopped"},
                                  "fallback": self._fallback_status(camera, now),
                                  "motion": self.motion.state(camera.id) if self.motion else {"enabled": False},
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
        try:
            self.start_restreamer()
            self.start_captures()
            self.start_health_server()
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
        if self.motion is not None:
            self.motion.stop()      # before the last tick, so its windows are in the outbox
        if self.restreamer is not None:
            self.restreamer.stop()  # after capture, so the last segments close against a live source
        if self.manager is not None:
            self.maintenance()
        if self.health_server is not None:
            self.health_server.stop()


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
