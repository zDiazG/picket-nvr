"""One short question to a camera before its stream is opened.

A camera's RTSP service can hang: the port still accepts connections and nothing answers. The
restreamer opens a new connection every few seconds while it waits and leaves the unanswered ones
open for minutes, so it can hold more than 20 connections on a camera that serves only a few
sessions. This check opens one connection, sends OPTIONS and always closes it.
"""

from __future__ import annotations

import socket
import time

TIMEOUT_S = 6.0


def answers(host: str, port: int, path: str = "/", timeout: float = TIMEOUT_S) -> bool:
    """True when the RTSP service gives any answer in time. No login is sent: a refusal is an answer."""
    host = host.strip("[]")
    target = f"[{host}]" if ":" in host else host
    request = f"OPTIONS rtsp://{target}:{port}{path} RTSP/1.0\r\nCSeq: 1\r\nUser-Agent: picket\r\n\r\n"
    deadline = time.monotonic() + timeout
    try:
        with socket.create_connection((host, port), timeout) as connection:
            connection.sendall(request.encode("ascii"))
            received = b""
            while len(received) < 7:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                connection.settimeout(left)
                data = connection.recv(256)
                if not data:
                    return False
                received += data
            return received.startswith(b"RTSP/1.")
    except (OSError, ValueError):
        return False
