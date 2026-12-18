"""A small ONVIF client: SOAP over HTTP with a WS-UsernameToken password digest.

Written from the behavior observed on the cameras this project targets, using only the
standard library. It covers what the storage node needs: service discovery, media
profiles and stream addresses, encoder settings, and PTZ (continuous move with a
bounded duration, stop, presets).

Design rules:

* Every call has a timeout, a bounded response size and no redirects. A response that
  declares a DTD or entities is refused before parsing.
* No credential appears in an exception message, a log line or a stream address this
  module returns. Exceptions name the operation and the failure class only.
* The client only ever connects to the address it was given. Service addresses and stream
  addresses that a camera advertises are used for their path and port only, because many
  cameras advertise a stale or internal host.
* A missing operation is data, not a crash: `OnvifUnsupported` is raised for it and
  `probe_capabilities` reports it. Callers gate features on the report.
* Known deviations live in `PTZ_PROFILES`, a table of named behavior profiles. A camera picks
  one with its `ptz_profile` setting; the free-form vendor label has no effect. A missing or
  unknown name gets the `standard` profile.
"""

from __future__ import annotations

import base64
import collections
import hashlib
import http.client
import os
import re
import threading
import time
import urllib.parse
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from xml.sax.saxutils import escape

SOAP = "http://www.w3.org/2003/05/soap-envelope"
WSSE = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd"
WSU = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd"
TOKEN = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0"
MSG = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0"
WSA = "http://schemas.xmlsoap.org/ws/2004/08/addressing"
DEVICE = "http://www.onvif.org/ver10/device/wsdl"
MEDIA = "http://www.onvif.org/ver10/media/wsdl"
PTZ = "http://www.onvif.org/ver20/ptz/wsdl"
SCHEMA = "http://www.onvif.org/ver10/schema"

DEFAULT_TIMEOUT = 6.0
MAX_RESPONSE = 1 << 20
MAX_MOVE_SECONDS = 10.0
_SERVICES = ("device", "media", "ptz")
# The last path segment of a conventional ONVIF service address, such as "/onvif/ptz_service".
_SERVICE_NAME = re.compile(r"/(device|deviceio|media|media2|ptz|events|imaging|analytics|recording|search|replay|receiver|display)_service/?$", re.I)
_SAFE_TOKEN = re.compile(r"^[A-Za-z0-9._:\-]{1,128}$")
_SENSITIVE_QUERY = re.compile(r"^(user|username|usr|pass|password|pwd|passwd|token|auth|key|secret)$", re.I)


class OnvifError(Exception):
    """Base class. Messages never carry credentials, addresses or response bodies."""


class OnvifAuthError(OnvifError):
    """The camera rejected the credentials."""


class OnvifUnavailable(OnvifError):
    """The camera did not answer in time, refused the connection or sent a broken reply."""


class OnvifUnsupported(OnvifError):
    """The camera does not implement the operation."""


class OnvifFault(OnvifError):
    """The camera answered with a SOAP fault that is neither auth nor 'not supported'."""


@dataclass(frozen=True)
class Quirks:
    """One behavior profile for cameras that deviate from the ONVIF standard.

    Each field is a switch with a safe default."""

    min_interval: float = 0.0          # seconds between two calls to the same camera
    ptz_addressing: bool = False       # ContinuousMove needs WS-Addressing headers
    stop_via_zero_velocity: bool = False  # Stop is missing or unreliable: move with zero speed
    max_move_seconds: float = MAX_MOVE_SECONDS  # longest ContinuousMove the firmware honours
    stop_settle_seconds: float = 0.0   # a move sent sooner than this after a stop is dropped by the firmware
    # The same wait after the stop the node sends when a timed move runs out (the camera ends such a
    # move by itself, so that stop is not an operator's). None means stop_settle_seconds.
    expiry_settle_seconds: float | None = None
    default_rtsp_port: int = 554       # used when the advertised address has no port
    service_paths: dict = field(default_factory=dict)  # fallback paths when discovery fails


