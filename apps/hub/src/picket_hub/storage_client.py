"""Client for the storage node API over mutual TLS.

The hub presents its role-`hub` certificate. It trusts only the Picket CA, and after the
handshake it requires the server certificate to carry exactly one node URI,
`urn:picket:node:storage:<node_id>`, for the configured node. DNS names are not checked: they
locate a node, they never identify it. The check runs when the handshake completes, before one
byte of the request is sent, so a camera login in a request body never reaches a node with
another identity. It runs again on the response headers, before any body is read or relayed.

Both checks also refuse a node whose certificate serial is on the revocation list beside the CA
certificate (``revoked.json``, see revocation.py). The list is re-read when it changes.
"""

from __future__ import annotations

import hashlib
import logging
import ssl
import time
from typing import Any

import httpx

from .config import StorageNode, VisionNode
from .revocation import RevocationList

URI_PREFIX = "urn:picket:node:"
LOG = logging.getLogger("picket_hub.storage_client")
# After the node fails to answer, requests fail at once for this long instead of each waiting
# for the connect timeout. The health poll still goes out (probe) and ends the hold on success.
DOWN_HOLD_SECONDS = 30.0


class StorageUnavailable(Exception):
    """The node did not answer, or did not prove its identity.

    `reason` tells what the hub knows about the request: "refused" when the connection was never
    made, so nothing reached the node; "timed_out" when the node may have received and applied it;
    "unknown" for everything else, such as a dropped connection or an unreadable answer.
    """

    def __init__(self, message: str = "", reason: str = "unknown") -> None:
        super().__init__(message)
        self.reason = reason


class StorageRefused(StorageUnavailable):
    """The node answered, but its certificate does not chain to the CA or names another node."""


class StorageStatus(Exception):
    """The node answered with an error status."""

    def __init__(self, status: int, code: str, message: str = "") -> None:
        super().__init__(f"{status} {code}")
        self.status, self.code, self.message = status, code, message


def make_context(node: StorageNode | VisionNode, revoked: RevocationList | None = None) -> ssl.SSLContext:
    expected = node.expected_san
    revoked = revoked or RevocationList.beside(node.ca)

    class NodeSSLObject(ssl.SSLObject):
        """Refuses the connection when the handshake ends with another node's certificate."""

        def do_handshake(self) -> None:
            super().do_handshake()
            try:
                check_peer(self.getpeercert(), expected, revoked)
            except StorageRefused as exc:
                raise ssl.SSLCertVerificationError(str(exc)) from None

    context = ssl.create_default_context(ssl.Purpose.SERVER_AUTH, cafile=str(node.ca))
    context.sslobject_class = NodeSSLObject
    context.check_hostname = False   # identity is the URI SAN, checked per response
    context.verify_mode = ssl.CERT_REQUIRED
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(node.client_cert), str(node.client_key))
    return context


def check_peer_uri(certificate: dict | None, expected: str) -> None:
    role = expected.split(":")[3] if len(expected.split(":")) > 3 else "node"
    uris = [value for kind, value in (certificate or {}).get("subjectAltName", ()) if kind == "URI"]
    node_uris = [value for value in uris if value.startswith(URI_PREFIX)]
    if node_uris != [expected]:
        raise StorageRefused(f"the {role} node presented an unexpected identity")


def check_peer(certificate: dict | None, expected: str, revoked: RevocationList) -> None:
    check_peer_uri(certificate, expected)
    reason = revoked.refusal(certificate)
    if reason:
        role = expected.split(":")[3] if len(expected.split(":")) > 3 else "node"
        LOG.warning("refused the %s node certificate: %s", role, reason)
        raise StorageRefused(f"the {role} node certificate is revoked ({reason})")


