"""The storage node service: one process that owns recording, retention and alerts.

Start-up order, each step refusing to continue on failure:

  1. the media root exists, carries this instance's marker and sits on the configured
     filesystem; the state directory's FORMAT is written on the first start and refused
     when it is newer than this release understands (formats.py)
  2. removals recorded before a crash are finished (tombstones)
  3. the root is reconciled and the index is rebuilt from the sidecars
  4. the restreamer starts (when a binary is set) and is supervised
  5. one recorder thread per camera starts; a camera that cannot connect backs off by
     itself and never stops the others
  6. a maintenance tick runs retention (continuous footage and clips), bounds the
     quarantine, evaluates alerts and writes a status file
  7. the HTTPS API starts when the certificate files exist (server.py); without them, or
     when it cannot bind, recording continues and the reason is printed. The emergency
     pages mount under /emergency on the same listener (emergency/mount.py); their PTZ
     targets come from an ONVIF probe that runs in the background.

The process runs with umask 027, so nothing it creates is readable by other users.

SIGTERM and SIGINT close the open segments, publish them and stop. The recorder reads
loopback streams only; the restreamer and the PTZ probe are the only readers of camera
credentials.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

from . import accounts as accounts_module, activity, camera_api, camera_check, alerts, capture as capture_module, live_relay, media_route, onvif, config as config_module, formats, ingest, node_routes, ptz_node as ptz_node_module, quarantined, retention, root as root_checks
from .emergency import EmergencyApp, PtzTarget, mount as emergency_mount
from .index import DEFAULT_SCRUB_RATE, Index
from .recorder import CameraRecorder
from .restreamer import CAMERA_RTSP_PORT, MAX_SOCKET_PATH_BYTES, Restreamer, camera_stream_path, live_stream_name, stream_name
from .server import ApiServer, Router
from .state import StateDb
from .timeutil import format_utc, parse_utc

TICK_SECONDS = 60.0
# While the API is down (its address not yet configured at boot, a port held by
# another process, missing TLS files), the service retries it at most once per tick.
UMASK = 0o027   # media, sidecars and state: owner and group read, nothing for others


def restream_url(port: int, camera: config_module.Camera) -> str:
    """Loopback restreamer address for a camera's configured profile."""
    return f"rtsp://127.0.0.1:{port}/{stream_name(camera)}"


