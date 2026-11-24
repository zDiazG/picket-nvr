"""Rendered files: systemd unit, tmpfiles entry, media marker, configuration skeleton."""

from __future__ import annotations

import json

from . import restreamer as restreamer_module
from .descriptor import Descriptor

def dependency_check(restreamer_path: str) -> str:
    """Python one-liner for ExecCondition: the commands and the installed restreamer must exist."""
    return ("import os,shutil,sys; "
            "ok=all(shutil.which(c) for c in ('python3','ffmpeg','ffprobe','openssl')); "
            f"ok=ok and os.access('{restreamer_path}',os.X_OK); sys.exit(0 if ok else 1)")


def render_unit(desc: Descriptor) -> str:
    if desc.role == "storage":
        return _storage_unit(desc)
    return _service_unit(desc)


def _storage_unit(desc: Descriptor) -> str:
    restreamer = restreamer_module.install_path(desc.opt_dir)
    state_rel = desc.state_dir.removeprefix("/var/lib/")
    credentials = "".join(f"LoadCredential={name}:{desc.credentials_dir}/{name}\n" for name in desc.all_credentials)
    return f"""[Unit]
Description=Picket storage node
After=network-online.target
Wants=network-online.target
RequiresMountsFor={desc.media_root}

[Service]
Type=simple
User={desc.service_user}
Group={desc.service_user}
ExecCondition=/usr/bin/python3 -c "{dependency_check(restreamer)}"
ExecStart=/usr/bin/python3 -m picket_storage.service --config {desc.config_path} --state-dir {desc.state_dir} --restreamer-binary {restreamer}
Environment=PYTHONPATH={desc.current_link} PYTHONDONTWRITEBYTECODE=1
StateDirectory={state_rel}
StateDirectoryMode=0750
CacheDirectory=picket/storage
ReadWritePaths={desc.media_root}
{credentials}NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictRealtime=yes
LockPersonality=yes
SystemCallArchitectures=native
UMask=0027
MemoryMax={desc.memory_max}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
"""


DESCRIPTIONS = {"vision": "Picket vision node", "hub": "Picket hub"}


def _service_unit(desc: Descriptor) -> str:
    """Vision and hub units follow the storage unit's hardening. They have no media root.

    Vision needs the restreamer and runs the same dependency check as storage. Hub runs its own
    Python package, so it has no restreamer and no ExecCondition. Neither sets WorkingDirectory:
    the root helper's unit allowlist does not include it, so the release is reached through
    PYTHONPATH and the current link."""
    state_rel = desc.state_dir.removeprefix("/var/lib/")
    credentials = "".join(f"LoadCredential={name}:{desc.credentials_dir}/{name}\n" for name in desc.all_credentials)
    if desc.role == "vision":
        restreamer = restreamer_module.install_path(desc.opt_dir)
        condition = f'ExecCondition=/usr/bin/python3 -c "{dependency_check(restreamer)}"\n'
        command = (f"/usr/bin/python3 -m picket_vision.service --config {desc.config_path} "
                   f"--state-dir {desc.state_dir} --restreamer-binary {restreamer}")
    else:
        condition = ""
        command = f"/usr/bin/python3 -m picket_hub --config {desc.config_path}"
    return f"""[Unit]
Description={DESCRIPTIONS[desc.role]}
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User={desc.service_user}
Group={desc.service_user}
{condition}ExecStart={command}
Environment=PYTHONPATH={desc.current_link} PYTHONDONTWRITEBYTECODE=1
StateDirectory={state_rel}
StateDirectoryMode=0750
CacheDirectory=picket/{desc.role}
{credentials}NoNewPrivileges=yes
ProtectSystem=strict
ProtectHome=yes
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictRealtime=yes
LockPersonality=yes
SystemCallArchitectures=native
UMask=0027
MemoryMax={desc.memory_max}
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
"""


def render_tmpfiles(desc: Descriptor) -> str:
    return f"d {desc.state_dir} 0750 {desc.service_user} {desc.service_user} -\n"


def render_marker(instance_id: str, release: str) -> str:
    return (f'version = 1\ncomponent = "storage"\ninstance_id = {json.dumps(instance_id)}\n'
            f'creation_release = {json.dumps(release)}\n')


def render_config(desc: Descriptor, instance_id: str) -> str:
    """Skeleton written once. The operator owns the file afterwards."""
    q = json.dumps
    lines = [
        "# Written by picket-deploy on first apply. The operator owns this file;",
        "# apply never overwrites it. Retention and TLS values are starting points.",
        "schema = 1",
        f"instance_id = {q(instance_id)}",
        "",
        "[media]",
        f"root = {q(desc.media_root)}",
        f"filesystem_uuid = {q(desc.filesystem_uuid)}",
        f"reserve_bytes = {desc.reserve_bytes}",
        "segment_seconds = 300",
        "",
        "[retention.continuous]",
        "max_age_days = 30",
        "max_bytes_per_camera = 107374182400",
        "",
        "[retention.clips]",
        "max_age_days = 90",
        "max_bytes = 53687091200",
        "",
        "[listen]",
        f"address = {q(desc.listen_address)}",
        f"port = {desc.port}",
        f"tls_certificate = {q(desc.etc_dir + '/tls/storage.crt')}",
        'tls_key_credential = "storage-tls-key"',
        f"client_ca = {q(desc.etc_dir + '/pki/ca.crt')}",
    ]
    for cam in desc.cameras:
        lines += ["", "[[camera]]", f"id = {q(cam.id)}", f"name = {q(cam.name)}", f"vendor = {q(cam.vendor)}",
                  f"onvif = {q(f'{cam.address}:{cam.onvif_port}')}", f"profile = {q(cam.profile)}",
                  f"credential = {q(cam.credential)}"]
    return "\n".join(lines) + "\n"
