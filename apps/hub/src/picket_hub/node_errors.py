"""How the hub reports a storage node that refused a request or did not answer.

Every hub route that calls the node uses `failure_parts` for the failures it has no domain code for, so
one cause has one code on every route:

* a refused connection, so nothing was sent: 503 node_unreachable (with Retry-After)
* a timeout, where the node may have applied the request: 504 node_timeout
* an identity the hub could not prove: 503 node_untrusted
* a 409 from the node: 409 node_conflict
* a 404 from the node: 404 not_found, except the node's unknown_route, which is a node that does not
  match this hub: 502 node_error
* a 400 from the node: 400 invalid_request
* anything else (a 5xx, a status the hub does not know, an interrupted or unreadable answer):
  502 node_error

A route that knows a domain code for a node status handles that status itself and calls this module
for the rest. The module returns (status, code, message, headers) and never builds an ApiError, so the
app module can import it without a cycle.
"""

import re

from .storage_client import StorageRefused, StorageStatus, StorageUnavailable

RETRY_AFTER = {"Retry-After": "5"}
# The userinfo ends at the last "@" before the path, so a password that contains "@" is covered. A raw "/" in
# the password ends the match early; the hub writes logins into URLs percent-encoded, so a "/" arrives as %2F.
URL_CREDENTIALS = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://)[^\s/]*@")


def redact(text: str) -> str:
    """Remove user:password@ from URLs in text that may reach a browser."""
    return URL_CREDENTIALS.sub(r"\1***@", text)


def failure_parts(exc: Exception) -> tuple[int, str, str, dict]:
    """(status, code, message, headers). Every message is redacted, because a node may echo a camera address
    with its login in an error text."""
    status, code, message, headers = _parts(exc)
    return status, code, redact(message)[:500], headers


def _parts(exc: Exception) -> tuple[int, str, str, dict]:
    if isinstance(exc, StorageStatus):
        message = (exc.message or "the storage node refused the request")[:300]
        if exc.status == 404 and exc.code != "unknown_route":
            return 404, "not_found", message, {}
        if exc.status == 400:
            return 400, "invalid_request", message, {}
        if exc.status == 409:
            return 409, "node_conflict", message, {}
        return 502, "node_error", message, {}
    if isinstance(exc, StorageRefused):
        return 503, "node_untrusted", "the storage node did not prove its identity", {}
    if isinstance(exc, StorageUnavailable):
        if exc.reason == "refused":
            return 503, "node_unreachable", "the storage node cannot be reached; nothing was sent", dict(RETRY_AFTER)
        if exc.reason == "timed_out":
            return (504, "node_timeout",
                    "the storage node did not answer in time; the request may have been applied", {})
    return 502, "node_error", "the storage node sent an interrupted or unreadable answer", {}
