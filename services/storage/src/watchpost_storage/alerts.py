"""Node alerts that work with no hub present.

Conditions the storage node owns:

  recorder-stopped:<camera>   no segment published for longer than 3 segment lengths
  reserve-exhausted           free space is under the reserve

Each condition alerts once when it opens, repeats no more often than the repeat
interval while it holds, and sends one recovery notice when it clears. Open
conditions live in a state file, so a restart does not resend an alert that is
already open. A failing channel is recorded in the state and does not stop the
other channels.

Channels: the desktop (notify-send) and ntfy (an HTTPS POST to a configured
server and topic). Secrets for ntfy come from a file named by the configuration,
never from an argument.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Protocol

from . import retention

REPEAT_SECONDS = 6 * 3600
STOPPED_FACTOR = 3


@dataclass(frozen=True)
class Condition:
    key: str
    message: str


@dataclass(frozen=True)
class Event:
    kind: str   # "open", "repeat", "recovered"
    key: str
    message: str


class Channel(Protocol):
    name: str

    def send(self, title: str, message: str) -> None: ...


class DesktopChannel:
    name = "desktop"

    def __init__(self, executable: str | None = None) -> None:
        # None means "look on PATH"; an empty string means "no desktop service".
        self.executable = executable if executable is not None else (shutil.which("notify-send") or "")

    def send(self, title: str, message: str) -> None:
        if not self.executable:
            raise RuntimeError("notify-send is not installed")
        result = subprocess.run([self.executable, "-u", "critical", title, message],
                                capture_output=True, text=True, timeout=15)
        if result.returncode != 0:
            raise RuntimeError(f"notify-send exited with {result.returncode}")


class NtfyChannel:
    name = "ntfy"

    def __init__(self, server: str, topic: str, token_file: Path | None = None, timeout: float = 15.0) -> None:
        if not server.startswith("https://") and not server.startswith("http://127.0.0.1"):
            raise ValueError("ntfy server must be HTTPS (plain HTTP is allowed only for loopback tests)")
        self.url = f"{server.rstrip('/')}/{topic}"
        self.token_file = token_file
        self.timeout = timeout

    def send(self, title: str, message: str) -> None:
        headers = {"Title": title, "Priority": "urgent", "Content-Type": "text/plain; charset=utf-8"}
        if self.token_file is not None:
            headers["Authorization"] = "Bearer " + self.token_file.read_text(encoding="utf-8").strip()
        request = urllib.request.Request(self.url, data=message.encode("utf-8"), method="POST", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                if response.status >= 300:
                    raise RuntimeError(f"ntfy answered {response.status}")
        except urllib.error.URLError as exc:
            raise RuntimeError(f"ntfy unreachable: {type(exc.reason).__name__}") from exc


class AlertState:
    """Open conditions, the last time each was sent, and each channel's last error."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict = {"open": {}, "channels": {}}
        if path.exists():
            self.data = json.loads(path.read_text(encoding="utf-8"))
            self.data.setdefault("open", {})
            self.data.setdefault("channels", {})

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self.data, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        fd = os.open(temporary, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        os.replace(temporary, self.path)


def evaluate(state: AlertState, conditions: list[Condition], now: datetime,
             repeat_seconds: int = REPEAT_SECONDS) -> list[Event]:
    events: list[Event] = []
    present = {c.key: c for c in conditions}
    stamp = now.isoformat()
    for key, condition in present.items():
        record = state.data["open"].get(key)
        if record is None:
            state.data["open"][key] = {"since": stamp, "last_sent": stamp, "message": condition.message}
            events.append(Event("open", key, condition.message))
            continue
        last = datetime.fromisoformat(record["last_sent"])
        if now - last >= timedelta(seconds=repeat_seconds):
            record["last_sent"] = stamp
            events.append(Event("repeat", key, condition.message))
    for key in list(state.data["open"]):
        if key not in present:
            record = state.data["open"].pop(key)
            events.append(Event("recovered", key, f"Recovered: {record['message']}"))
    return events


def dispatch(events: list[Event], channels: list[Channel], state: AlertState) -> None:
    """Send each event on every channel. A failing channel is recorded and the rest still send."""
    titles = {"open": "Watchpost alert", "repeat": "Watchpost alert (still open)", "recovered": "Watchpost recovered"}
    for event in events:
        for channel in channels:
            try:
                channel.send(titles[event.kind], event.message)
                state.data["channels"][channel.name] = {"ok": True, "last_error": "", "at": datetime.now(timezone.utc).isoformat()}
            except Exception as exc:  # any channel failure is reported in health, never raised past here
                state.data["channels"][channel.name] = {
                    "ok": False, "last_error": f"{type(exc).__name__}: {str(exc)[:160]}",
                    "at": datetime.now(timezone.utc).isoformat()}
    state.save()


def storage_conditions(root: Path, reserve_bytes: int, segment_seconds: int, cameras: list[str],
                       now: datetime, newest_end: dict[str, datetime],
                       restreamer_down_since: datetime | None = None) -> list[Condition]:
    """The conditions this node owns, from the root and the newest published end per camera.

    `restreamer_down_since` is when the local restreamer stopped being healthy, or None when
    it is up or not in use; it raises `restreamer-stopped` after the same limit."""
    conditions: list[Condition] = []
    limit = timedelta(seconds=STOPPED_FACTOR * segment_seconds)
    for camera in cameras:
        last = newest_end.get(camera)
        if last is None or now - last > limit:
            conditions.append(Condition(f"recorder-stopped:{camera}", f"Recorder for {camera} has published nothing recently."))
    if restreamer_down_since is not None and now - restreamer_down_since > limit:
        conditions.append(Condition("restreamer-stopped", "The local restreamer has been down for several segment lengths."))
    if retention.free_bytes(root) < reserve_bytes:
        conditions.append(Condition("reserve-exhausted", "Free space is under the reserve on the media filesystem."))
    return conditions


def newest_published_end(index_path: Path) -> dict[str, datetime]:
    """Latest published end per camera, from the index. Empty when there is no index yet."""
    import sqlite3

    if not index_path.exists():
        return {}
    db = sqlite3.connect(index_path)
    try:
        rows = db.execute("SELECT camera_id, MAX(end_utc) FROM segments WHERE kind='continuous' GROUP BY camera_id").fetchall()
    finally:
        db.close()
    return {camera: datetime.fromisoformat(end.replace("Z", "+00:00")) for camera, end in rows if end}


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    parser = argparse.ArgumentParser(description="Evaluate node alert conditions and send them.")
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True, help="alert state file")
    parser.add_argument("--index", type=Path, required=True, help="media index database")
    parser.add_argument("--cameras", required=True, help="comma-separated camera ids")
    parser.add_argument("--segment-seconds", type=int, required=True)
    parser.add_argument("--reserve-bytes", type=int, required=True)
    parser.add_argument("--desktop", action="store_true", help="send to the desktop notification service")
    parser.add_argument("--ntfy-server")
    parser.add_argument("--ntfy-topic")
    parser.add_argument("--ntfy-token-file", type=Path)
    parser.add_argument("--now", help="ISO time for tests; defaults to the current time")
    args = parser.parse_args(argv)

    now = datetime.fromisoformat(args.now) if args.now else datetime.now(timezone.utc)
    cameras = [c for c in args.cameras.split(",") if c]
    conditions = storage_conditions(args.root, args.reserve_bytes, args.segment_seconds, cameras, now,
                                    newest_published_end(args.index))
    state = AlertState(args.state)
    events = evaluate(state, conditions, now)
    channels: list[Channel] = []
    if args.desktop:
        channels.append(DesktopChannel())
    if args.ntfy_server and args.ntfy_topic:
        channels.append(NtfyChannel(args.ntfy_server, args.ntfy_topic, args.ntfy_token_file))
    dispatch(events, channels, state)
    state.save()
    failing = [name for name, record in state.data["channels"].items() if not record.get("ok", True)]
    print(f"events={len(events)} open={len(state.data['open'])} failing_channels={','.join(failing) or 'none'}",
          flush=True)
    return 0 if not failing else 1


if __name__ == "__main__":
    import sys
    sys.exit(main())
