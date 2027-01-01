"""A fake RTSP camera for tests. Standard library only, bound to 127.0.0.1.

It speaks the request and response shapes the storage node relies on: OPTIONS,
DESCRIBE, SETUP, PLAY, TEARDOWN and GET_PARAMETER, with CSeq and Session headers.
It is not a media server. Its job is to behave like a camera with one fault at a
time, so the recorder's reaction can be tested without a physical device.

Fault modes:

  ok            every request succeeds
  auth_failure  every request gets 401: the camera rejects all credentials
  slow          every response waits `delay` seconds first
  offline       the listener is closed, so connections are refused
  session_limit at most `session_limit` PLAY sessions at once; the next gets 453
  missing       the methods in `missing` answer 501 Not Implemented

The same object also serves ONVIF over SOAP/HTTP on a second loopback port
(`onvif_port`, `onvif_address`): GetServices, GetCapabilities, GetProfiles,
GetStreamUri, GetVideoEncoderConfiguration(s) and the PTZ operations
GetConfigurations, ContinuousMove, Stop, GotoPreset and GetPresets. It checks the
WS-UsernameToken password digest against `username` and `password`. The fault
modes above apply to ONVIF too (auth_failure answers a SOAP NotAuthorized fault, or
HTTP 401 with `onvif_http_401`; slow delays each answer; offline refuses connections).
Extra ONVIF knobs live on Faults: `onvif_missing` (operations answering
ActionNotSupported), `onvif_ptz` (False removes the PTZ service), `onvif_ptz_profiles` (False: no profile
carries a PTZ configuration), `onvif_zoom` (the PTZ configuration advertises continuous zoom), `stale_uri` (the
stream URI and service addresses name an unreachable host) and `require_addressing`
(ContinuousMove needs WS-Addressing headers).

Counters are kept for assertions: `connections`, `requests`, the number of
PLAY sessions open right now (`active_sessions`), and for ONVIF `onvif_calls` (operation
names in order) and `ptz_log` (PTZ operations with their arguments).
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import socket
import re
import socketserver
import threading
import time
import xml.etree.ElementTree as ET
from xml.sax.saxutils import escape
from dataclasses import dataclass, field

SDP = (
    "v=0\r\n"
    "o=- 0 0 IN IP4 127.0.0.1\r\n"
    "s=fake camera\r\n"
    "t=0 0\r\n"
    "m=video 0 RTP/AVP 96\r\n"
    "a=rtpmap:96 H264/90000\r\n"
    "a=control:track1\r\n"
)
METHODS = ("OPTIONS", "DESCRIBE", "SETUP", "PLAY", "TEARDOWN", "GET_PARAMETER")


ONVIF_OPERATIONS = (
    "GetServices", "GetCapabilities", "GetProfiles", "GetStreamUri",
    "GetVideoEncoderConfiguration", "GetVideoEncoderConfigurations",
    "GetConfigurations", "ContinuousMove", "Stop", "GotoPreset", "GetPresets",
    "SetPreset", "RemovePreset",
)
PTZ_OPERATIONS = ("GetConfigurations", "ContinuousMove", "Stop", "GotoPreset", "GetPresets",
                  "SetPreset", "RemovePreset")
STALE_HOST = "192.0.2.250"  # documentation range: nothing answers here

NS_ENV = "http://www.w3.org/2003/05/soap-envelope"
NS_TDS = "http://www.onvif.org/ver10/device/wsdl"
NS_TRT = "http://www.onvif.org/ver10/media/wsdl"
NS_TPTZ = "http://www.onvif.org/ver20/ptz/wsdl"
NS_TT = "http://www.onvif.org/ver10/schema"
NS_WSA = "http://schemas.xmlsoap.org/ws/2004/08/addressing"
PROFILES = (
    # token, name, encoding, width, height, fps, bitrate kbit/s, audio
    ("profile_main", "Main", "H264", 1920, 1080, 15, 2048, "AAC"),
    ("profile_sub", "Sub", "H264", 640, 360, 10, 256, None),
)


@dataclass
class Faults:
    mode: str = "ok"
    delay: float = 0.0
    session_limit: int = 1
    missing: frozenset[str] = field(default_factory=frozenset)
    onvif_missing: frozenset[str] = field(default_factory=frozenset)
    onvif_ptz: bool = True
    onvif_ptz_profiles: bool = True   # False: no profile carries a PTZ configuration
    onvif_zoom: bool = False   # PTZ configurations advertise a continuous zoom velocity space
    onvif_http_401: bool = False
    stale_uri: bool = False
    require_addressing: bool = False
    media_path: str = "/onvif/media_service"
    # Advertise each service at another service's address, as some firmware does:
    # Media at the PTZ path and PTZ at the device I/O path. Requests still route by path.
    shifted_addresses: bool = False
    # Read velocities as text, as some firmware does: a PanTilt element moves the camera
    # only when its `x` attribute directly follows the tag name. Otherwise the request
    # is acknowledged and the camera does not move (logged with zero speed).
    textual_velocity: bool = False
    # Operations for which the camera closes the connection without answering, as some
    # firmware does for PTZ operations it does not implement.
    onvif_dropped: frozenset[str] = field(default_factory=frozenset)
    # Operations answered with a SOAP fault that is neither "not authorized" nor "not supported".
    onvif_faulted: frozenset[str] = field(default_factory=frozenset)
    # Turn like a low-cost camera with fixed steps: each ContinuousMove is one step at any speed and
    # duration. One that arrives sooner than this after the last command, stops included, is answered
    # and not performed. A move with pan and tilt only pans. See `FakeCamera.steps`.
    step_busy: float | None = None
    tilt_slack: int = 0   # tilt steps that turn nothing after a change of direction

    def __post_init__(self) -> None:
        allowed = {"ok", "auth_failure", "slow", "offline", "session_limit", "missing"}
        if self.mode not in allowed:
            raise ValueError(f"unknown fault mode: {self.mode}")
        unknown = set(self.missing) - set(METHODS)
        if unknown:
            raise ValueError(f"unknown methods: {sorted(unknown)}")
        unknown_ops = set(self.onvif_missing) - set(ONVIF_OPERATIONS)
        if unknown_ops:
            raise ValueError(f"unknown ONVIF operations: {sorted(unknown_ops)}")


class _Handler(socketserver.StreamRequestHandler):
    server: "FakeCamera"

    def handle(self) -> None:  # one thread per connection
        camera = self.server
        with camera.lock:
            camera.connections += 1
        playing: str | None = None
        try:
            while True:
                request = self._read_request()
                if request is None:
                    return
                method, headers = request
                with camera.lock:
                    camera.requests += 1
                reply, playing = camera.respond(method, headers, playing)
                if camera.faults.delay and camera.faults.mode == "slow":
                    time.sleep(camera.faults.delay)
                self.wfile.write(reply)
                self.wfile.flush()
        except (ConnectionError, OSError):
            return
        finally:
            if playing is not None:
                camera.release(playing)

    def _read_request(self):
        line = self.rfile.readline(4096)
        if not line:
            return None
        parts = line.decode("ascii", "replace").strip().split()
        if len(parts) != 3 or not parts[2].startswith("RTSP/"):
            return None
        headers: dict[str, str] = {"_method": parts[0], "_url": parts[1]}
        while True:
            raw = self.rfile.readline(4096)
            if raw in (b"", b"\r\n", b"\n"):
                break
            name, _, value = raw.decode("ascii", "replace").partition(":")
            headers[name.strip().lower()] = value.strip()
        return parts[0], headers


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


class _OnvifHandler(http.server.BaseHTTPRequestHandler):
    server: "_OnvifServer"
    protocol_version = "HTTP/1.0"

    def log_message(self, *args) -> None:  # keep test output quiet
        return

    def do_POST(self) -> None:
        camera = self.server.camera
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(min(length, 1 << 20))
        if camera.faults.mode == "slow" and camera.faults.delay:
            time.sleep(camera.faults.delay)
        status, payload = camera.onvif_answer(self.path, body)
        if status is None:   # drop the connection without an answer
            self.close_connection = True
            return
        self.send_response(status)
        self.send_header("Content-Type", "application/soap+xml; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        if status == 401:
            self.send_header("WWW-Authenticate", 'Digest realm="fake-camera"')
        self.end_headers()
        try:
            self.wfile.write(payload)
        except OSError:
            pass


class _OnvifServer(http.server.ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, camera: "FakeCamera") -> None:
        self.camera = camera
        super().__init__(("127.0.0.1", 0), _OnvifHandler)


def _envelope(body: str) -> bytes:
    return (f'<?xml version="1.0" encoding="utf-8"?><s:Envelope xmlns:s="{NS_ENV}">'
            f'<s:Body>{body}</s:Body></s:Envelope>').encode()


def _fault(code: str, subcode: str, reason: str) -> bytes:
    return _envelope(
        f'<s:Fault><s:Code><s:Value>s:{code}</s:Value><s:Subcode><s:Value>{subcode}</s:Value>'
        f'</s:Subcode></s:Code><s:Reason><s:Text xml:lang="en">{reason}</s:Text></s:Reason></s:Fault>')


def _digest_ok(root: ET.Element, username: str, password: str) -> bool:
    token = next((e for e in root.iter() if _local(e.tag) == "UsernameToken"), None)
    if token is None:
        return False
    fields = {_local(e.tag): (e.text or "") for e in token}
    try:
        nonce = base64.b64decode(fields["Nonce"])
        expected = base64.b64encode(
            hashlib.sha1(nonce + fields["Created"].encode() + password.encode()).digest()).decode()
    except (KeyError, ValueError):
        return False
    return fields.get("Username") == username and fields.get("Password") == expected


def _profile_xml(profile, ptz: bool = True) -> str:
    token, name, encoding, width, height, fps, kbps, audio = profile
    audio_xml = (f'<tt:AudioEncoderConfiguration token="a_{token}"><tt:Name>A</tt:Name>'
                 f'<tt:Encoding>{audio}</tt:Encoding></tt:AudioEncoderConfiguration>') if audio else ""
    return (f'<trt:Profiles token="{token}" fixed="true"><tt:Name>{name}</tt:Name>'
            + _video_xml(profile) + audio_xml
            + ('<tt:PTZConfiguration token="ptz1"><tt:Name>PTZ</tt:Name></tt:PTZConfiguration>' if ptz else "")
            + '</trt:Profiles>')


def _video_xml(profile) -> str:
    token, name, encoding, width, height, fps, kbps, audio = profile
    return (f'<tt:VideoEncoderConfiguration token="v_{token}"><tt:Name>V{name}</tt:Name>'
            f'<tt:Encoding>{encoding}</tt:Encoding><tt:Resolution><tt:Width>{width}</tt:Width>'
            f'<tt:Height>{height}</tt:Height></tt:Resolution><tt:RateControl>'
            f'<tt:FrameRateLimit>{fps}</tt:FrameRateLimit><tt:BitrateLimit>{kbps}</tt:BitrateLimit>'
            f'</tt:RateControl></tt:VideoEncoderConfiguration>')


class _OnvifBehavior:
    """ONVIF answers, mixed into FakeCamera."""

    def onvif_answer(self, path: str, body: bytes):
        faults = self.faults
        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            return 400, _fault("Sender", "ter:InvalidArgVal", "malformed request")
        if faults.mode == "auth_failure":
            if faults.onvif_http_401:
                return 401, b""
            return 400, _fault("Sender", "ter:NotAuthorized", "Sender not authorized")
        if not _digest_ok(root, self.username, self.password):
            return 400, _fault("Sender", "ter:NotAuthorized", "Sender not authorized")
        op_element = next((e for e in next(e for e in root if _local(e.tag) == "Body")), None)
        operation = _local(op_element.tag) if op_element is not None else ""
        known = {"/onvif/device_service": {"GetServices", "GetCapabilities"},
                 faults.media_path: {"GetProfiles", "GetStreamUri", "GetVideoEncoderConfiguration",
                                      "GetVideoEncoderConfigurations"},
                 "/onvif/ptz_service": set(PTZ_OPERATIONS)}
        if operation not in known.get(path, set()):
            return 404, b""
        with self.lock:
            self.onvif_calls.append(operation)
        if operation in faults.onvif_dropped:
            return None, b""
        if operation in faults.onvif_faulted:
            return 200, _fault("Receiver", "ter:InvalidArgVal", "the preset store is full")
        if operation in faults.onvif_missing or (operation in PTZ_OPERATIONS and not faults.onvif_ptz):
            return 400, _fault("Receiver", "ter:ActionNotSupported", "Optional Action Not Implemented")
        host = STALE_HOST if faults.stale_uri else f"127.0.0.1:{self.onvif_port}"
        return 200, self._onvif_result(operation, op_element, root, host, body)

    def _onvif_result(self, operation: str, element, root, host: str, raw: bytes = b"") -> bytes:
        faults = self.faults
        children = {_local(e.tag): (e.text or "") for e in element}
        decl = (f'xmlns:tds="{NS_TDS}" xmlns:trt="{NS_TRT}" xmlns:tptz="{NS_TPTZ}" '
                f'xmlns:tt="{NS_TT}"')
        if operation == "GetServices":
            services = (f'<tds:Service><tds:Namespace>{NS_TRT}</tds:Namespace>'
                        f'<tds:XAddr>http://{host}{faults.media_path}</tds:XAddr></tds:Service>')
            if faults.onvif_ptz:
                services += (f'<tds:Service><tds:Namespace>{NS_TPTZ}</tds:Namespace>'
                             f'<tds:XAddr>http://{host}/onvif/ptz_service</tds:XAddr></tds:Service>')
            return _envelope(f'<tds:GetServicesResponse {decl}>{services}</tds:GetServicesResponse>')
        if operation == "GetCapabilities":
            media_xaddr, ptz_xaddr = faults.media_path, "/onvif/ptz_service"
            if faults.shifted_addresses:
                media_xaddr, ptz_xaddr = "/onvif/ptz_service", "/onvif/deviceio_service"
            ptz = (f'<tt:PTZ><tt:XAddr>http://{host}{ptz_xaddr}</tt:XAddr></tt:PTZ>'
                   if faults.onvif_ptz else "")
            return _envelope(
                f'<tds:GetCapabilitiesResponse {decl}><tds:Capabilities>'
                f'<tt:Media><tt:XAddr>http://{host}{media_xaddr}</tt:XAddr></tt:Media>{ptz}'
                f'</tds:Capabilities></tds:GetCapabilitiesResponse>')
        if operation == "GetProfiles":
            profiles = "".join(_profile_xml(p, faults.onvif_ptz_profiles) for p in PROFILES)
            return _envelope(f'<trt:GetProfilesResponse {decl}>{profiles}</trt:GetProfilesResponse>')
        if operation == "GetStreamUri":
            token = children.get("ProfileToken", "")
            if token not in {p[0] for p in PROFILES}:
                return _fault("Sender", "ter:InvalidArgVal", "no such profile")
            suffix = "stream1" if token == "profile_main" else "stream2"
            return _envelope(
                f'<trt:GetStreamUriResponse {decl}><trt:MediaUri>'
                f'<tt:Uri>rtsp://{host.split(":")[0]}:{self.port}/{suffix}</tt:Uri>'
                f'</trt:MediaUri></trt:GetStreamUriResponse>')
        if operation == "GetVideoEncoderConfigurations":
            configs = "".join(_video_xml(p).replace("tt:VideoEncoderConfiguration", "trt:Configurations")
                              for p in PROFILES)
            return _envelope(f'<trt:GetVideoEncoderConfigurationsResponse {decl}>{configs}'
                             f'</trt:GetVideoEncoderConfigurationsResponse>')
        if operation == "GetVideoEncoderConfiguration":
            wanted = children.get("ConfigurationToken", "")
            for p in PROFILES:
                if wanted == f"v_{p[0]}":
                    inner = _video_xml(p).replace("tt:VideoEncoderConfiguration", "trt:Configuration")
                    return _envelope(f'<trt:GetVideoEncoderConfigurationResponse {decl}>{inner}'
                                     f'</trt:GetVideoEncoderConfigurationResponse>')
            return _fault("Sender", "ter:InvalidArgVal", "no such configuration")
        if operation == "GetConfigurations":
            zoom = ('<tt:DefaultContinuousZoomVelocitySpace>http://www.onvif.org/ver10/tptz/ZoomSpaces/VelocityGenericSpace'
                    '</tt:DefaultContinuousZoomVelocitySpace>' if faults.onvif_zoom else "")
            return _envelope(f'<tptz:GetConfigurationsResponse {decl}><tptz:PTZConfiguration token="ptz1">'
                             f'<tt:Name>PTZ</tt:Name>{zoom}</tptz:PTZConfiguration></tptz:GetConfigurationsResponse>')
        if operation == "GetPresets":
            with self.lock:
                stored = list(self.presets.items())
            presets = "".join(f'<tptz:Preset token="{t}"><tt:Name>{escape(n)}</tt:Name></tptz:Preset>'
                              for t, n in stored)
            return _envelope(f'<tptz:GetPresetsResponse {decl}>{presets}</tptz:GetPresetsResponse>')
        if operation == "SetPreset":
            wanted = children.get("PresetToken", "")
            name = children.get("PresetName", "")
            with self.lock:
                token = wanted or str(max((int(t) for t in self.presets if t.isdigit()), default=0) + 1)
                self.presets[token] = name
                self.ptz_log.append(("SetPreset", children.get("ProfileToken", ""), name, wanted))
            return _envelope(f'<tptz:SetPresetResponse {decl}><tptz:PresetToken>{token}</tptz:PresetToken>'
                             f'</tptz:SetPresetResponse>')
        if operation == "RemovePreset":
            token = children.get("PresetToken", "")
            with self.lock:
                if token not in self.presets:
                    return _fault("Sender", "ter:InvalidArgVal", "no such preset")
                del self.presets[token]
                self.ptz_log.append(("RemovePreset", children.get("ProfileToken", ""), token))
            return _envelope(f'<tptz:RemovePresetResponse {decl}/>')
        if operation == "ContinuousMove":
            if faults.require_addressing and not any(_local(e.tag) == "Action" for e in root.iter()):
                return _fault("Sender", "ter:InvalidArgVal", "WS-Addressing required")
            velocity = next((e for e in element.iter() if _local(e.tag) == "PanTilt"), None)
            x = float(velocity.get("x", "0")) if velocity is not None else 0.0
            y = float(velocity.get("y", "0")) if velocity is not None else 0.0
            if faults.textual_velocity and not re.search(rb"<(\w+:)?PanTilt x=", raw):
                x = y = 0.0
            zoom = next((e for e in element.iter() if _local(e.tag) == "Zoom"), None)
            z = float(zoom.get("x", "0")) if zoom is not None else 0.0
            timeout = next((e.text for e in element if _local(e.tag) == "Timeout"), None)
            with self.lock:
                self.ptz_log.append(("ContinuousMove", children.get("ProfileToken", ""), x, y, z, timeout))
                self._turn(x, y)
            return _envelope(f'<tptz:ContinuousMoveResponse {decl}/>')
        if operation == "Stop":
            with self.lock:
                self.ptz_log.append(("Stop", children.get("ProfileToken", "")))
            return _envelope(f'<tptz:StopResponse {decl}/>')
        with self.lock:  # GotoPreset
            self.ptz_log.append(("GotoPreset", children.get("ProfileToken", ""), children.get("PresetToken", "")))
        return _envelope(f'<tptz:GotoPresetResponse {decl}/>')



class FakeCamera(_OnvifBehavior, socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def _turn(self, x: float, y: float) -> None:
        """What a ContinuousMove does to a camera with fixed steps. Called with the lock held."""
        if self.faults.step_busy is None:
            return
        now = time.monotonic()
        busy, self._command_at = now - self._command_at < self.faults.step_busy, now
        if busy:
            self.ignored += 1
        elif x:
            self.steps[0] += 1 if x > 0 else -1
        elif y:
            direction = 1 if y > 0 else -1
            if direction != self._tilt[0]:
                self._tilt = [direction, self.faults.tilt_slack]
            if self._tilt[1]:
                self._tilt[1] -= 1
            else:
                self.steps[1] += direction

    def __init__(self, faults: Faults | None = None, username: str = "admin",
                 password: str = "secret") -> None:
        self.faults = faults or Faults()
        self.username = username
        self.password = password
        self.lock = threading.Lock()
        self.connections = 0
        self.requests = 0
        self.onvif_calls: list[str] = []
        self.ptz_log: list[tuple] = []
        self.steps = [0, 0]                # pan and tilt steps performed, with `step_busy`
        self.ignored = 0                   # commands that came while the camera was busy
        self._command_at = -1e9
        self._tilt = [-1, 0]               # last tilt direction and the slack left in it
        self.presets: dict[str, str] = {"1": "Preset 1", "2": "Preset 2", "3": "Preset 3"}
        self._onvif: _OnvifServer | None = None
        self._sessions: dict[str, int] = {}
        self._next_session = 1
        super().__init__(("127.0.0.1", 0), _Handler)
        self._closed = False
        self.onvif_port = 0
        if self.faults.mode == "offline":
            self.server_close()
            self._closed = True
            # The ONVIF port is reserved and released so the number is a refused port.
            probe = socket.socket()
            probe.bind(("127.0.0.1", 0))
            self.onvif_port = probe.getsockname()[1]
            probe.close()
        else:
            self._thread = threading.Thread(target=self.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            self._thread.start()
            self._onvif = _OnvifServer(self)
            self.onvif_port = self._onvif.server_address[1]
            self._onvif_thread = threading.Thread(target=self._onvif.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            self._onvif_thread.start()

    @property
    def port(self) -> int:
        return self.server_address[1]

    @property
    def url(self) -> str:
        return f"rtsp://127.0.0.1:{self.port}/stream1"

    @property
    def active_sessions(self) -> int:
        with self.lock:
            return len(self._sessions)

    @property
    def onvif_address(self) -> str:
        return f"127.0.0.1:{self.onvif_port}"

    def close(self) -> None:
        if not self._closed:
            self.shutdown()
            self.server_close()
            self._closed = True
        if self._onvif is not None:
            self._onvif.shutdown()
            self._onvif.server_close()
            self._onvif = None

    def release(self, session: str) -> None:
        with self.lock:
            self._sessions.pop(session, None)

    def respond(self, method: str, headers: dict[str, str], playing: str | None):
        cseq = headers.get("cseq", "0")
        mode = self.faults.mode
        if method not in METHODS:
            return self._status(cseq, 400, "Bad Request"), playing
        if method in self.faults.missing:
            return self._status(cseq, 501, "Not Implemented"), playing
        if mode == "auth_failure":
            return (
                self._status(cseq, 401, "Unauthorized",
                             extra='WWW-Authenticate: Basic realm="fake-camera"\r\n'),
                playing,
            )
        if method == "DESCRIBE":
            body = SDP.encode()
            return (
                self._status(cseq, 200, "OK",
                             extra=f"Content-Type: application/sdp\r\nContent-Length: {len(body)}\r\n",
                             body=body),
                playing,
            )
        if method == "OPTIONS":
            return self._status(cseq, 200, "OK", extra="Public: " + ", ".join(METHODS) + "\r\n"), playing
        if method == "SETUP":
            session = playing or self._new_session()
            return (
                self._status(cseq, 200, "OK",
                             extra=f"Session: {session};timeout=60\r\nTransport: RTP/AVP;unicast\r\n"),
                session,
            )
        if method == "PLAY":
            session = headers.get("session", "").split(";")[0] or playing or self._new_session()
            if mode == "session_limit":
                with self.lock:
                    if session not in self._sessions and len(self._sessions) >= self.faults.session_limit:
                        return self._status(cseq, 453, "Not Enough Bandwidth"), playing
                    self._sessions[session] = 1
            else:
                with self.lock:
                    self._sessions[session] = 1
            return self._status(cseq, 200, "OK", extra=f"Session: {session}\r\n"), session
        if method == "TEARDOWN":
            session = headers.get("session", "").split(";")[0] or playing
            if session:
                self.release(session)
            return self._status(cseq, 200, "OK"), None
        # GET_PARAMETER: a keep-alive that every camera answers.
        return self._status(cseq, 200, "OK"), playing

    def _new_session(self) -> str:
        with self.lock:
            value = f"{self._next_session:08X}"
            self._next_session += 1
        return value

    @staticmethod
    def _status(cseq: str, code: int, reason: str, extra: str = "", body: bytes = b"") -> bytes:
        head = f"RTSP/1.0 {code} {reason}\r\nCSeq: {cseq}\r\n{extra}\r\n"
        return head.encode("ascii") + body


def probe_port(port: int, timeout: float = 1.0) -> bool:
    """True when something accepts TCP connections on 127.0.0.1:port."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=timeout):
            return True
    except OSError:
        return False
