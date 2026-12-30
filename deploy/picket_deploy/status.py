"""Installed version, current link, unit state and a status.json summary."""

from __future__ import annotations

import json
from pathlib import Path

from . import component, records
from .descriptor import Descriptor
from .host import HostAccessError, Host
from .pki import Pki

CERT_WARN_DAYS = 30


def _layout(read, host, desc):
    """The layout, or a note when the service user's marker is not readable here (status never sudoes)."""
    try:
        return read(host, desc)
    except HostAccessError:
        return "unreadable by this user"



def collect(desc: Descriptor, host: Host, state_dir: Path | None = None) -> list[str]:
    lines = []
    versions = [v for v in host.listdir(desc.install_root) if v != "current"]
    lines.append(f"installed versions: {', '.join(versions) if versions else 'none'}")
    target = host.readlink(desc.current_link)
    lines.append(f"current: {target if target else 'not set'}")
    if target and target.rstrip("/").rsplit("/", 1)[-1] != desc.release_version:
        lines.append(f"note: descriptor wants {desc.release_version}")
    release = f"{target}" if target else None
    lines.append("layout: " + ", ".join(
        f"{name} {value if value is not None else 'unknown'}" for name, value in (
            ("state", _layout(component.state_layout, host, desc)),
            ("media", _layout(component.media_layout, host, desc)),
            ("release", component.release_layout(host, release, desc.role) if release else None))))
    last = records.load(state_dir).get(desc.role, {}).get("last_backup") if state_dir else None
    if last:
        lines.append(f"last backup: {last.get('kind', '?')} {last.get('time', '?')} {last.get('path', '?')}")
    else:
        lines.append("last backup: none recorded")
    days = Pki(host).expiry_days(f"{desc.etc_dir}/tls/{desc.role}.crt")
    if days is None:
        lines.append("tls certificate: not installed or not readable")
    elif days < 0:
        lines.append(f"tls certificate: EXPIRED {-days} day(s) ago")
    elif days < CERT_WARN_DAYS:
        lines.append(f"tls certificate: warning, expires in {days} day(s); renew with pki sign and install")
    else:
        lines.append(f"tls certificate: expires in {days} day(s)")
    if host.exists(f"/etc/systemd/system/{desc.unit_name}"):
        state = host.unit_state(desc.unit_name)
        lines.append(f"unit {desc.unit_name}: {state['active']}, {state['enabled']}")
    else:
        lines.append(f"unit {desc.unit_name}: not installed")
    try:
        text, unreadable = host.read_text(f"{desc.state_dir}/status.json"), False
    except HostAccessError:
        text, unreadable = None, True
    if unreadable:
        lines.append("status.json: not readable by this user (status does not use sudo)")
    elif text is None:
        lines.append("status.json: not readable or not present")
    else:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            lines.append("status.json: not valid JSON")
        else:
            lines.append("status.json:")
            if isinstance(data, dict):
                for key in sorted(data)[:12]:
                    value = data[key]
                    if isinstance(value, (str, int, float, bool)) or value is None:
                        shown = str(value)[:80]
                    elif isinstance(value, (list, dict)):
                        shown = f"{type(value).__name__} of {len(value)}"
                    else:
                        shown = "?"
                    lines.append(f"  {key}: {shown}")
    return lines