class StorageClient:
    def __init__(self, node: StorageNode | VisionNode, clock=time.monotonic) -> None:
        self.node = node
        self._clock = clock
        self._down_until = 0.0
        self._revoked = RevocationList.beside(node.ca)
        self._context = make_context(node, self._revoked)
        self._client = self._new_client()

    def _new_client(self) -> httpx.AsyncClient:
        timeout = httpx.Timeout(self.node.timeout_seconds, read=60.0)
        return httpx.AsyncClient(base_url=self.node.base_url, verify=self._context, timeout=timeout,
                                 limits=httpx.Limits(max_connections=32, max_keepalive_connections=8),
                                 follow_redirects=False, trust_env=False)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _send(self, path: str, params: dict | None = None, headers: dict | None = None,
                    method: str = "GET", json_body: Any = None, probe: bool = False) -> httpx.Response:
        if not probe and self._clock() < self._down_until:
            raise StorageUnavailable(f"{self.role} node unreachable: it did not answer a moment ago", reason="refused")
        request = self._client.build_request(method, path, params=params, headers=headers, json=json_body)
        try:
            response = await self._client.send(request, stream=True)
        except (httpx.HTTPError, ssl.SSLError, OSError) as exc:
            cause = exc
            while cause is not None:
                if isinstance(cause, ssl.SSLCertVerificationError):
                    if "unexpected identity" in str(cause):
                        raise StorageRefused(f"the {self.role} node presented an unexpected identity") from exc
                    if "is revoked" in str(cause):
                        raise StorageRefused(f"the {self.role} node certificate is revoked") from exc
                    raise StorageRefused(f"the {self.role} node certificate was not accepted") from exc
                cause = cause.__cause__ or cause.__context__
            self._down_until = self._clock() + DOWN_HOLD_SECONDS
            # A refused or timed-out connect never sent the request. A read or write timeout may have
            # left it with the node, which can apply it even though the hub gave up waiting.
            if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout, ConnectionRefusedError)):
                reason = "refused"
            elif isinstance(exc, httpx.TimeoutException):
                reason = "timed_out"
            else:
                reason = "unknown"
            raise StorageUnavailable(f"{self.role} node unreachable: {type(exc).__name__}", reason=reason) from exc
        self._down_until = 0.0
        try:
            stream = response.extensions.get("network_stream")
            ssl_object = stream.get_extra_info("ssl_object") if stream is not None else None
            check_peer(ssl_object.getpeercert() if ssl_object is not None else None, self.node.expected_san,
                       self._revoked)
        except StorageUnavailable:
            await response.aclose()
            old, self._client = self._client, self._new_client()   # drop pooled connections to that peer
            await old.aclose()
            raise
        return response

    async def _error(self, response: httpx.Response) -> StorageStatus:
        try:
            body = await response.aread()
            data = httpx.Response(response.status_code, content=body).json()
            code, message = str(data.get("code", "node_error")), str(data.get("message", ""))[:200]
        except (ValueError, AttributeError):
            code, message = "node_error", ""
        finally:
            await response.aclose()
        return StorageStatus(response.status_code, code, message)

    @property
    def role(self) -> str:
        parts = self.node.expected_san.split(":")
        return parts[3] if len(parts) > 3 else "storage"

    async def _json(self, response: httpx.Response) -> Any:
        if response.status_code != 200:
            raise await self._error(response)
        try:
            await response.aread()
            return response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise StorageUnavailable(f"the {self.role} node sent an unreadable answer") from exc
        finally:
            await response.aclose()

    async def get_json(self, path: str, params: dict | None = None) -> Any:
        return await self._json(await self._send(path, params))

    async def write_json(self, method: str, path: str, body: dict | None, ok: tuple[int, ...] = (200, 201),
                         headers: dict | None = None) -> dict:
        """A camera write, probe or test. The body may hold a camera login: it is sent once over
        this mTLS connection and never logged or kept. Error statuses are raised with the node's
        code and message, which never repeat a secret. ``headers`` adds request headers, such as the
        hub's request id for the node's log."""
        return (await self.write_json_status(method, path, body, ok, headers))[1]

    async def write_json_status(self, method: str, path: str, body: dict | None,
                                ok: tuple[int, ...] = (200, 201), headers: dict | None = None) -> tuple[int, dict]:
        """Like write_json, with the node's status, for routes whose 200 and 201 differ."""
        response = await self._send(path, headers=headers, method=method, json_body=body)
        if response.status_code not in ok:
            raise await self._error(response)
        try:
            await response.aread()
            return response.status_code, response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise StorageUnavailable(f"the {self.role} node sent an unreadable answer") from exc
        finally:
            await response.aclose()

    async def cameras(self) -> dict:
        return await self.get_json("/v1/cameras")

    async def health(self) -> dict:
        return await self.get_json("/v1/health")

    async def health_with_fingerprint(self) -> tuple[dict, str | None]:
        """Health and the SHA-256 of the certificate the node presented (DER, lowercase hex)."""
        response = await self._send("/v1/health", probe=True)
        fingerprint = None
        stream = response.extensions.get("network_stream")
        ssl_object = stream.get_extra_info("ssl_object") if stream is not None else None
        der = ssl_object.getpeercert(binary_form=True) if ssl_object is not None else None
        if der:
            fingerprint = hashlib.sha256(der).hexdigest()
        return await self._json(response), fingerprint

    async def coverage(self, camera: str, start: str, end: str, cursor: str | None = None) -> dict:
        params = {"camera": camera, "from": start, "to": end}
        if cursor:
            params["cursor"] = cursor
        return await self.get_json("/v1/coverage", params)

    async def open_media(self, media_id: str, range_header: str | None = None) -> httpx.Response:
        """A streaming response for the caller to relay and close. Error statuses are raised."""
        response = await self._send(f"/v1/media/{media_id}", headers={"Range": range_header} if range_header else None)
        if response.status_code not in (200, 206):
            raise await self._error(response)
        return response

    async def open_live(self, camera_id: str, profile: str = "hd") -> httpx.Response:
        """The node's live stream of one camera (fragmented MP4 without a length) for the caller
        to read and close. The node's identity was checked before this returns; error statuses
        are raised. The stream carries no camera address or credential."""
        if profile not in ("sd", "hd"):
            raise ValueError("profile must be sd or hd")
        response = await self._send(f"/v1/cameras/{camera_id}/live", params={"profile": profile})
        if response.status_code != 200:
            raise await self._error(response)
        return response

    async def media_prefix(self, media_id: str, length: int) -> tuple[bytes, int]:
        """The first `length` bytes of a medium and its total size."""
        response = await self.open_media(media_id, f"bytes=0-{length - 1}")
        try:
            data = b""
            async for chunk in response.aiter_raw():
                data += chunk
                if len(data) >= length:
                    break
            data = data[:length]
            if response.status_code == 206:
                total = int(response.headers["content-range"].rsplit("/", 1)[1])
            else:
                total = int(response.headers.get("content-length", len(data)))
            return data, total
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            raise StorageUnavailable(f"the {self.role} node sent an unreadable answer") from exc
        finally:
            await response.aclose()
