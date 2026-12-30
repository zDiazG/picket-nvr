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


def network_address_check(address: str) -> str:
    """Fail storage startup until the configured listen address exists on this host."""
    return ("import socket; s=socket.socket(socket.AF_INET6 if ':' in '" + address + "' else socket.AF_INET); "
            "s.bind(('" + address + "',0)); s.close()")


def render_unit(desc: Descriptor) -> str:
    if desc.role == "storage":
        return _storage_unit(desc)
    return _service_unit(desc)


def _storage_unit(desc: Descriptor) -> str:
    # Storage resolves media.root's filesystem UUID at startup; hiding block devices prevents
    # findmnt from identifying the mounted filesystem.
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
ExecStartPre=/usr/bin/python3 -c "{network_address_check(desc.listen_address)}"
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
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
RestrictRealtime=yes
LockPersonality=yes
SystemCallArchitectures=native
UMask=0027
MemoryMax={desc.memory_max}
# Stop signals the service alone; it stops its FFmpeg children in order, so they write their open
# segment. With the default (control-group) systemd signals FFmpeg too, and a second signal makes
# FFmpeg exit without writing the segment. Whatever is left when the service exits is killed.
KillMode=mixed
TimeoutStopSec=120
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
"""


DESCRIPTIONS = {"vision": "Picket vision node", "hub": "Picket hub"}


def interpreter(desc: Descriptor) -> str:
    """The Python that runs a hub or vision unit: the release's own venv through the current link,
    or the system interpreter. The root helper accepts exactly this path for the role (see
    validate_unit in picket-root-helper)."""
    if desc.uses_venv:
        return f"{desc.current_link}/venv/bin/python"
    return "/usr/bin/python3"


def _service_unit(desc: Descriptor) -> str:
    """Vision and hub units follow the storage unit's hardening. They have no media root.

    Vision needs the restreamer and runs the same dependency check as storage. Hub runs its own
    Python package, so it has no restreamer and no ExecCondition. Neither sets WorkingDirectory:
    the root helper's unit allowlist does not include it, so the release is reached through
    PYTHONPATH and the current link."""
    state_rel = desc.state_dir.removeprefix("/var/lib/")
    credentials = "".join(f"LoadCredential={name}:{desc.credentials_dir}/{name}\n" for name in desc.all_credentials)
    python = interpreter(desc)
    if desc.role == "vision":
        restreamer = restreamer_module.install_path(desc.opt_dir)
        condition = f'ExecCondition={python} -c "{dependency_check(restreamer)}"\n'
        command = (f"{python} -m picket_vision.service --config {desc.config_path} "
                   f"--state-dir {desc.state_dir} --restreamer-binary {restreamer}")
    else:
        condition = ""
        command = f"{python} -m picket_hub --config {desc.config_path}"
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
# Stop signals the service alone; it stops its FFmpeg children in order, so they write their open
# segment. With the default (control-group) systemd signals FFmpeg too, and a second signal makes
# FFmpeg exit without writing the segment. Whatever is left when the service exits is killed.
KillMode=mixed
TimeoutStopSec=120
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
        if cam.ptz_profile:
            lines.append(f"ptz_profile = {q(cam.ptz_profile)}")
    return "\n".join(lines) + "\n"


def render_role_config(desc: Descriptor, instance_id: str) -> str:
    """The first-apply skeleton for a role's configuration file. Like storage's, the operator owns it afterwards."""
    if desc.role == "vision":
        return _vision_config(desc, instance_id)
    if desc.role == "hub":
        return _hub_config(desc)
    return render_config(desc, instance_id)


def _vision_config(desc: Descriptor, instance_id: str) -> str:
    q = json.dumps
    s = desc.settings
    lines = [
        "# Written by picket-deploy on first apply. The operator owns this file;",
        "# apply never overwrites it. Limits and paths are starting points.",
        "schema = 1",
        f"instance_id = {q(instance_id)}",
        f"node_id = {q(s['node_id'])}",
        "",
        "[listen]",
        f"address = {q(desc.listen_address)}",
        f"port = {desc.port}",
        f"tls_certificate = {q(desc.etc_dir + '/tls/vision.crt')}",
        'tls_key_credential = "vision-tls-key"',
        f"client_ca = {q(desc.etc_dir + '/pki/ca.crt')}",
        "",
        "[storage]",
        f"url = {q(s['storage_url'])}",
        f"instance_id = {q(s['storage_instance_id'])}",
        "",
        "[spool]",
        f"path = {q(desc.state_dir + '/spool')}",
        f"max_bytes = {s['spool_max_bytes']}",
        f"max_age_seconds = {s['spool_max_age_seconds']}",
    ]
    return "\n".join(lines) + "\n"


def _hub_config(desc: Descriptor) -> str:
    q = json.dumps
    s = desc.settings
    lines = [
        "# Written by picket-deploy on first apply. The operator owns this file;",
        "# apply never overwrites it. Paths are starting points.",
        f"public_origin = {q(s['public_origin'])}",
        f"data_dir = {q(desc.state_dir)}",
        "",
        "[listen]",
        f"host = {q(desc.listen_address)}",
        f"port = {desc.port}",
        "",
        "[storage]",
        f"base_url = {q(s['storage_url'])}",
        f"node_id = {q(s['storage_node_id'])}",
        f"client_cert = {q(desc.etc_dir + '/tls/hub.crt')}",
        f"client_key = {q('/run/credentials/picket-hub.service/hub-tls-key')}",
        f"ca = {q(desc.etc_dir + '/pki/ca.crt')}",
    ]
    if "vision_url" in s:
        lines.extend(["", "[vision]", f"base_url = {q(s['vision_url'])}",
                      f"node_id = {q(s['vision_node_id'])}"])
    return "\n".join(lines) + "\n"
