"""HTML for the emergency page. Plain strings, escaped at the point of use.

No inline script, style or event handler appears anywhere: behaviour is in `emergency.js`
and appearance in `emergency.css`, both served from this origin (see `http.CSP`).
"""

from __future__ import annotations

from html import escape as e

from .http import Response, html_response

CURRENT = ' aria-current="true"'
PTZ_PAD = (
    ("", "", "", "gap"), ("Up", 0, 0.5, "up"), ("", "", "", "gap"),
    ("Left", -0.5, 0, "left"), ("Stop", None, None, "stop"), ("Right", 0.5, 0, "right"),
    ("Zoom out", None, None, "zout"), ("Down", 0, -0.5, "down"), ("Zoom in", None, None, "zin"),
)


def layout(prefix: str, title: str, content: str, *, page: str, user: str | None = None, csrf: str = "",
           camera: str = "", mode: str = "") -> str:
    who = ""
    if user:
        who = (f'<span class="who">{e(user)}</span>'
               f'<form method="post" action="{e(prefix)}/signout">'
               f'<input type="hidden" name="csrf" value="{e(csrf)}"><button type="submit">Sign out</button></form>')
    return (
        '<!doctype html><html lang="en" data-theme="graphite"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="referrer" content="no-referrer">'
        f'<meta name="csrf-token" content="{e(csrf)}">'
        f'<title>{e(title)}</title>'
        f'<link rel="stylesheet" href="{e(prefix)}/static/emergency.css">'
        f'<script src="{e(prefix)}/static/emergency.js" defer></script></head>'
        f'<body data-page="{e(page)}" data-prefix="{e(prefix)}" data-camera="{e(camera)}" data-mode="{e(mode)}">'
        f'<header class="bar"><a class="mark" href="{e(prefix)}/">Watchpost emergency access</a>{who}</header>'
        f'<main>{content}</main></body></html>')


def sign_in(prefix: str, message: str = "") -> Response:
    notice = f'<p class="notice error" role="alert">{e(message)}</p>' if message else ""
    content = (
        '<div class="signin card"><h1>Sign in</h1>'
        f'{notice}<form method="post" action="{e(prefix)}/signin" autocomplete="on">'
        '<label for="username">User name</label>'
        '<input id="username" name="username" autocomplete="username" required maxlength="64" autofocus>'
        '<label for="password">Password</label>'
        '<input id="password" name="password" type="password" autocomplete="current-password" required maxlength="256">'
        '<button class="pri" type="submit">Sign in</button></form>'
        '<p class="muted">This page uses the latest valid Hub identity snapshot when the Hub is offline. '
        'Sessions stay local to this storage origin.</p></div>')
    return html_response(layout(prefix, "Sign in", content, page="signin"))


def home(prefix: str, user: str, csrf: str, cameras: list[tuple[str, str, bool, bool]]) -> Response:
    if cameras:
        items = "".join(
            f'<li><strong>{e(name)}</strong><span class="muted">{e(cid)}</span>'
            + (f'<a class="btn" href="{e(prefix)}/live/{e(cid)}">Live</a>' if can_live else "")
            + (f'<a class="btn" href="{e(prefix)}/archive/{e(cid)}">Archive</a>' if can_archive else "")
            + "</li>" for cid, name, can_live, can_archive in cameras)
        body = f'<ul class="list">{items}</ul>'
    else:
        body = '<p class="muted">No camera is available to this account.</p>'
    content = f'<h1>Cameras</h1><div class="card">{body}</div>'
    return html_response(layout(prefix, "Cameras", content, page="home", user=user, csrf=csrf))


