"""Build the Picket icon set into apps/web/public/brand/<group>/.

Run from the repository root: python3 -I tools/brand/build.py
Each favicon also gets <name>-static.svg: the eye at rest, without SMIL, for browsers whose
viewer turned brand animation off.
Optional: --preview DIR also writes short-cooldown demo copies and still eye states there.
"""
from __future__ import annotations

import os
import sys
import xml.etree.ElementTree as ET

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import eyegen as E  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OUT = os.path.join(ROOT, "apps", "web", "public", "brand")
PREVIEW = sys.argv[sys.argv.index("--preview") + 1] if "--preview" in sys.argv else None

BLUE = dict(bg0="#090d2e", bg1="#14185a", handles="#a5b4fc", inner="#0d1240", lines="#ffffff",
            lines_op=".6", ring0="#ffffff", ring1="#a5b4fc", ring2="#a5b4fc",
            lid="#0b0b12", sclera="#ffffff", iris="#2563eb", rays="#bae6fd", pupil="#0b0b12",
            house="#e0e7ff", win="#1e2a78", water="#3b82f6", hull="#ffffff",
            wave0="#93c5fd", wave1="#3b82f6", anchor0="#ffffff", anchor1="#bfdbfe", anchor_edge="#0b0b12", lid_edge="#a5b4fc")
PURPLE = dict(bg0="#0c0828", bg1="#2e1065", handles="#f0abfc", inner="#1a0b3d", lines="#ffffff",
              lines_op=".5", ring0="#f9a8d4", ring1="#a855f7", ring2="#3b82f6",
              lid="#f0abfc", sclera="#fdf4ff", iris="#6d28d9", rays="#f9a8d4", pupil="#1e0b4b",
              house="#f5d0fe", win="#4c1d95", water="#3b82f6", hull="#ffffff",
              wave0="#93c5fd", wave1="#ffffff", anchor0="#fbcfe8", anchor1="#c084fc", anchor_edge="#0c0828", lid_edge="#0b0b12")
GLOBE24 = dict(PURPLE, lid="#f0abfc", sclera="#fdf4ff", iris="#c026d3", rays="#fbcfe8", pupil="#1e0b4b")

APP = dict(total=1200, cooldown=(10, 80, 30))
FAV = dict(total=1800, cooldown=(45, 240, 110))
DEMO = dict(total=75, cooldown=(1.2, 4.5, 2.2))


def grad(id_, stops, x1=60, y1=20, x2=450, y2=500):
    s = "".join(f'<stop offset="{o}" stop-color="{c}"/>' for o, c in stops)
    return f'<linearGradient id="{id_}" gradientUnits="userSpaceOnUse" x1="{x1}" y1="{y1}" x2="{x2}" y2="{y2}">{s}</linearGradient>'


def ring_scene(u, p):
    """Helm ring with globe lines (from icon 22)."""
    handles = []
    import math
    for i in range(8):
        a = math.pi * i / 4
        handles.append(f'<line x1="{256+196*math.cos(a)+0:.1f}" y1="{256+196*math.sin(a):.1f}" '
                       f'x2="{256+224*math.cos(a):.1f}" y2="{256+224*math.sin(a):.1f}"/>')
    defs = (grad(f"bg{u}", [(0, p["bg0"]), (1, p["bg1"])]) +
            grad(f"rg{u}", [(0, p["ring0"]), (0.55, p["ring1"]), (1, p["ring2"])], 60, 40, 450, 480) +
            f'<clipPath id="r{u}"><circle cx="256" cy="256" r="196"/></clipPath>')
    under = (f'<circle cx="256" cy="256" r="236" fill="url(#bg{u})"/>'
             f'<g stroke="{p["handles"]}" stroke-width="22" stroke-linecap="round">{"".join(handles)}</g>'
             f'<circle cx="256" cy="256" r="196" fill="{p["inner"]}"/>'
             f'<g clip-path="url(#r{u})"><g stroke="{p["lines"]}" stroke-opacity="{p["lines_op"]}" stroke-width="8" fill="none" stroke-linecap="round">'
             '<ellipse cx="256" cy="256" rx="60" ry="196"/><ellipse cx="256" cy="256" rx="120" ry="196"/>'
             '<ellipse cx="256" cy="256" rx="170" ry="196"/><line x1="256" y1="20" x2="256" y2="492"/>'
             '<line x1="40" y1="150" x2="472" y2="150"/><line x1="40" y1="210" x2="472" y2="210"/>'
             '<line x1="40" y1="300" x2="472" y2="300"/><line x1="40" y1="360" x2="472" y2="360"/></g>')
    over = f'</g><circle cx="256" cy="256" r="196" fill="none" stroke="url(#rg{u})" stroke-width="14"/>'
    return defs, under, over


