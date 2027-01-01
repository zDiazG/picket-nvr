"""A live RTSP source for tests: real H.264 over RTSP with interleaved TCP transport.

FFmpeg encodes a synthetic stream at real-time speed and sends RTP to a loopback UDP
socket owned by this module. A small RTSP server (standard library) answers OPTIONS,
DESCRIBE, SETUP, PLAY and TEARDOWN and relays those packets to whoever is playing, so a
client sees a live source it can join and leave at any moment, which is what a camera or
the restreamer looks like to the recorder. FFmpeg's own RTSP listen mode only accepts a
publisher, so it cannot play this role.

Bound to 127.0.0.1 on a random port, one keyframe per second. Video only, or with ``audio`` an AAC
tone beside it as a second track, the way the restreamer's joined stream looks.
"""

from __future__ import annotations

import re
import socket
import subprocess
import tempfile
import threading
from pathlib import Path


class LiveRtspSource:
    def __init__(self, fps: int = 10, fan_out: bool = False, audio: bool = False) -> None:
        self.fps = fps
        self.audio = audio
        # fan_out: every playing client gets each packet, as with the restreamer. Off, the
        # latest client replaces the previous one.
        self.fan_out = fan_out
        self._extra: set[socket.socket] = set()
        self._tmp = tempfile.TemporaryDirectory()
        self._udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp.bind(("127.0.0.1", 0))
        self._udp.settimeout(0.2)
        self._udp_audio = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._udp_audio.bind(("127.0.0.1", 0))
        self._udp_audio.settimeout(0.2)
        self._tcp = socket.socket()
        self._tcp.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._tcp.bind(("127.0.0.1", 0))
        self._tcp.listen(4)
        self._tcp.settimeout(0.2)
        self.port = self._tcp.getsockname()[1]
        self._closing = threading.Event()
        self._sink: socket.socket | None = None
        self._sink_lock = threading.Lock()
        self._threads: list[threading.Thread] = []
        self.sessions = 0
        self.ffmpeg: subprocess.Popen | None = None
        self.sdp = ""

    @property
    def url(self) -> str:
        return f"rtsp://127.0.0.1:{self.port}/live"

    def start(self) -> "LiveRtspSource":
        sdp_file = Path(self._tmp.name) / "stream.sdp"
        command = [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-re",
            "-f", "lavfi", "-i", f"testsrc=size=320x240:rate={self.fps}",
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p",
            "-g", str(self.fps), "-x264-params", "repeat-headers=1",
            "-f", "rtp", "-sdp_file", str(sdp_file), f"rtp://127.0.0.1:{self._udp.getsockname()[1]}",
        ]
        if self.audio:
            at = command.index("-c:v")
            command[at:at] = ["-re", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-map", "0:v"]
            command += ["-map", "1:a", "-c:a", "aac", "-b:a", "48k", "-ac", "1", "-f", "rtp",
                        "-sdp_file", str(sdp_file), f"rtp://127.0.0.1:{self._udp_audio.getsockname()[1]}"]
        self.ffmpeg = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
        for _ in range(100):
            if sdp_file.exists() and ("m=audio" if self.audio else "m=video") in sdp_file.read_text():
                break
            threading.Event().wait(0.1)
        text = sdp_file.read_text()
        # The muxer writes no control attribute; the client needs one to set the track up.
        text = re.sub(r"(m=video [^\n]*)", r"\1\na=control:streamid=0", text.replace("\r\n", "\n"))
        text = re.sub(r"(m=audio [^\n]*)", r"\1\na=control:streamid=1", text).replace("\n", "\r\n")
        self.sdp = text
        for target, args in ((self._relay, (self._udp, 0)), (self._relay, (self._udp_audio, 2)), (self._accept, ())):
            thread = threading.Thread(target=target, args=args, daemon=True)
            thread.start()
            self._threads.append(thread)
        return self

    def close(self) -> None:
        self._closing.set()
        if self.ffmpeg is not None:
            self.ffmpeg.terminate()
            try:
                self.ffmpeg.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.ffmpeg.kill()
                self.ffmpeg.wait()
        for thread in self._threads:
            thread.join(timeout=5)
        self._tcp.close()
        self._udp.close()
        self._udp_audio.close()
        self._tmp.cleanup()

    # -- internals ------------------------------------------------------------------------

    def _relay(self, source: socket.socket, channel: int) -> None:
        lead = b"$" + bytes([channel])
        while not self._closing.is_set():
            try:
                packet = source.recv(65536)
            except socket.timeout:
                continue
            except OSError:
                return
            with self._sink_lock:
                for extra in list(self._extra):
                    try:
                        extra.sendall(lead + len(packet).to_bytes(2, "big") + packet)
                    except OSError:
                        self._extra.discard(extra)
                sink = self._sink
                if sink is None:
                    continue
                try:
                    sink.sendall(lead + len(packet).to_bytes(2, "big") + packet)
                except OSError:
                    self._sink = None

    def _accept(self) -> None:
        while not self._closing.is_set():
            try:
                conn, _ = self._tcp.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            thread = threading.Thread(target=self._serve, args=(conn,), daemon=True)
            thread.start()
            self._threads.append(thread)

    def _serve(self, conn: socket.socket) -> None:
        conn.settimeout(0.5)
        buffer = b""
        try:
            while not self._closing.is_set():
                try:
                    data = conn.recv(4096)
                except socket.timeout:
                    continue
                if not data:
                    return
                buffer += data
                while b"\r\n\r\n" in buffer:
                    head, buffer = buffer.split(b"\r\n\r\n", 1)
                    if head.startswith(b"$"):
                        continue
                    self._reply(conn, head.decode("latin-1"))
        except OSError:
            pass
        finally:
            with self._sink_lock:
                if self._sink is conn:
                    self._sink = None
                self._extra.discard(conn)
            conn.close()

    def _reply(self, conn: socket.socket, head: str) -> None:
        lines = head.split("\r\n")
        method = lines[0].split(" ")[0]
        headers = {k.lower(): v.strip() for k, v in (l.split(":", 1) for l in lines[1:] if ":" in l)}
        cseq = headers.get("cseq", "0")
        extra, body = "", b""
        if method == "OPTIONS":
            extra = "Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN\r\n"
        elif method == "DESCRIBE":
            body = self.sdp.encode()
            extra = f"Content-Type: application/sdp\r\nContent-Base: {self.url}/\r\nContent-Length: {len(body)}\r\n"
        elif method == "SETUP":
            pair = "2-3" if lines[0].split(" ")[1].endswith("streamid=1") else "0-1"
            extra = f"Session: 1\r\nTransport: RTP/AVP/TCP;unicast;interleaved={pair}\r\n"
        elif method == "PLAY":
            extra = "Session: 1\r\nRange: npt=0.000-\r\n"
            self.sessions += 1
        elif method == "TEARDOWN":
            extra = "Session: 1\r\n"
        response = f"RTSP/1.0 200 OK\r\nCSeq: {cseq}\r\n{extra}\r\n".encode() + body
        conn.sendall(response)
        if method == "PLAY":
            with self._sink_lock:
                if self.fan_out and self._sink is not None and self._sink is not conn:
                    self._extra.add(self._sink)
                self._sink = conn