def archive(prefix: str, user: str, csrf: str, camera_id: str, name: str, days: list[str], day: str | None,
            hours: dict[int, bool], hour: int | None, segments: list[tuple[str, str, str]]) -> Response:
    base = f"{prefix}/archive/{camera_id}"
    if days:
        chips = "".join(
            f'<li><a class="chip" href="{e(base)}?day={e(d)}"{CURRENT if d == day else ""}>{e(d)}</a></li>'
            for d in days)
        day_block = f'<h2>Day (UTC)</h2><ul class="chips">{chips}</ul>'
    else:
        day_block = '<p class="muted">Nothing is recorded for this camera yet.</p>'
    hour_block = ""
    if day:
        cells = []
        for h in range(24):
            label = f"{h:02d}"
            if hours.get(h):
                current = CURRENT if h == hour else ""
                cells.append(f'<li><a class="chip" href="{e(base)}?day={e(day)}&amp;hour={h}"{current}>{label}</a></li>')
            else:
                cells.append(f'<li><span class="chip off" aria-label="no recording at hour {label}">{label}</span></li>')
        hour_block = f'<h2>Hour (UTC)</h2><ul class="chips">{"".join(cells)}</ul>'
    player = ""
    if day and hour is not None:
        if segments:
            figures = "".join(
                f'<figure><figcaption>{e(start)} to {e(end)}</figcaption>'
                f'<video controls preload="none" src="{e(prefix)}/media/{e(sid)}"></video></figure>'
                for sid, start, end in segments)
            player = f'<h2>Segments</h2><div class="segments">{figures}</div>'
        else:
            player = '<p class="muted">No playable segment in this hour.</p>'
    elif day:
        player = '<p class="muted">Pick an hour.</p>'
    content = (f'<h1>Archive: {e(name)}</h1><p><a href="{e(prefix)}/">All cameras</a> | '
               f'<a href="{e(prefix)}/live/{e(camera_id)}">Live</a></p>'
               f'<div class="card">{day_block}{hour_block}</div><div class="card">{player or "<p class=muted>Pick a day.</p>"}</div>')
    return html_response(layout(prefix, f"Archive {name}", content, page="archive", user=user, csrf=csrf,
                                camera=camera_id))


def live(prefix: str, user: str, csrf: str, camera_id: str, name: str, mode: str, ptz: bool,
         presets: list[dict]) -> Response:
    if mode == "stream":
        video = (f'<video id="live-video" controls autoplay muted playsinline '
                 f'src="{e(prefix)}/live/{e(camera_id)}/stream.mp4"></video>')
        status = '<p class="status" id="live-status">Live from the restreamer.</p>'
    else:
        video = '<video id="live-video" controls autoplay muted playsinline></video>'
        status = '<p class="status" id="live-status">Starting.</p>'
    pad = ""
    if ptz:
        buttons = []
        for label, pan, tilt, kind in PTZ_PAD:
            if kind == "gap":
                buttons.append('<button class="gap" type="button" tabindex="-1" aria-hidden="true"></button>')
            elif kind == "stop":
                buttons.append('<button type="button" id="ptz-stop">Stop</button>')
            elif kind in ("zin", "zout"):
                zoom = 0.5 if kind == "zin" else -0.5
                buttons.append(f'<button type="button" data-pan="0" data-tilt="0" data-zoom="{zoom}" '
                               f'aria-label="{label}">{"+" if kind == "zin" else "-"}</button>')
            else:
                glyph = {"up": "&uarr;", "down": "&darr;", "left": "&larr;", "right": "&rarr;"}[kind]
                buttons.append(f'<button type="button" data-pan="{pan}" data-tilt="{tilt}" data-zoom="0" '
                               f'aria-label="{label}">{glyph}</button>')
        options = "".join(f'<option value="{e(str(p.get("token") or ""))}">{e(str(p.get("name") or p.get("token") or ""))}</option>'
                          for p in presets)
        preset_row = (f'<div class="row"><label for="preset-select" class="muted">Preset</label>'
                      f'<select id="preset-select"><option value="">Choose</option>{options}</select>'
                      f'<button type="button" id="preset-go">Go</button></div>') if presets else ""
        pad = (f'<div class="card"><h2>Pan, tilt, zoom</h2><div class="ptz" id="ptz-pad">{"".join(buttons)}</div>'
               f'{preset_row}<p class="muted">A move lasts at most a few seconds and stops when you let go.</p></div>')
    content = (f'<h1>Live: {e(name)}</h1><p><a href="{e(prefix)}/">All cameras</a> | '
               f'<a href="{e(prefix)}/archive/{e(camera_id)}">Archive</a></p>'
               f'<div class="card">{video}{status}</div>{pad}')
    return html_response(layout(prefix, f"Live {name}", content, page="live", user=user, csrf=csrf,
                                camera=camera_id, mode=mode))


def message(prefix: str, status: int, title: str, text: str) -> Response:
    content = (f'<div class="card"><h1>{e(title)}</h1><p>{e(text)}</p>'
               f'<p><a href="{e(prefix)}/">Back to the camera list</a></p></div>')
    return html_response(layout(prefix, title, content, page="message"), status)