@dataclass
class Service:
    config: config_module.Config
    state_dir: Path
    restream_port: int | None = None   # None: the configuration's restream.port
    restreamer_binary: str | None = None   # None: no restreamer is supervised (tests, direct sources)
    credentials_dir: Path | None = None
    ffmpeg: str = "ffmpeg"
    channels: list[alerts.Channel] = field(default_factory=list)
    uuid_of: Callable[[Path], str | None] = config_module.filesystem_uuid_of
    source_for: Callable[[config_module.Camera], str] | None = None
    segment_seconds: int | None = None
    quarantine_max_bytes: int | None = None   # None: the configuration, then the module default
    scrub_bytes_per_second: int = DEFAULT_SCRUB_RATE
    api_port: int | None = None   # None: listen.port; tests pass 0 for a free port
    config_path: Path | None = None   # set when the node may change its own cameras (ADR-0028)
    dropin_dir: Path | None = None    # None: <config_path>.d

    def __post_init__(self) -> None:
        self.stop = threading.Event()
        self.index: Index | None = None
        self.state: StateDb | None = None
        self.api: ApiServer | None = None
        self.api_retry_at = 0.0
        self.emergency: EmergencyApp | None = None
        self.ptz_node: ptz_node_module.PtzNode | None = None
        self.capture: capture_module.CaptureManager | None = None
        self.recorders: dict[str, CameraRecorder] = {}
        self.recorder_stops: dict[str, threading.Event] = {}
        self.recorder_threads: dict[str, threading.Thread] = {}
        self.node_context: node_routes.NodeContext | None = None
        self.cameras_lock = threading.Lock()   # one camera change at a time
        self.restreamer: Restreamer | None = None
        self.live_slots = threading.BoundedSemaphore(max(self.config.live_relays, 1))   # live_relay.py
        self.threads: list[threading.Thread] = []
        self.started_at = datetime.now(timezone.utc)
        if self.restream_port is None:
            self.restream_port = self.config.restream_port
        if self.quarantine_max_bytes is None:
            configured = self.config.quarantine_max_bytes
            self.quarantine_max_bytes = quarantined.DEFAULT_MAX_BYTES if configured is None else configured
        self.alert_state = alerts.AlertState(self.state_dir / "alerts.json")
        self.last_tick: dict = {}
        self.scrub_progress: dict = {}

    @property
    def root(self) -> Path:
        return self.config.media_root

    @property
    def managed_dir(self) -> Path:
        """Where the node writes its own camera drop-in (ADR-0028)."""
        return self.state_dir / "config.d"

    @property
    def managed_credentials_dir(self) -> Path:
        return self.state_dir / "credentials"

    @property
    def credential_dirs(self) -> list[Path]:
        """Credential lookup order: written through the API first, then systemd's."""
        return [self.managed_credentials_dir] + ([self.credentials_dir] if self.credentials_dir else [])

    @property
    def restreamer_api_socket(self) -> Path:
        """The restreamer's control API, on a Unix socket in a directory only this user enters."""
        return self.state_dir / "restreamer-api" / "api.sock"

    def _capture_source(self, camera_id: str) -> str | None:
        """The main restream of a configured camera while the restreamer runs; None otherwise."""
        if self.restreamer is None or self.restream_port is None:
            return None
        if not any(camera.id == camera_id for camera in self.config.cameras):
            return None
        return capture_module.main_stream_url(self.restream_port, camera_id)

    def camera_source(self, camera: config_module.Camera) -> str:
        return self.source_for(camera) if self.source_for else restream_url(self.restream_port, camera)

    def camera_check(self, camera: config_module.Camera) -> Callable[[], bool] | None:
        """Ask the camera itself before the restreamer opens its stream. None when this service
        runs no restreamer or the source is not the restreamer."""
        if self.restreamer is None or self.source_for is not None:
            return None
        host = camera.onvif.rsplit(":", 1)[0]
        return lambda: camera_check.answers(host, CAMERA_RTSP_PORT, camera_stream_path(camera))

    # -- start-up -------------------------------------------------------------------------

    def prepare(self) -> dict:
        """Steps 1 to 3. Raises on any mismatch; nothing has been written to the root yet
        other than what reconcile and tombstone replay are allowed to do."""
        config_module.check_filesystem(self.config, self.uuid_of)
        root_checks.verify(self.root, self.config.instance_id)
        formats.ensure_format(self.state_dir, self.config.instance_id)
        replayed = retention.replay_tombstones(self.root)
        self.index = Index(self.state_dir / "index.sqlite3")
        # Trust sidecar and size now; the digests are checked by scrub() once recording runs.
        profiles = {camera.id: camera.sidecar_profile for camera in self.config.cameras}
        count = self.index.rebuild(self.root, self.config.instance_id, deep=False,
                                   profile_of=lambda camera: profiles.get(camera, "secondary"))
        self.state = StateDb(self.state_dir / "state.sqlite3")
        self.state.reconcile(self.index.media_rows())
        self.index.observer = self.state.observe
        return {"tombstones_replayed": len(replayed), "indexed": count}

    def start_restreamer(self) -> None:
        """Start the supervised restreamer before any recorder reads from it."""
        if self.restreamer_binary is None or not self.config.cameras:
            return
        self.restreamer = Restreamer(
            binary=self.restreamer_binary, state_dir=self.state_dir, cameras=self.config.cameras,
            credentials_dir=self.credential_dirs, port=self.restream_port,
            api_socket=self.restreamer_api_socket)
        if self.restreamer.api_socket is None:
            # The restreamer drops a control socket whose path the kernel cannot address. Live
            # relay needs that socket, so say so here instead of failing later with live_disabled.
            print(f"restreamer control socket disabled: {self.restreamer_api_socket} is longer than "
                  f"{MAX_SOCKET_PATH_BYTES} bytes; live relay is off and a camera change restarts the "
                  "restreamer. Use a shorter state directory.", file=sys.stderr, flush=True)
        self.restreamer.start()

    def start_api(self) -> bool:
        """Start the HTTPS API if its files are usable. A missing certificate, key or CA, or an
        address that cannot be bound, never stops recording: the reason is printed and False
        returned."""
        assert self.index is not None and self.state is not None, "prepare() first"
        listen = self.config.raw["listen"]
        certificate, client_ca = Path(listen["tls_certificate"]), Path(listen["client_ca"])
        key = self.credentials_dir / listen["tls_key_credential"] if self.credentials_dir else None
        missing = [name for name, path in (("certificate", certificate), ("client CA", client_ca),
                                           ("TLS key credential", key)) if path is None or not path.is_file()]
        if missing:
            print(f"api disabled: missing {', '.join(missing)}", file=sys.stderr, flush=True)
            return False
        context = node_routes.NodeContext(config=self.config, index=self.index, state=self.state,
                                          root=self.root, service=self)
        router = Router()
        node_routes.register_node_routes(router)
        camera_api.register_camera_routes(router)
        live_relay.register_live_routes(router)
        ptz_node_module.register_ptz_routes(router)
        capture_module.register_capture_routes(router)
        ingest.register_ingest_routes(router)
        media_route.register_media_routes(router)
        activity.register_activity_routes(router)
        registrars = []
        app = self.build_emergency_app()
        if app is not None:
            registrars.append(emergency_mount.registrar(app))
        port = self.config.listen_port if self.api_port is None else self.api_port
        api = ApiServer(address=self.config.listen_address, port=port, certificate=certificate, key=key,
                        client_ca=client_ca, context=context, router=router, registrars=registrars)
        try:
            bound = api.start()
        except (OSError, ValueError) as exc:   # ssl.SSLError is an OSError
            print(f"api disabled: {type(exc).__name__}", file=sys.stderr, flush=True)
            if app is not None:
                app.close()
            return False
        self.api = api
        self.node_context = context
        self.emergency = app
        node = ptz_node_module.PtzNode(self, app.accounts.record if app is not None else None)
        node.app = app
        self.ptz_node = node
        node.start()   # probes the cameras off the start-up path
        self.capture = capture_module.CaptureManager(
            root=self.root, state_path=self.state_dir / "capture" / "sessions.json",
            instance_id=self.config.instance_id, node_id="storage-node",
            source_for=self._capture_source, on_publish=self.index.add_sidecar, ffmpeg=self.ffmpeg)
        print(f"api listening on {self.config.listen_address}:{bound}", flush=True)
        return True

    def retry_api_if_due(self, now: float, interval: float) -> bool:
        """Start the API again when it is down and the retry time has come. Recording never
        waits for it. Returns True when the API started on this call."""
        if self.api is not None or now < self.api_retry_at:
            return False
        self.api_retry_at = now + interval
        return self.start_api()

    def build_emergency_app(self) -> EmergencyApp | None:
        """The break-glass pages (emergency/), served under /emergency on the node listener.
        The accounts database lives in the state directory. When it cannot be opened the
        pages stay off and the node API still starts; the reason is printed."""
        assert self.index is not None, "prepare() first"
        try:
            accounts = accounts_module.AccountStore(self.state_dir / accounts_module.ACCOUNTS_FILE)
        except (accounts_module.AccountError, OSError) as exc:
            print(f"emergency pages disabled: {type(exc).__name__}", file=sys.stderr, flush=True)
            return None
        origin = self.config.listen_public_origin
        return EmergencyApp(accounts, self.index, self.root, {c.id: c.name for c in self.config.cameras},
                            allowed_origins=[origin] if origin else ())

    def start_recorders(self) -> None:
        assert self.index is not None, "prepare() first"
        for camera in self.config.cameras:
            self.start_recorder(camera)

    def start_recorder(self, camera: config_module.Camera) -> None:
        """One recorder thread for one camera, with its own stop flag, so a camera change
        restarts only that camera (ADR-0028)."""
        assert self.index is not None, "prepare() first"
        seconds = self.segment_seconds or self.config.segment_seconds
        # A sub-profile recording takes its sound from the restreamer's joined stream (sub picture,
        # main sound as AAC); a main-profile recording already has sound in its own source.
        joined = (None if camera.is_main or self.source_for
                  else f"rtsp://127.0.0.1:{self.restream_port}/{live_stream_name(camera, 'sd')}")
        recorder = CameraRecorder(
            root=self.root, camera_id=camera.id, source_url=self.camera_source(camera),
            instance_id=self.config.instance_id, node_id="storage-node", segment_seconds=seconds,
            ffmpeg=self.ffmpeg, profile=camera.sidecar_profile, on_publish=self.index.add_sidecar,
            joined_source_url=joined, camera_answers=self.camera_check(camera))
        stop = threading.Event()
        if self.stop.is_set():
            stop.set()
        self.recorders[camera.id] = recorder
        self.recorder_stops[camera.id] = stop
        thread = threading.Thread(target=self._record, args=(recorder, stop), name=f"record-{camera.id}",
                                  daemon=True)
        self.recorder_threads[camera.id] = thread
        self.threads.append(thread)
        thread.start()

    def stop_recorder(self, camera_id: str, timeout: float = 60.0) -> bool:
        """Stop one recorder. Its open segment is closed and published first (run() does
        that when its stop flag is set). Returns whether a recorder was running."""
        stop = self.recorder_stops.pop(camera_id, None)
        thread = self.recorder_threads.pop(camera_id, None)
        self.recorders.pop(camera_id, None)
        if stop is None:
            return False
        stop.set()
        if thread is not None:
            thread.join(timeout=timeout)
            if thread in self.threads and not thread.is_alive():
                self.threads.remove(thread)
        return True

    def apply_cameras(self, new: config_module.Config, *, credentials_changed: frozenset[str] = frozenset(),
                      start: bool = True) -> dict:
        """Switch to a configuration that differs only in its cameras.

        Only cameras whose stream inputs changed (address, profile, paths, credential name or
        credential content) restart their recorder; a name-only change restarts nothing. When
        the stream set changed, the restreamer adds, replaces or removes those streams through
        its control API, or restarts when it has none (ADR-0029). Published media is never
        touched; the change applies to new segments."""
        old = {camera.id: camera for camera in self.config.cameras}
        fresh = {camera.id: camera for camera in new.cameras}

        def stream_key(camera: config_module.Camera) -> tuple:
            return (camera.onvif, camera.profile, camera.credential, camera.main_path, camera.sub_path,
                    camera.ptz_profile)

        restart = sorted(cid for cid in fresh if cid in old and (stream_key(fresh[cid]) != stream_key(old[cid])
                                                                 or cid in credentials_changed))
        added = sorted(cid for cid in fresh if cid not in old)
        removed = sorted(cid for cid in old if cid not in fresh)
        streams_changed = bool(restart or added or removed)
        recording = start and not self.stop.is_set() and self.index is not None
        for cid in restart + removed:
            if recording or cid in self.recorder_stops:
                self.stop_recorder(cid)
        self.config = new
        if self.node_context is not None:
            self.node_context.config = new
        if self.emergency is not None:
            self.emergency.cameras = {c.id: c.name for c in new.cameras}
            ptz = getattr(self.emergency, "ptz", None)
            for cid in removed:   # a removed camera takes its stored PTZ login with it
                if ptz is not None:
                    ptz.targets.pop(cid, None)
        if self.ptz_node is not None:   # a changed or removed camera is probed again; an added one is new
            self.ptz_node.forget(restart + removed)
        restreamer_restarted = False
        if streams_changed and self.restreamer_binary is not None and recording:
            if self.restreamer is None:
                self.start_restreamer()
                restreamer_restarted = self.restreamer is not None
            else:
                restreamer_restarted = self.restreamer.reconfigure(new.cameras)
        if recording:
            for cid in restart + added:
                self.start_recorder(fresh[cid])
        return {"recorder_restarted": restart + added, "removed": removed,
                "restreamer_restarted": restreamer_restarted}

    def start_scrub(self) -> None:
        """Verify stored files against their digests in the background, after recording began."""
        assert self.index is not None, "prepare() first"
        thread = threading.Thread(target=self.index.scrub, args=(self.root, self.stop, self.scrub_bytes_per_second,
                                                                  self.scrub_progress), name="scrub", daemon=True)
        self.threads.append(thread)
        thread.start()

    def _record(self, recorder: CameraRecorder, stop: threading.Event | None = None) -> None:
        recorder.run_supervised(stop if stop is not None else self.stop)

    # -- maintenance ----------------------------------------------------------------------

    def maintenance(self, now: datetime | None = None) -> dict:
        """One tick: retention, quarantine bound, alerts, status file. Safe to call from tests."""
        assert self.index is not None, "prepare() first"
        now = now or datetime.now(timezone.utc)
        try:
            root_checks.verify(self.root, self.config.instance_id)
        except Exception as exc:  # the media root no longer matches its marker; touch nothing
            return {"media_root": "refused", "reason": str(exc)}
        policy = retention.Policy(self.config.max_age_days, self.config.max_bytes_per_camera,
                                  self.config.reserve_bytes, clips_max_age_days=self.config.clips_max_age_days,
                                  clips_max_bytes=self.config.clips_max_bytes)
        with self.index.lock:
            outcome = retention.apply(self.root, self.index, policy, now)
        bounded = quarantined.enforce_bound(self.root, self.quarantine_max_bytes)
        if self.state is not None:
            self.state.prune_receipts()
            keep = max(self.config.max_age_days, self.config.clips_max_age_days) + 1
            self.state.prune_activity(format_utc(now - timedelta(days=keep)))

        newest: dict[str, datetime] = {}
        with self.index.lock:
            rows = self.index.db.execute(
                "SELECT camera_id, MAX(end_utc) FROM segments WHERE kind='continuous' GROUP BY camera_id").fetchall()
        for camera, end in rows:
            if end:
                newest[camera] = parse_utc(end)
        # A camera that has not published yet is judged from when the service started, so a
        # fresh start does not alert before one segment length has passed.
        for camera in self.config.cameras:
            newest.setdefault(camera.id, self.started_at)
        seconds = self.segment_seconds or self.config.segment_seconds
        conditions = alerts.storage_conditions(
            self.root, self.config.reserve_bytes, seconds, [c.id for c in self.config.cameras], now, newest,
            restreamer_down_since=self.restreamer.down_since if self.restreamer else None)
        events = alerts.evaluate(self.alert_state, conditions, now)
        alerts.dispatch(events, self.channels, self.alert_state)
        self.alert_state.save()

        cameras = {}
        for camera in self.config.cameras:
            recorder = self.recorders.get(camera.id)
            covered, gaps = self.index.coverage(camera.id)
            cameras[camera.id] = {
                "published": recorder.stats.published if recorder else 0,
                "quarantined": recorder.stats.quarantined if recorder else 0,
                "restarts": recorder.stats.restarts if recorder else 0,
                "last_error": recorder.stats.last_error if recorder else "",
                "last_published_utc": recorder.stats.last_published_utc if recorder else "",
                "gaps": len(gaps),
            }
        status = {
            "instance_id": self.config.instance_id,
            "updated_utc": now.isoformat(),
            "started_utc": self.started_at.isoformat(),
            "cameras": cameras,
            "open_alerts": sorted(self.alert_state.data["open"]),
            "free_bytes": outcome.free_bytes_after,
            "reserve_pressure": outcome.pressure,
            "scrub": dict(self.scrub_progress),
            "removed_this_tick": len(outcome.removed),
            "quarantine_bytes": quarantined.total_bytes(self.root),
            "quarantine_pruned": len(bounded),
            "channels": self.alert_state.data["channels"],
            "restreamer": ({"enabled": True, **self.restreamer.state()} if self.restreamer
                           else {"enabled": False}),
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
        print(f"ready: indexed={report['indexed']} tombstones_replayed={report['tombstones_replayed']} "
              f"cameras={len(self.config.cameras)}", flush=True)
        self.start_restreamer()
        self.start_recorders()
        self.start_scrub()
        self.start_api()
        self.api_retry_at = time.monotonic() + tick_seconds
        try:
            while not self.stop.wait(tick_seconds):
                self.maintenance()
                self.retry_api_if_due(time.monotonic(), tick_seconds)
        finally:
            self.shutdown()
        return 0

    def shutdown(self) -> None:
        self.stop.set()
        for stop in list(self.recorder_stops.values()):
            stop.set()
        if self.api is not None:
            self.api.stop()   # first: no upload may publish while the recorders and index close
            self.api = None
        if self.emergency is not None:
            self.emergency.close()   # ends any camera move that is still running
            self.emergency = None
        if self.ptz_node is not None:
            self.ptz_node.close()    # the hub's moves too, when the emergency pages are off
            self.ptz_node = None
        if self.capture is not None:
            self.capture.close()     # stops manual sessions; their parts are published up to the stop
            self.capture = None
        for thread in self.threads:
            thread.join(timeout=60)
        if self.restreamer is not None:
            # After the recorders, so their last segments close against a live source.
            self.restreamer.stop()
        if self.index is not None:
            try:
                self.maintenance()
            finally:
                self.index.close()
                self.index = None
                if self.state is not None:
                    self.state.close()
                    self.state = None


def ptz_targets(cameras, credentials_dir, stop: threading.Event | None = None,
                client_class=onvif.OnvifClient) -> dict[str, PtzTarget]:
    """One PTZ target per camera whose ONVIF probe reports PTZ. A camera that is unreachable,
    refuses the credential or has no PTZ is left out; nothing here raises or logs a secret."""
    targets: dict[str, PtzTarget] = {}
    for camera in cameras:
        if stop is not None and stop.is_set():
            break
        outcome, target = ptz_node_module.probe_camera(camera, credentials_dir, client_class)
        if target is not None:
            targets[camera.id] = target
    return targets


def ntfy_channel(config: config_module.Config, credentials_dir: Path | None) -> alerts.Channel | None:
    if not config.ntfy:
        return None
    token = None
    if credentials_dir is not None:
        candidate = credentials_dir / config.ntfy["token_credential"]
        token = candidate if candidate.is_file() else None
    return alerts.NtfyChannel(config.ntfy["server"], config.ntfy["topic"], token)


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    parser = argparse.ArgumentParser(description="Run the Picket storage node.")
    parser.add_argument("--config", type=Path, default=Path("/etc/picket/storage.toml"))
    parser.add_argument("--state-dir", type=Path, default=Path("/var/lib/picket/storage"))
    parser.add_argument("--credentials-dir", type=Path, default=None,
                        help="directory of credential files; defaults to $CREDENTIALS_DIRECTORY")
    parser.add_argument("--restream-port", type=int, default=None,
                        help="overrides restream.port from the configuration")
    parser.add_argument("--restreamer-binary", default="go2rtc",
                        help="restreamer executable; 'none' runs without one")
    parser.add_argument("--desktop-alerts", action="store_true")
    parser.add_argument("--tick-seconds", type=float, default=TICK_SECONDS)
    args = parser.parse_args(argv)

    # Before anything is created: segments, sidecars, databases, the status file and the
    # directories made on the way. The group (picket-read) keeps read access.
    os.umask(UMASK)
    try:
        loaded = config_module.load(args.config, managed_dir=args.state_dir / "config.d")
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
                      credentials_dir=credentials, config_path=args.config)

    def terminate(_signum, _frame) -> None:
        service.stop.set()

    signal.signal(signal.SIGTERM, terminate)
    signal.signal(signal.SIGINT, terminate)
    try:
        return service.run(args.tick_seconds)
    except (root_checks.RootRefused, formats.FormatRefused, config_module.ConfigError) as exc:
        print(f"refusing to start: {exc}", file=sys.stderr)
        return 78


if __name__ == "__main__":
    sys.exit(main())
