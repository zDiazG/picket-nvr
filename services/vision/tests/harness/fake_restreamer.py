"""A tiny stand-in for the restreamer binary.

make() writes an executable script that records how it was started (its arguments and
the configuration file it was given) into a record directory, then behaves as asked:
crash with a status after a delay, optionally printing a line that contains the camera
URL on stderr, or run until it is signalled.
"""

from __future__ import annotations

import stat
import sys
from pathlib import Path

SCRIPT = '''#!{python}
import json, os, signal, sys, time
record = {record!r}
args = sys.argv[1:]
config = open(args[args.index("-config") + 1]).read() if "-config" in args else ""
count = len([n for n in os.listdir(record) if n.startswith("start-")])
with open(os.path.join(record, "start-%d.json" % count), "w") as handle:
    json.dump({{"argv": sys.argv, "args": args, "config": config,
               "mode": oct(os.stat(args[args.index("-config") + 1]).st_mode & 0o777)}}, handle)
if count < {crashes}:
    if {leak}:
        sys.stderr.write("dial " + [l for l in config.splitlines() if "rtsp://" in l][-1] + "\\n")
        sys.stderr.flush()
    time.sleep({delay})
    sys.exit(3)
signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
time.sleep(600)
'''


def make(directory: Path, record: Path, crashes: int = 0, delay: float = 0.1, leak: bool = False) -> Path:
    record.mkdir(parents=True, exist_ok=True)
    path = directory / "fake-go2rtc"
    path.write_text(SCRIPT.format(python=sys.executable, record=str(record), crashes=crashes,
                                  delay=delay, leak=leak))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path