DEFAULT_PTZ_PROFILE = "standard"
DEFAULT_QUIRKS = Quirks()
PTZ_PROFILES: dict[str, Quirks] = {
    DEFAULT_PTZ_PROFILE: DEFAULT_QUIRKS,
    # For low-cost cameras with timing-sensitive PTZ firmware: calls closer than about 0.4 s
    # are dropped, ContinuousMove wants WS-Addressing, and some firmware only implements Stop
    # as a zero-velocity move. A move that runs longer than a second makes the firmware
    # ignore the following PTZ commands, so a move is cut to one second. A move that arrives
    # within about 0.6 s of a stop is accepted and then not performed; at 0.8 s it is. An
    # operator's stop keeps a margin on top of that (0.9 s); the stop that follows a move that
    # ran out on the camera waits 0.8 s, the shortest delay seen to be performed.
    "timed-step-ptz": Quirks(min_interval=0.4, ptz_addressing=True, stop_via_zero_velocity=True,
                             max_move_seconds=1.0, stop_settle_seconds=0.9,
                             expiry_settle_seconds=0.8),
}


def quirks_for(ptz_profile: str | None) -> Quirks:
    """The behavior of a named profile. A missing or unknown name gives the standard one."""
    return PTZ_PROFILES.get((ptz_profile or "").strip().lower(), DEFAULT_QUIRKS)


@dataclass(frozen=True)
class Profile:
    token: str
    name: str
    video_codec: str | None = None
    width: int | None = None
    height: int | None = None
    fps: float | None = None
    bitrate_kbps: int | None = None
    audio_codec: str | None = None
    has_ptz: bool = False


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find(element: ET.Element, name: str) -> list[ET.Element]:
    return [n for n in element.iter() if _local(n.tag) == name]


def _first_text(element: ET.Element, name: str) -> str | None:
    for node in _find(element, name):
        if node.text and node.text.strip():
            return node.text.strip()
    return None


def _number(value: str | None, kind=int):
    try:
        return kind(value) if value is not None else None
    except ValueError:
        return None


def strip_credentials(uri: str) -> str:
    """The address without userinfo and without secret-looking query values."""
    parts = urllib.parse.urlsplit(uri)
    host = parts.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    netloc = host + (f":{parts.port}" if parts.port else "")
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    clean = [(k, "REDACTED" if _SENSITIVE_QUERY.match(k) else v) for k, v in query]
    return urllib.parse.urlunsplit((parts.scheme, netloc, parts.path, urllib.parse.urlencode(clean), ""))


def _security(username: str, password: str) -> str:
    nonce = os.urandom(16)
    created = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    digest = base64.b64encode(hashlib.sha1(nonce + created.encode() + password.encode()).digest()).decode()
    return (
        f'<w:Security xmlns:w="{WSSE}" xmlns:u="{WSU}" s:mustUnderstand="1"><w:UsernameToken>'
        f'<w:Username>{escape(username)}</w:Username>'
        f'<w:Password Type="{TOKEN}#PasswordDigest">{digest}</w:Password>'
        f'<w:Nonce EncodingType="{MSG}#Base64Binary">{base64.b64encode(nonce).decode()}</w:Nonce>'
        f'<u:Created>{created}</u:Created></w:UsernameToken></w:Security>'
    )


def _velocity(pan: float, tilt: float, zoom: float | None = None) -> str:
    """A PTZ Velocity element. The schema namespace is declared on Velocity and each
    speed element starts with its `x` attribute: some firmware reads the request as text
    and ignores a PanTilt whose first attribute is a namespace declaration, while still
    acknowledging the request."""
    out = f'<m:Velocity xmlns:tt="{SCHEMA}"><tt:PanTilt x="{pan:.3f}" y="{tilt:.3f}"/>'
    if zoom is not None:
        out += f'<tt:Zoom x="{zoom:.3f}"/>'
    return out + "</m:Velocity>"


def _split_address(address: str) -> tuple[str, int]:
    host, _, port = address.rpartition(":")
    if not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError("address must be host:port")
    if any(ch in host for ch in "/@?# \r\n"):
        raise ValueError("invalid host")
    return host.strip("[]"), int(port)


def _check_token(value: str, what: str) -> str:
    if not isinstance(value, str) or not _SAFE_TOKEN.match(value):
        raise ValueError(f"invalid {what}")
    return value


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
MAX_PRESET_NAME = 100


def check_preset_name(name: object) -> str:
    """A preset name: 1 to 100 characters after trimming, no control characters. The name is
    the label the camera stores; the hub and the node list it back with the same limit."""
    if not isinstance(name, str):
        raise ValueError("invalid preset name")
    cleaned = name.strip()
    if not 1 <= len(cleaned) <= MAX_PRESET_NAME or _CONTROL.search(cleaned):
        raise ValueError("invalid preset name")
    return cleaned