def boat(p, y=402):
    # The boat of icon 22, raised so the waves fit under it inside the inner circle.
    return (f'<g transform="translate(256 {y}) scale(0.56)">'
            f'<path d="M-24 -128 V-154 M-46 -136 H-2" stroke="{p["hull"]}" stroke-width="7" stroke-linecap="round"/>'
            f'<circle cx="-24" cy="-154" r="7" fill="{p["hull"]}"/>'
            f'<path d="M-24 -148 L-146 -58 M-24 -148 L164 -58" stroke="{p["hull"]}" stroke-width="3.5" stroke-opacity=".75" fill="none"/>'
            f'<rect x="26" y="-132" width="24" height="40" rx="4" fill="{p["house"]}"/>'
            f'<rect x="-62" y="-130" width="80" height="42" rx="7" fill="{p["house"]}"/>'
            f'<rect x="-82" y="-92" width="130" height="40" rx="6" fill="{p["house"]}"/>'
            + "".join(f'<rect x="{x}" y="-82" width="20" height="14" rx="3" fill="{p["win"]}"/>' for x in (-70, -42, -14, 14))
            + "".join(f'<rect x="{x}" y="-120" width="17" height="13" rx="3" fill="{p["win"]}"/>' for x in (-50, -24, 2))
            + f'<path d="M-150 -56 H170 Q160 -22 118 0 H-112 Q-132 0 -140 -16 Z" fill="{p["hull"]}"/>'
            f'<path d="M-144 -42 H156" stroke="{p["water"]}" stroke-width="7" fill="none" stroke-linecap="round"/>'
            f'<path d="M-146 -56 H168" stroke="{p["water"]}" stroke-width="5" fill="none" stroke-linecap="round" stroke-opacity=".8"/></g>')


def waves(p):
    w = "q11 -7 22 0 t22 0 t22 0 t22 0 t22 0 t22 0 t22 0 t22 0 t22 0 t22 0 t22 0"
    return (f'<path d="M134 418 {w}" stroke="{p["wave0"]}" stroke-width="6" fill="none" stroke-linecap="round"/>'
            f'<path d="M156 434 {w}" stroke="{p["wave1"]}" stroke-width="6" stroke-opacity=".8" fill="none" stroke-linecap="round"/>')


def thin_anchor(u, p):
    paths = ('<path d="M256 306 V432"/><path d="M232 334 H280"/>'
             '<path d="M198 390 C198 422 226 436 256 436 C286 436 314 422 314 390"/>'
             '<path d="M184 402 L198 382 L212 402 M300 402 L314 382 L328 402"/>')
    return (grad(f"an{u}", [(0, p["anchor0"]), (1, p["anchor1"])], 190, 320, 330, 440),
            f'<g stroke-linecap="round" stroke-linejoin="round" fill="none" stroke="{p["anchor_edge"]}" stroke-width="22">{paths}</g>'
            f'<g stroke-linecap="round" stroke-linejoin="round" fill="none" stroke="url(#an{u})" stroke-width="11">{paths}</g>')


def globe24(u, p):
    defs = grad(f"bg{u}", [(0, "#0c0828"), (1, "#2e1065")]) + f'<clipPath id="g{u}"><circle cx="256" cy="256" r="236"/></clipPath>'
    body = (f'<circle cx="256" cy="256" r="236" fill="url(#bg{u})"/><g clip-path="url(#g{u})">'
            '<g stroke="#ffffff" stroke-opacity="0.45" stroke-width="6" fill="none" stroke-linecap="round">'
            '<ellipse cx="256" cy="256" rx="60" ry="236"/><ellipse cx="256" cy="256" rx="120" ry="236"/>'
            '<ellipse cx="256" cy="256" rx="180" ry="236"/><line x1="256" y1="20" x2="256" y2="492"/>'
            + "".join(f'<line x1="20" y1="{y}" x2="492" y2="{y}"/>' for y in (96, 176, 256, 336, 416)) + '</g></g>')
    edge = '<circle cx="256" cy="256" r="236" fill="none" stroke="#f0abfc" stroke-opacity=".7" stroke-width="7"/>'
    return defs, body, edge


def anchor24(u):
    paths = ('<path d="M256 230 V430"/><path d="M122 338 C122 410 186 440 256 440 C326 440 390 410 390 338"/>'
             '<path d="M96 372 L122 332 L150 372 M416 372 L390 332 L362 372"/><path d="M200 296 H312"/>')
    d = grad(f"an{u}", [(0, "#f9a8d4"), (0.5, "#c026d3"), (1, "#7c3aed")], 120, 200, 400, 450)
    g = (f'<g transform="translate(256 440) scale(0.8) translate(-256 -440)">'
         f'<g stroke-linecap="round" stroke-linejoin="round" stroke="#0c0828" stroke-width="34" fill="none">{paths}</g>'
         f'<g stroke-linecap="round" stroke-linejoin="round" stroke="url(#an{u})" stroke-width="19" fill="none">{paths}</g></g>')
    return d, g


