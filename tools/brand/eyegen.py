"""Picket eye icons: geometry, a pseudo-random behaviour timeline, and SVG output.

The eye is drawn in local coordinates centred on (0, 0) and placed with a transform.
Three shapes move: the lid (a filled outer outline), the sclera (also the iris clip,
through <use>), and the iris group. All three animate on one SMIL timeline, so the file
animates by itself in <img>, <object>, inline SVG and in browsers that animate SVG
favicons. Scripts are not used: they never run in <img> or favicon contexts.

The moving parts carry data-part ("eye" on the placed group, with the lid thickness in
data-thickness, then "lid", "sclera", "iris" and "pupil"), so the web interface can inline an
icon, drop its SMIL and drive the same parts from a script.

Randomness: the timeline is generated here from a seed. It is long (20 to 30 minutes), so
the loop is not noticeable. Each icon gets its own seed.
"""
from __future__ import annotations

import math
import random
from dataclasses import dataclass

W = 80.0          # half width of the opening (corner to centre)
TOP = 84.0        # top control height when fully open (peak about 0.75 of this)
BOT = 76.0        # bottom control height when fully open
YC = 6.0          # line where the lids meet when closed
KX = 0.62         # control point x as a share of W (larger is rounder)
DX_MAX = 32.0     # iris travel
DY_MAX = 20.0


def clamp(v, lo, hi):
    return max(lo, min(hi, v))


@dataclass(frozen=True)
class State:
    dx: float = 0.0
    dy: float = 0.0
    ot: float = 1.0   # top lid openness, 0 closed, 1 open
    ob: float = 1.0   # bottom lid openness
    pr: float = 1.0   # pupil size, 1 normal, below 1 focused, above 1 dilated


REST = State()


def _shape(ct, cb, left, right):
    kx = KX * W
    return (f"M{-left:.0f} 0C{-kx:.0f} {ct:.0f} {kx:.0f} {ct:.0f} {right:.0f} 0"
            f"C{kx:.0f} {cb:.0f} {-kx:.0f} {cb:.0f} {-left:.0f} 0Z")


def paths(s: State, t: float):
    """Return (lid outer path, sclera path) for a state and base lid thickness t."""
    ct = YC * (1 - s.ot) - TOP * s.ot
    cb = YC * (1 - s.ob) + BOT * s.ob
    sclera = _shape(ct, cb, W, W)
    fy = clamp(s.dy / DY_MAX, -1, 1)
    fx = clamp(s.dx / DX_MAX, -1, 1)
    squint = 1 + 0.35 * (1 - min(s.ot, s.ob))          # skin bunches as the eye narrows
    tt = t * squint * (1 - 0.5 * max(0, -fy) + 0.3 * max(0, fy))
    tb = t * squint * (1 - 0.5 * max(0, fy) + 0.3 * max(0, -fy))
    tl = t * (1 - 0.5 * max(0, -fx) + 0.25 * max(0, fx))
    tr = t * (1 - 0.5 * max(0, fx) + 0.25 * max(0, -fx))
    lid = _shape(ct - tt / 0.75, cb + tb / 0.75, W + 1.25 * tl, W + 1.25 * tr)
    return lid, sclera


# ---------------------------------------------------------------- timeline
@dataclass
class Frame:
    t: float
    s: State
    spline: str = "0.45 0 0.55 1"


class Timeline:
    def __init__(self, seed, total, cooldown, demo=False):
        self.r = random.Random(seed)
        self.total = total
        self.cool = cooldown          # (low, high, mode) in seconds
        self.frames = [Frame(0.0, REST)]
        self.demo = demo

    @property
    def now(self):
        return self.frames[-1].t

    @property
    def cur(self):
        return self.frames[-1].s

    def to(self, dur, s, spline="0.45 0 0.55 1"):
        self.frames.append(Frame(self.now + dur, s, spline))

    def hold(self, dur):
        self.to(dur, self.cur, "0 0 1 1")

    def blink(self, double=False):
        base = self.cur
        shut = State(base.dx, base.dy, 0.0, 0.0, base.pr)
        for i in range(2 if double else 1):
            self.to(0.07, shut, "0.5 0 1 1")
            self.hold(0.03)
            self.to(0.11, base, "0 0 0.4 1")
            if double and i == 0:
                self.hold(0.12)

    def maybe_blink(self, p):
        if self.r.random() < p:
            self.blink(double=self.r.random() < 0.15)

    def pupil(self, during=False):
        r = self.r
        size = r.uniform(1.3, 1.55) if r.random() < 0.5 else r.uniform(0.58, 0.75)
        dur = r.uniform(0.35, 0.9)
        b = self.cur
        self.to(dur, State(b.dx, b.dy, b.ot, b.ob, size), "0.12 0.7 0.35 1")
        self.hold(r.uniform(0.8, 3.0) if not during else r.uniform(0.3, 1.0))
        if not during:
            self.to(r.uniform(0.6, 1.4), State(b.dx, b.dy, b.ot, b.ob, 1.0), "0.2 0.5 0.4 1")

    def glance(self):
        r = self.r
        slow = r.random() < 0.2                       # the current speed is the slowest one
        move = r.uniform(1.1, 1.65) if slow else r.uniform(0.16, 0.5)
        hold = r.uniform(1.4, 2.75) if slow else r.uniform(0.35, 1.3)
        kind = r.choices(["h", "v", "d"], [0.5, 0.25, 0.25])[0]
        sx = r.choice([-1, 1])
        sy = r.choice([-1, 1])
        mag = r.uniform(0.7, 1.0)
        if kind == "h":
            dx, dy = sx * DX_MAX * mag, r.uniform(-4, 4)
        elif kind == "v":
            dx, dy = r.uniform(-6, 6), sy * DY_MAX * mag
        else:
            dx, dy = sx * DX_MAX * mag * 0.8, sy * DY_MAX * mag * 0.85
        o = r.uniform(0.66, 0.78) if r.random() < 0.25 else 1.0
        self.maybe_blink(0.18)
        self.to(move, State(dx, dy, o, min(1.0, o + 0.08)))
        if r.random() < 0.06:                        # rare: pupil reacts at the target
            self.pupil(during=True)
        self.hold(hold)
        if r.random() < 0.25:                        # look to the other side
            self.maybe_blink(0.25)
            dx2 = -dx if kind != "v" else dx
            dy2 = dy if kind != "v" else -dy
            self.to(move * r.uniform(0.8, 1.2), State(dx2, dy2, self.cur.ot, self.cur.ob, self.cur.pr))
            self.hold(hold * r.uniform(0.6, 1.0))
        self.to(move * r.uniform(0.8, 1.1), REST)
        self.maybe_blink(0.18)

    def build(self):
        r = self.r
        lo, hi, mode = self.cool
        self.had_pupil = False
        self.force_pupil_at = r.uniform(0.3, 0.7) * self.total
        while True:
            gap = r.triangular(lo, hi, mode)
            if self.now + gap + 8 > self.total:
                break
            self.hold(gap)
            pick = r.random()
            if not self.had_pupil and self.now > self.force_pupil_at:
                pick = 0.0
            if pick < 0.035:                         # rarest action, longest rest after it
                self.pupil()
                self.had_pupil = True
                self.hold(r.uniform(mode, hi))
            elif pick < 0.76:
                self.glance()
            elif pick < 0.94:
                self.blink()
            else:
                self.blink(double=True)
                self.hold(r.uniform(lo, mode))       # the rare double blink gets a longer rest
        self.hold(max(0.5, self.total - self.now))
        return self.frames


