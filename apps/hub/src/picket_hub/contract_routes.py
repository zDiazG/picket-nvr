"""Operations of picket-contracts openapi/hub.openapi.yaml 0.9.0 (method, path under /api/v1).

OPERATIONS has one entry for each operation the contract declares. The hub answers 501 for an operation listed here that it does not implement, and 404 for
a path that is not in the contract. INTERNAL lists the routes the hub serves that the contract does
not declare. A test keeps both lists in step with the hub's routes and the specification.
"""

from __future__ import annotations

import re

CONTRACT_VERSION = "0.9.0"

OPERATIONS = (
    ("POST", "/session"),
    ("DELETE", "/session"),
    ("POST", "/session/totp"),
    ("POST", "/session/reauth"),
    ("GET", "/me"),
    ("PUT", "/me/password"),
    ("POST", "/me/totp"),
    ("DELETE", "/me/totp"),
    ("POST", "/me/totp/verify"),
    ("GET", "/me/settings"),
    ("PUT", "/me/settings"),
    ("GET", "/me/avatar"),
    ("PUT", "/me/avatar"),
    ("DELETE", "/me/avatar"),
    ("GET", "/me/notifications"),
    ("PUT", "/me/notifications"),
    ("POST", "/me/notifications/ntfy"),
    ("POST", "/me/notifications/test"),
    ("GET", "/users"),
    ("POST", "/users"),
    ("GET", "/users/{user_id}"),
    ("GET", "/users/{user_id}/avatar"),
    ("PATCH", "/users/{user_id}"),
    ("DELETE", "/users/{user_id}"),
    ("POST", "/users/{user_id}/password-reset"),
    ("POST", "/users/{user_id}/approve"),
    ("POST", "/users/{user_id}/reject"),
    ("DELETE", "/users/{user_id}/totp"),
    ("DELETE", "/users/{user_id}/sessions"),
    ("PUT", "/users/{user_id}/grants"),
    ("GET", "/grants"),
    ("GET", "/audit"),
    ("GET", "/setup"),
    ("GET", "/setup/state"),
    ("POST", "/setup/admin"),
    ("POST", "/signup"),
    ("GET", "/nodes"),
    ("POST", "/nodes"),
    ("GET", "/nodes/{node_id}"),
    ("PATCH", "/nodes/{node_id}"),
    ("DELETE", "/nodes/{node_id}"),
    ("GET", "/nodes/{node_id}/health"),
    ("GET", "/nodes/{node_id}/settings/schema"),
    ("GET", "/nodes/{node_id}/settings"),
    ("PATCH", "/nodes/{node_id}/settings"),
    ("PUT", "/nodes/{node_id}/notify"),
    ("POST", "/nodes/{node_id}/notify/test"),
    ("GET", "/nodes/{node_id}/metrics"),
    ("GET", "/nodes/{node_id}/logs"),
    ("GET", "/health/overview"),
    ("GET", "/cameras"),
    ("POST", "/cameras"),
    ("POST", "/cameras/probe"),
    ("POST", "/cameras/discover"),
    ("POST", "/cameras/test"),
    ("GET", "/cameras/{camera_id}"),
    ("PATCH", "/cameras/{camera_id}"),
    ("DELETE", "/cameras/{camera_id}"),
    ("PUT", "/cameras/{camera_id}/credentials"),
    ("GET", "/groups"),
    ("POST", "/groups"),
    ("PATCH", "/groups/{group_id}"),
    ("DELETE", "/groups/{group_id}"),
    ("GET", "/cameras/{camera_id}/still"),
    ("POST", "/cameras/{camera_id}/live"),
    ("GET", "/live-sessions/{session_id}"),
    ("POST", "/live-sessions/{session_id}/upgrade"),
    ("DELETE", "/live-sessions/{session_id}"),
    ("GET", "/live-sessions/{session_id}/{name}"),
    ("GET", "/live-sessions/{session_id}/{profile}/{name}"),
    ("GET", "/live-pools"),
    ("POST", "/cameras/{camera_id}/capture"),
    ("GET", "/cameras/{camera_id}/capture"),
    ("DELETE", "/cameras/{camera_id}/capture"),
    ("GET", "/cameras/{camera_id}/clips"),
    ("POST", "/cameras/{camera_id}/ptz"),
    ("POST", "/cameras/{camera_id}/ptz/control"),
    ("GET", "/cameras/{camera_id}/presets"),
    ("POST", "/cameras/{camera_id}/presets"),
    ("DELETE", "/cameras/{camera_id}/presets/{preset_id}"),
    ("GET", "/cameras/{camera_id}/coverage"),
    ("GET", "/cameras/{camera_id}/motion"),
    ("GET", "/cameras/{camera_id}/playlist"),
    ("GET", "/media/{media_id}"),
    ("GET", "/media/{media_id}/video/init"),
    ("GET", "/media/{media_id}/video"),
    ("GET", "/events"),
    ("GET", "/events/{event_id}"),
    ("PATCH", "/events/{event_id}"),
    ("GET", "/events/{event_id}/thumbnail"),
    ("PUT", "/events/{event_id}/review"),
    ("POST", "/events/review"),
    ("POST", "/cameras/{camera_id}/events"),
    ("GET", "/review-items"),
    ("PUT", "/review-items/{item_id}/review"),
    ("GET", "/exports"),
    ("POST", "/exports"),
    ("GET", "/exports/{export_id}"),
    ("DELETE", "/exports/{export_id}"),
    ("GET", "/exports/{export_id}/download"),
    ("GET", "/settings/notify"),
    ("PUT", "/settings/notify"),
    ("POST", "/settings/notify/test"),
    ("GET", "/settings/registration"),
    ("PUT", "/settings/registration"),
    ("GET", "/settings/appearance"),
    ("PUT", "/settings/appearance"),
    ("GET", "/settings/live"),
    ("PUT", "/settings/live"),
    ("GET", "/health"),
    ("GET", "/about"),
)

# Routes the hub serves that the contract does not declare, with the reason. Clients must not rely on them.
# Empty: every served route is declared. Add an entry only with a reason.
INTERNAL: dict[tuple[str, str], str] = {}

_PATTERNS = tuple((method, re.compile("^" + re.sub(r"\{[^/}]+\}", "[^/]+", path) + "$")) for method, path in OPERATIONS)


def in_contract(method: str, path: str) -> bool:
    return any(m == method and pattern.match(path) for m, pattern in _PATTERNS)


def path_in_contract(path: str) -> bool:
    return any(pattern.match(path) for _, pattern in _PATTERNS)
