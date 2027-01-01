"""A stand-in for the ffmpeg executable, to drive the capture supervisor.

make() writes a script that records each start into a record directory, then behaves per
start according to ``plan``, a list of (mode, frames): ``run`` keeps producing frames,
``stall`` produces ``frames`` frames and then stays alive and silent, ``crash`` produces
``frames`` frames and exits with status 5. The last entry repeats. It prints FFmpeg-style
progress lines on stderr while it produces and ends on SIGINT.
"""

from __future__ import annotations

import stat
import sys
from pathlib import Path

SCRIPT = '''#!{python}
import json, os, signal, sys, time
record, plan, size, rate = {record!r}, {plan!r}, {size}, {rate}
count = len([n for n in os.listdir(record) if n.startswith("start-")])
with open(os.path.join(record, "start-%d.json" % count), "w") as handle:
    json.dump({{"argv": sys.argv[1:]}}, handle)
mode, frames = plan[min(count, len(plan) - 1)]
signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
sent, ticks = 0, 0
while True:
    if mode != "run" and sent >= frames:
        if mode == "crash":
            sys.stderr.write("simulated failure\\n"); sys.stderr.flush(); sys.exit(5)
        time.sleep(600)
    sys.stdout.buffer.write(bytes([sent % 251]) * size); sys.stdout.buffer.flush()
    sent += 1; ticks += 1
    sys.stderr.write("out_time_us=%d\\nprogress=continue\\n" % (ticks * 1000)); sys.stderr.flush()
    time.sleep(1.0 / rate)
'''


def make(directory: Path, record: Path, plan: list[tuple[str, int]], size: int, rate: float = 20.0) -> Path:
    record.mkdir(parents=True, exist_ok=True)
    path = directory / "fake-ffmpeg"
    path.write_text(SCRIPT.format(python=sys.executable, record=str(record), plan=plan, size=size, rate=rate))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path