def svg(defs, body):
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512" fill="none">'
            f'<defs>{defs}</defs>{body}</svg>\n')


def eye(u, p, seed, prof, t, transform, static=False):
    if static:
        return E.static_eye_svg(u, p, E.REST, t, transform), 1, 0.0
    tl = E.Timeline(seed, prof["total"], prof["cooldown"])
    frames = tl.build()
    total = frames[-1].t
    return E.eye_svg(u, p, frames, t, transform, total), len(frames), total


def compose(name, kind, p, seed, prof, out_dir=OUT, static=False):
    """Write one icon. static=True writes <name>-static.svg with the eye at rest and no SMIL."""
    u = "".join(w[0] for w in os.path.basename(name).split("-")) + str(seed)
    if kind in ("ring-boat", "ring-anchor", "ring-fav"):
        d, under, over = ring_scene(u, p)
        mid = ""
        if kind == "ring-boat":
            mid = waves(p) + boat(p)
        elif kind == "ring-anchor":
            ad, ag = thin_anchor(u, p)
            d += ad
            mid = ag
        if kind == "ring-fav":
            ey, n, tot = eye(u, p, seed, prof, 11, "translate(256 256) scale(1.9)", static)
        else:
            ey, n, tot = eye(u, p, seed, prof, 11, "translate(256 200) scale(1.42)", static)
        text = svg(d, under + mid + over + ey)
    elif kind in ("globe-anchor", "globe-fav"):
        d, body, edge = globe24(u, p)
        mid = ""
        if kind == "globe-anchor":
            ad, mid = anchor24(u)
            d += ad
            ey, n, tot = eye(u, p, seed, prof, 12, "translate(256 168) scale(1.62)", static)
        else:
            ey, n, tot = eye(u, p, seed, prof, 12, "translate(256 256) scale(2.05)", static)
        text = svg(d, body + mid + edge + ey)
    else:
        raise ValueError(kind)
    ET.fromstring(text)
    path = os.path.join(out_dir, name + ("-static" if static else "") + ".svg")
    with open(path, "w") as fh:
        fh.write(text)
    return path, n, tot, len(text)


SET = [
    ("helm-globe/helm-globe-boat", "ring-boat", BLUE, 2501, APP),
    ("helm-globe/helm-globe-anchor", "ring-anchor", BLUE, 2601, APP),
    ("helm-globe/helm-globe-purple-boat", "ring-boat", PURPLE, 2701, APP),
    ("helm-globe/helm-globe-purple-anchor", "ring-anchor", PURPLE, 2801, APP),
    ("helm-globe/favicon-helm-globe", "ring-fav", BLUE, 3001, FAV),
    ("helm-globe/favicon-helm-globe-purple", "ring-fav", PURPLE, 3101, FAV),
    ("globe-anchor/globe-anchor-purple", "globe-anchor", GLOBE24, 2901, APP),
    ("globe-anchor/favicon-globe-purple", "globe-fav", GLOBE24, 3201, FAV),
]

def is_favicon(name):
    return os.path.basename(name).startswith("favicon-")


if __name__ == "__main__":
    for name, kind, p, seed, prof in SET:
        os.makedirs(os.path.join(OUT, os.path.dirname(name)), exist_ok=True)
        path, n, tot, size = compose(name, kind, p, seed, prof)
        print(f"{name}: {n} keyframes, loop {tot/60:.1f} min, {size/1024:.1f} KiB")
        if is_favicon(name):
            compose(name, kind, p, seed, prof, static=True)
        if PREVIEW:
            os.makedirs(os.path.join(PREVIEW, os.path.dirname(name)), exist_ok=True)
            compose(name, kind, p, seed + 7, DEMO, PREVIEW)
    if PREVIEW:
        states = {
            "1-rest": E.REST,
            "2-left-touching": E.State(-E.DX_MAX, 0),
            "3-up-touching": E.State(0, -E.DY_MAX),
            "4-down-right": E.State(E.DX_MAX * 0.8, E.DY_MAX * 0.85),
            "5-squint-left": E.State(-E.DX_MAX * 0.8, 0, 0.7, 0.78),
            "6-half-blink": E.State(0, 0, 0.35, 0.5),
            "7-closed": E.State(0, 0, 0.0, 0.0),
            "8-focused": E.State(0, 0, 1, 1, 0.65),
            "9-dilated": E.State(0, 0, 1, 1, 1.45),
        }
        for pal_name, p in (("blue", BLUE), ("purple", PURPLE)):
            for sname, s in states.items():
                u = f"s{pal_name}{sname[0]}"
                d, under, over = ring_scene(u, p)
                text = svg(d, under + over + E.static_eye_svg(u, p, s, 11, "translate(256 256) scale(1.9)"))
                ET.fromstring(text)
                with open(os.path.join(PREVIEW, f"state-{pal_name}-{sname}.svg"), "w") as fh:
                    fh.write(text)
