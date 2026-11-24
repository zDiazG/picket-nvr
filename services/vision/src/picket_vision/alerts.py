"""Node alerts that work with no hub present. Copied and adapted from the storage node.

The vision service raises conditions for a failed capture, a stopped restreamer and the
recording module's own (storage unreachable, spool dropping, headroom low, items refused).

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

REPEAT_SECONDS = 6 * 3600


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
    titles = {"open": "Picket alert", "repeat": "Picket alert (still open)", "recovered": "Picket recovered"}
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