def _empty_timing() -> dict:
    return {"settle": 0.0, "interval": 0.0, "soap": 0.0}


class OnvifClient:
    """One camera. Calls are serialised and spaced by the profile's `min_interval`.

    `address` is "host:port" of the ONVIF HTTP service. `sleep` and `clock` exist so tests
    do not wait.
    """

    def __init__(self, address: str, username: str, password: str, ptz_profile: str | None = None,
                 timeout: float = DEFAULT_TIMEOUT, sleep=time.sleep, clock=time.monotonic) -> None:
        self.host, self.port = _split_address(address)
        self._username = username
        self._password = password
        self.quirks = quirks_for(ptz_profile)
        self.timeout = timeout
        self._sleep = sleep
        self._clock = clock
        self._last = -1e9
        self._stopped = -1e9
        self._stop_expired = False   # the last stop was the node's, at the end of a timed move
        self._lock = threading.Lock()
        self._paths: dict[str, str] = {}
        self.calls: collections.deque[str] = collections.deque(maxlen=200)   # recent operation names, for diagnostics
        self._timing = _empty_timing()   # seconds spent waiting and in SOAP, read by take_timing

    def __repr__(self) -> str:  # never show the credentials
        return f"OnvifClient({self.host}:{self.port})"

    # -- transport ------------------------------------------------------------------------

    def _path(self, service: str) -> str:
        if service in self._paths:
            return self._paths[service]
        return self.quirks.service_paths.get(service, f"/onvif/{service}_service")

    def take_timing(self) -> dict:
        """Seconds of settle wait, minimum-interval wait and SOAP time since the last call of this
        method, then reset. The controller reads it under its camera lock, so the numbers belong
        to one command. Used for the node's log line only."""
        with self._lock:
            timing, self._timing = self._timing, _empty_timing()
        return timing

    def call(self, service: str, namespace: str, operation: str, children: str = "",
             addressing: bool = False) -> ET.Element:
        if service not in _SERVICES:
            raise ValueError("unknown service")
        path = self._path(service)
        with self._lock:
            wait = self.quirks.min_interval - (self._clock() - self._last)
            if wait > 0:
                self._sleep(wait)
                self._timing["interval"] += wait
            started = self._clock()
            try:
                return self._send(path, namespace, operation, children, addressing)
            finally:
                self._last = self._clock()
                self._timing["soap"] += self._last - started

    def _send(self, path: str, namespace: str, operation: str, children: str,
              addressing: bool) -> ET.Element:
        self.calls.append(operation)
        header = _security(self._username, self._password)
        if addressing:
            to = escape(f"http://{self.host}:{self.port}{path}")
            header = (f'<a:Action xmlns:a="{WSA}">{namespace}/{operation}</a:Action>'
                      f'<a:MessageID xmlns:a="{WSA}">urn:uuid:{os.urandom(16).hex()}</a:MessageID>'
                      f'<a:To xmlns:a="{WSA}">{to}</a:To>{header}')
        envelope = (f'<s:Envelope xmlns:s="{SOAP}"><s:Header>{header}</s:Header><s:Body>'
                    f'<m:{operation} xmlns:m="{namespace}">{children}</m:{operation}>'
                    f'</s:Body></s:Envelope>').encode()
        connection = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
        try:
            try:
                connection.request("POST", path, body=envelope, headers={
                    "Content-Type": "application/soap+xml; charset=utf-8", "Connection": "close"})
                response = connection.getresponse()
                raw = response.read(MAX_RESPONSE + 1)
                status = response.status
            except TimeoutError:
                raise OnvifUnavailable(f"{operation}: timed out") from None
            except (OSError, http.client.HTTPException):
                raise OnvifUnavailable(f"{operation}: connection failed") from None
        finally:
            connection.close()
        if len(raw) > MAX_RESPONSE:
            raise OnvifUnavailable(f"{operation}: response too large")
        if status in (401, 403):
            raise OnvifAuthError(f"{operation}: credentials rejected")
        root = self._parse(raw, operation)
        fault = _find(root, "Fault") if root is not None else []
        if fault:
            self._raise_fault(fault[0], operation)
        if status in (404, 405, 501):
            raise OnvifUnsupported(f"{operation}: not available")
        if root is None or status >= 400:
            raise OnvifUnavailable(f"{operation}: HTTP {status}")
        return root

    @staticmethod
    def _parse(raw: bytes, operation: str) -> ET.Element | None:
        if not raw.strip():
            return None
        if re.search(rb"<!(DOCTYPE|ENTITY)", raw[:4096] + raw, re.I):
            raise OnvifUnavailable(f"{operation}: refused a response with a DTD")
        try:
            return ET.fromstring(raw)
        except ET.ParseError:
            raise OnvifUnavailable(f"{operation}: unreadable response") from None

    @staticmethod
    def _raise_fault(fault: ET.Element, operation: str) -> None:
        text = " ".join(n.text or "" for n in fault.iter()).lower()
        if "notauthorized" in text or "not authorized" in text or "authentication" in text:
            raise OnvifAuthError(f"{operation}: credentials rejected")
        if any(m in text for m in ("actionnotsupported", "not implemented", "not supported",
                                   "optionalactionnotimplemented", "unknown action")):
            raise OnvifUnsupported(f"{operation}: not supported by the camera")
        raise OnvifFault(f"{operation}: the camera returned a fault")

    # -- discovery ------------------------------------------------------------------------

    def _remember(self, service: str, xaddr: str | None) -> None:
        """Keep only the path of an advertised service address.

        A path named after a different ONVIF service is ignored: some firmware advertises
        Media at the PTZ path and PTZ at the device I/O path, and a PTZ request sent there
        is acknowledged without moving the camera. The conventional path is used instead."""
        if not xaddr:
            return
        path = urllib.parse.urlsplit(xaddr.strip()).path
        if not (path.startswith("/") and "\n" not in path and "\r" not in path and len(path) < 200):
            return
        named = _SERVICE_NAME.search(path)
        if named and named.group(1).lower() != service:
            return
        self._paths[service] = path

    def get_capabilities(self) -> dict:
        root = self.call("device", DEVICE, "GetCapabilities",
                         "<m:Category>All</m:Category>")
        found = {}
        for name, service in (("Media", "media"), ("PTZ", "ptz")):
            for node in _find(root, name):
                xaddr = _first_text(node, "XAddr")
                if xaddr:
                    self._remember(service, xaddr)
                    found[service] = True
                    break
        return {"media": found.get("media", False), "ptz": found.get("ptz", False)}

    def get_services(self) -> dict:
        root = self.call("device", DEVICE, "GetServices", "<m:IncludeCapability>false</m:IncludeCapability>")
        found = {}
        for node in _find(root, "Service"):
            namespace = _first_text(node, "Namespace") or ""
            for service, ns in (("media", MEDIA), ("ptz", PTZ)):
                if namespace.startswith(ns.rsplit("/wsdl", 1)[0]):
                    self._remember(service, _first_text(node, "XAddr"))
                    found[service] = True
        return {"media": found.get("media", False), "ptz": found.get("ptz", False)}

    def probe_capabilities(self) -> dict:
        """What the camera supports, without raising for missing operations.

        Returns {"media": bool, "ptz": bool, "unsupported": [operation names],
        "source": "GetCapabilities" | "GetServices" | None}. Authentication failures and
        unreachable cameras still raise: they are not capabilities.
        """
        unsupported: list[str] = []
        for source, method in (("GetCapabilities", self.get_capabilities), ("GetServices", self.get_services)):
            try:
                result = method()
                result.update(unsupported=unsupported, source=source)
                return result
            except OnvifUnsupported:
                unsupported.append(source)
            except OnvifFault:
                unsupported.append(source)
        # Neither exists: assume the default media path and treat PTZ as unknown.
        return {"media": True, "ptz": False, "unsupported": unsupported, "source": None}

    # -- media ----------------------------------------------------------------------------

    @staticmethod
    def _video(node: ET.Element) -> dict:
        return {
            "video_codec": _first_text(node, "Encoding"),
            "width": _number(_first_text(node, "Width")),
            "height": _number(_first_text(node, "Height")),
            "fps": _number(_first_text(node, "FrameRateLimit"), float),
            "bitrate_kbps": _number(_first_text(node, "BitrateLimit")),
        }

    def get_profiles(self) -> list[Profile]:
        root = self.call("media", MEDIA, "GetProfiles")
        profiles = []
        for node in _find(root, "Profiles"):
            token = node.get("token")
            if not token or not _SAFE_TOKEN.match(token):
                continue
            video_nodes = _find(node, "VideoEncoderConfiguration")
            audio_nodes = _find(node, "AudioEncoderConfiguration")
            video = self._video(video_nodes[0]) if video_nodes else {}
            audio = _first_text(audio_nodes[0], "Encoding") if audio_nodes else None
            name = ""
            for child in node:
                if _local(child.tag) == "Name":
                    name = (child.text or "").strip()[:100]
            profiles.append(Profile(token=token, name=name, audio_codec=audio,
                                    has_ptz=bool(_find(node, "PTZConfiguration")), **video))
        return profiles

    def get_video_encoder_configurations(self) -> list[dict]:
        root = self.call("media", MEDIA, "GetVideoEncoderConfigurations")
        return [{"token": n.get("token"), **self._video(n)} for n in _find(root, "Configurations")]

    def get_video_encoder_configuration(self, config_token: str) -> dict:
        _check_token(config_token, "configuration token")
        root = self.call("media", MEDIA, "GetVideoEncoderConfiguration",
                         f"<m:ConfigurationToken>{escape(config_token)}</m:ConfigurationToken>")
        nodes = _find(root, "Configuration")
        if not nodes:
            raise OnvifFault("GetVideoEncoderConfiguration: empty answer")
        return {"token": nodes[0].get("token"), **self._video(nodes[0])}

    def get_stream_uri(self, profile_token: str) -> str:
        """RTSP address for a profile, with the advertised host replaced by the configured
        one and no credentials. The port the camera advertises is kept."""
        _check_token(profile_token, "profile token")
        children = (f'<m:StreamSetup><Stream xmlns="{SCHEMA}">RTP-Unicast</Stream>'
                    f'<Transport xmlns="{SCHEMA}"><Protocol>RTSP</Protocol></Transport></m:StreamSetup>'
                    f'<m:ProfileToken>{escape(profile_token)}</m:ProfileToken>')
        root = self.call("media", MEDIA, "GetStreamUri", children)
        uri = _first_text(root, "Uri")
        if not uri or any(ch in uri for ch in "\r\n' "):
            raise OnvifFault("GetStreamUri: no usable address")
        parts = urllib.parse.urlsplit(uri)
        if parts.scheme != "rtsp" or not parts.path:
            raise OnvifFault("GetStreamUri: not an RTSP address")
        try:
            port = parts.port or self.quirks.default_rtsp_port
        except ValueError:
            raise OnvifFault("GetStreamUri: invalid port") from None
        host = f"[{self.host}]" if ":" in self.host else self.host
        return strip_credentials(urllib.parse.urlunsplit(("rtsp", f"{host}:{port}", parts.path, parts.query, "")))

    # -- PTZ ------------------------------------------------------------------------------

    def ptz_get_configurations(self) -> list[dict]:
        root = self.call("ptz", PTZ, "GetConfigurations")
        return [{"token": n.get("token"), "name": _first_text(n, "Name")} for n in _find(root, "PTZConfiguration")]

    def ptz_features(self, profile_token: str) -> dict:
        """What the PTZ service of this camera really offers, read from the camera.

        ``zoom`` is true only when a PTZ configuration advertises a continuous zoom velocity
        space (the space a ContinuousMove with a zoom speed needs). ``presets`` is true only
        when GetPresets answers; an empty list still means the camera supports presets. A
        missing operation, a fault or a connection the camera closes reads as false and is
        never guessed from the camera brand. A refused login raises, because that is not a
        capability; callers reach the camera before asking for its features."""
        zoom = False
        try:
            zoom = bool(_find(self.call("ptz", PTZ, "GetConfigurations"), "DefaultContinuousZoomVelocitySpace"))
        except (OnvifUnsupported, OnvifFault):
            pass
        except OnvifUnavailable:
            # Some firmware closes the connection for PTZ operations it lacks. The caller
            # has just reached this camera, so treat a dropped optional call as missing.
            pass
        presets = False
        try:
            self.ptz_get_presets(profile_token)
            presets = True
        except (OnvifUnsupported, OnvifFault, OnvifUnavailable):
            pass
        return {"zoom": zoom, "presets": presets}

    def ptz_continuous_move(self, profile_token: str, pan: float = 0.0, tilt: float = 0.0,
                            zoom: float = 0.0, seconds: float = 1.0) -> None:
        """Move at the given speeds (each clamped to -1..1) for at most `seconds` (clamped to
        0.1..the profile's limit, at most MAX_MOVE_SECONDS). The duration is sent as the ONVIF Timeout, so a lost control
        connection still ends the move on the camera. Callers should also send `ptz_stop` on
        release."""
        _check_token(profile_token, "profile token")
        clamp = lambda v: max(-1.0, min(1.0, float(v)))  # noqa: E731
        duration = max(0.1, min(MAX_MOVE_SECONDS, self.quirks.max_move_seconds, float(seconds)))
        children = (f'<m:ProfileToken>{escape(profile_token)}</m:ProfileToken>'
                    + _velocity(clamp(pan), clamp(tilt), clamp(zoom))
                    + f'<m:Timeout>PT{duration:.1f}S</m:Timeout>')
        self._settle()
        self.call("ptz", PTZ, "ContinuousMove", children, addressing=self.quirks.ptz_addressing)

    def _settle(self) -> None:
        """Wait out the profile's settle time after a stop, so the next move is performed."""
        settle = self.quirks.stop_settle_seconds
        if self._stop_expired and self.quirks.expiry_settle_seconds is not None:
            settle = self.quirks.expiry_settle_seconds
        wait = settle - (self._clock() - self._stopped)
        if wait > 0:
            self._sleep(wait)
            with self._lock:   # take_timing swaps the counters under the same lock
                self._timing["settle"] += wait

    def ptz_stop(self, profile_token: str, expired: bool = False) -> None:
        """Stop the camera. ``expired`` marks the stop the node sends when a timed move ran out,
        which the profile may treat with a shorter settle wait than an operator's stop."""
        _check_token(profile_token, "profile token")
        token = escape(profile_token)
        if not self.quirks.stop_via_zero_velocity:
            try:
                self.call("ptz", PTZ, "Stop", f"<m:ProfileToken>{token}</m:ProfileToken>"
                          "<m:PanTilt>true</m:PanTilt><m:Zoom>true</m:Zoom>")
                self._stopped, self._stop_expired = self._clock(), expired
                return
            except (OnvifUnsupported, OnvifFault):
                pass  # some firmware only implements ContinuousMove, including zero speed
        self.call("ptz", PTZ, "ContinuousMove",
                  f'<m:ProfileToken>{token}</m:ProfileToken>' + _velocity(0.0, 0.0)
                  + '<m:Timeout>PT0.1S</m:Timeout>',
                  addressing=self.quirks.ptz_addressing)
        self._stopped, self._stop_expired = self._clock(), expired

    def ptz_get_presets(self, profile_token: str) -> list[dict]:
        _check_token(profile_token, "profile token")
        root = self.call("ptz", PTZ, "GetPresets", f"<m:ProfileToken>{escape(profile_token)}</m:ProfileToken>")
        return [{"token": n.get("token"), "name": _first_text(n, "Name")} for n in _find(root, "Preset")]

    def ptz_goto_preset(self, profile_token: str, preset_token: str) -> None:
        _check_token(profile_token, "profile token")
        _check_token(preset_token, "preset token")
        self._settle()
        self.call("ptz", PTZ, "GotoPreset", f"<m:ProfileToken>{escape(profile_token)}</m:ProfileToken>"
                  f"<m:PresetToken>{escape(preset_token)}</m:PresetToken>")

    def ptz_set_preset(self, profile_token: str, name: str, preset_token: str | None = None) -> str:
        """Save the camera's current position as a preset and return the preset token.

        Without `preset_token` the camera picks one. With it, an existing preset of that token
        is overwritten. The camera's answer is required to carry a token: a save that cannot be
        addressed afterwards is reported as a fault."""
        _check_token(profile_token, "profile token")
        name = check_preset_name(name)
        children = (f"<m:ProfileToken>{escape(profile_token)}</m:ProfileToken>"
                    f"<m:PresetName>{escape(name)}</m:PresetName>")
        if preset_token is not None:
            _check_token(preset_token, "preset token")
            children += f"<m:PresetToken>{escape(preset_token)}</m:PresetToken>"
        root = self.call("ptz", PTZ, "SetPreset", children)
        token = _first_text(root, "PresetToken")
        if not token or not _SAFE_TOKEN.match(token):
            raise OnvifFault("SetPreset: no usable preset token")
        return token

    def ptz_remove_preset(self, profile_token: str, preset_token: str) -> None:
        _check_token(profile_token, "profile token")
        _check_token(preset_token, "preset token")
        self.call("ptz", PTZ, "RemovePreset", f"<m:ProfileToken>{escape(profile_token)}</m:ProfileToken>"
                  f"<m:PresetToken>{escape(preset_token)}</m:PresetToken>")