# ---------------------------------------------------------------- SVG
RAYS = 16


def iris_svg(p, pupil_anim="", pr=1.0):
    rays = []
    for i in range(RAYS):
        a = 2 * math.pi * i / RAYS
        rays.append(f'<line x1="{25*math.cos(a):.1f}" y1="{25*math.sin(a):.1f}" '
                    f'x2="{40*math.cos(a):.1f}" y2="{40*math.sin(a):.1f}"/>')
    return (f'<circle r="44" fill="{p["iris"]}"/>'
            f'<g stroke="{p["rays"]}" stroke-width="4" stroke-linecap="round">{"".join(rays)}</g>'
            f'<circle data-part="pupil" r="{19*pr:.1f}" fill="{p["pupil"]}">{pupil_anim}</circle>'
            f'<circle cx="-12" cy="-12" r="6.5" fill="#fff" fill-opacity=".92"/>')


def edge(p):
    if not p.get("lid_edge"):
        return ""
    return f' stroke="{p["lid_edge"]}" stroke-opacity=".85" stroke-width="2.2" stroke-linejoin="round"'


def eye_svg(uid, p, frames, t, transform, total):
    """The eye, its SMIL animations, and the clip that keeps the iris inside the sclera."""
    lids, scleras, moves = [], [], []
    for f in frames:
        lid, sc = paths(f.s, t)
        lids.append(lid)
        scleras.append(sc)
        moves.append(f"{f.s.dx:.1f} {f.s.dy:.1f}")
    times = ";".join(f"{f.t/total:.6f}".rstrip("0").rstrip(".") or "0" for f in frames)
    splines = ";".join(f.spline for f in frames[1:])
    common = f'dur="{total:.0f}s" repeatCount="indefinite" calcMode="spline" keyTimes="{times}" keySplines="{splines}"'
    lid0, sc0 = paths(REST, t)
    anim = len(frames) > 1
    a_lid = f'<animate attributeName="d" {common} values="{";".join(lids)}"/>' if anim else ""
    a_sc = f'<animate attributeName="d" {common} values="{";".join(scleras)}"/>' if anim else ""
    a_pupil = (f'<animate attributeName="r" {common} values="{";".join(f"{19*f.s.pr:.1f}" for f in frames)}"/>'
               if anim and any(f.s.pr != 1.0 for f in frames) else "")
    a_iris = (f'<animateTransform attributeName="transform" type="translate" {common} '
              f'values="{";".join(moves)}"/>') if anim else ""
    return (f'<g transform="{transform}"{part_eye(t)}>'
            f'<path data-part="lid" d="{lid0}" fill="{p["lid"]}"{edge(p)}>{a_lid}</path>'
            f'<path data-part="sclera" id="sc{uid}" d="{sc0}" fill="{p["sclera"]}">{a_sc}</path>'
            f'<clipPath id="ec{uid}"><use href="#sc{uid}"/></clipPath>'
            f'<g clip-path="url(#ec{uid})"><g data-part="iris">{iris_svg(p, a_pupil)}{a_iris}</g></g>'
            f'</g>')


def part_eye(t):
    return f' data-part="eye" data-thickness="{t:g}"'


def static_eye_svg(uid, p, s, t, transform):
    lid, sc = paths(s, t)
    return (f'<g transform="{transform}"{part_eye(t)}><path data-part="lid" d="{lid}" fill="{p["lid"]}"{edge(p)}/>'
            f'<path data-part="sclera" id="sc{uid}" d="{sc}" fill="{p["sclera"]}"/>'
            f'<clipPath id="ec{uid}"><use href="#sc{uid}"/></clipPath>'
            f'<g clip-path="url(#ec{uid})"><g data-part="iris" transform="translate({s.dx:.1f} {s.dy:.1f})">'
            f'{iris_svg(p, pr=s.pr)}</g></g></g>')
