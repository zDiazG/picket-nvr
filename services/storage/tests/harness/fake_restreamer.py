"""A tiny stand-in for the restreamer binary.

make() writes an executable script that records how it was started (its arguments and
the configuration file it was given) into a record directory, then behaves as asked:
crash with a status after a delay, optionally printing a line that contains the camera
URL on stderr, or run until it is signalled.

When the configuration names ``unix_listen``, the fake also serves the part of go2rtc's
control API that the node uses, on that socket:

  GET    /api/streams                 the stream names as JSON
  PUT    /api/streams?name=&src=      records the call, keeps the stream
  DELETE /api/streams?src=<name>      records the call, drops the stream
  GET    /api/stream.mp4?src=<name>   the bytes of ``record/stream-<name>.mp4`` as chunked
                                      video/mp4, then the end (or, when ``record/hold`` exists,
                                      an open connection until the client leaves); when
                                      ``record/pace`` exists, one fragment per second, as a
                                      camera with one keyframe per second sends them; a name with
                                      ``record/stall-<name>`` sends headers and then nothing;
                                      an unknown name is 404

Every API call is appended to ``record/api.jsonl`` as one JSON line (method, name, src).
"""

from __future__ import annotations

import stat
import sys
from pathlib import Path

SCRIPT = '''#!__PYTHON__
import json, os, re, signal, socketserver, sys, threading, time
from http.server import BaseHTTPRequestHandler
from urllib.parse import parse_qs, urlsplit
record = __RECORD__
args = sys.argv[1:]
config = open(args[args.index("-config") + 1]).read() if "-config" in args else ""
count = len([n for n in os.listdir(record) if n.startswith("start-")])
start_path = os.path.join(record, "start-%d.json" % count)
start_tmp = start_path + ".tmp"
with open(start_tmp, "w") as handle:
    json.dump({"argv": sys.argv, "args": args, "config": config,
               "mode": oct(os.stat(args[args.index("-config") + 1]).st_mode & 0o777)}, handle)
os.replace(start_tmp, start_path)
if count < __CRASHES__:
    if __LEAK__:
        sys.stderr.write("dial " + [l for l in config.splitlines() if "rtsp://" in l][-1] + "\\n")
        sys.stderr.flush()
    time.sleep(__DELAY__)
    sys.exit(3)

streams = {}
for line in config.splitlines():
    m = re.match(r"^  ([A-Za-z0-9_-]+): (.*)$", line)
    if m and m.group(2)[:1] in ('"', '['):
        streams[m.group(1)] = json.loads(m.group(2))

def note(**fields):
    with open(os.path.join(record, "api.jsonl"), "a") as out:
        out.write(json.dumps(fields) + "\\n")

class Api(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a): pass
    def reply(self, status, body=b"", kind="application/json"):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if url.path == "/api/streams":
            self.reply(200, json.dumps({n: {"producers": [{"url": "rtsp://***@x"}]} for n in streams}).encode())
        elif url.path == "/api/stream.mp4":
            name = query.get("src", [""])[0]
            path = os.path.join(record, "stream-%s.mp4" % name)
            if name not in streams or not os.path.exists(path):
                return self.reply(404, b"{}")
            note(method="GET", name=name)
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                if os.path.exists(os.path.join(record, "stall-%s" % name)):
                    time.sleep(60)
                    return
                data = open(path, "rb").read()
                if os.path.exists(os.path.join(record, "pace")):
                    at = sent = 0
                    while at + 8 <= len(data):
                        size = int.from_bytes(data[at:at + 4], "big")
                        if data[at + 4:at + 8] == b"moof":
                            time.sleep(1 if sent else 0)
                            sent += 1
                        self.wfile.write(b"%x\\r\\n" % size + data[at:at + size] + b"\\r\\n")
                        self.wfile.flush()
                        at += size
                    data = b""
                for i in range(0, len(data), 8192):
                    piece = data[i:i + 8192]
                    self.wfile.write(b"%x\\r\\n" % len(piece) + piece + b"\\r\\n")
                    self.wfile.flush()
                    time.sleep(0.01)
                if os.path.exists(os.path.join(record, "hold")):
                    while not os.path.exists(os.path.join(record, "release")):
                        time.sleep(0.1)
                        self.wfile.write(b"1\\r\\n\\x00\\r\\n")
                        self.wfile.flush()
                self.wfile.write(b"0\\r\\n\\r\\n")
            except OSError:
                note(method="GONE", name=name)
            self.close_connection = True
        else:
            self.reply(404, b"{}")
    def do_PUT(self):
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        name, sources = query.get("name", [""])[0], query.get("src", [])
        if url.path != "/api/streams" or not name or not sources:
            return self.reply(400, b"{}")
        src = sources[0] if len(sources) == 1 else sources
        streams[name] = src
        note(method="PUT", name=name, src=src)
        self.reply(200)
    def do_DELETE(self):
        url = urlsplit(self.path)
        name = parse_qs(url.query).get("src", [""])[0]
        streams.pop(name, None)
        note(method="DELETE", name=name)
        self.reply(200)

class Server(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True

sock = re.search(r'^  unix_listen: (".*")$', config, re.M)
if sock:
    server = Server(json.loads(sock.group(1)), Api)
    threading.Thread(target=server.serve_forever, daemon=True).start()
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
time.sleep(600)
'''


def make(directory: Path, record: Path, crashes: int = 0, delay: float = 0.1, leak: bool = False) -> Path:
    record.mkdir(parents=True, exist_ok=True)
    path = directory / "fake-go2rtc"
    path.write_text(SCRIPT.replace("__PYTHON__", sys.executable).replace("__RECORD__", repr(str(record)))
                    .replace("__CRASHES__", str(crashes)).replace("__DELAY__", str(delay))
                    .replace("__LEAK__", str(bool(leak))))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path
