"""Deploy records: installed versions, layout versions and backups, kept in the deploy state directory."""

from __future__ import annotations

import json
import os
from pathlib import Path

NAME = "deploy.json"


def load(state_dir: Path) -> dict:
    try:
        data = json.loads((state_dir / NAME).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"schema": 1}
    return data if isinstance(data, dict) else {"schema": 1}


def save(state_dir: Path, data: dict) -> None:
    state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = state_dir / (NAME + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(data, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, state_dir / NAME)


def update_component(state_dir: Path, component: str, **fields) -> dict:
    data = load(state_dir)
    entry = data.setdefault(component, {})
    entry.update(fields)
    save(state_dir, data)
    return data


def set_component(state_dir: Path, component: str, fields: dict | None) -> None:
    """Replace a component's whole record, or remove it when ``fields`` is None."""
    data = load(state_dir)
    if fields is None:
        data.pop(component, None)
    else:
        data[component] = dict(fields)
    save(state_dir, data)
