# Design

## Contents

- [Logo and icons](#logo-and-icons)
- [Icon animation](#icon-animation)
- [Animation settings](#animation-settings)

## Logo and icons

The Picket mark is a watching eye on a globe. A picket is a forward lookout, so the eye keeps
watch, and the globe lines stand for the network it watches over. The nautical parts (helm
ring, boat, anchor) come from the same lookout idea.

The icons live in `apps/web/public/brand/`, one folder per group:

| Group | Files | Use |
| --- | --- | --- |
| `helm-globe` | `helm-globe-boat`, `helm-globe-anchor`, the `-purple-` variants | App icon: helm ring, globe lines, eye, and a boat with waves or a thin anchor |
| `helm-globe` | `favicon-helm-globe`, `favicon-helm-globe-purple` | Browser tab: the same ring with a larger centred eye and nothing below it |
| `globe-anchor` | `globe-anchor-purple`, `favicon-globe-purple` | Purple globe with anchor, and its tab version |

The web app uses `favicon-helm-globe` for the browser tab.

Rules that keep new icons in the family:

- The eye is round with pointed corners, a white sclera, an iris with radial rays and a dark
  pupil. On the purple palette the lid has a thin black edge for contrast.
- Colours: midnight blue, blue, white, purple and pink. Waves are blue on top and white below.
- The background is a circle (radius 236 on the 512 canvas) with globe lines inside it.
- Tab icons drop the boat or anchor and enlarge the eye so it reads at 16 px.
- An icon outside these rules is a new design, not a variant.

## Icon animation

Each SVG carries its own animation (SMIL). It runs in `<img>`, inline SVG and as a tab icon in
browsers that animate SVG favicons, with no script. The eye glances (mostly fast), sometimes
squints, blinks fast, sometimes double-blinks, and rarely narrows or widens its pupil. The lid
thins on the side the iris touches. Because no script runs in these contexts, each file holds a
seeded pseudo-random sequence: 20 minutes for app icons and 30 minutes for tab icons.

Every tab icon also has a `-static` copy with the eye at rest and no animation, used when the
viewer has brand animation off. The eye's parts carry `data-part` (`eye`, with the lid
thickness in `data-thickness`, then `lid`, `sclera`, `iris` and `pupil`), so the web app can
inline an icon, drop its SMIL and move the same parts from a script.

The icons are generated. Change `tools/brand/eyegen.py` (the eye and its behaviour) or
`tools/brand/build.py` (the compositions), then run `python3 -I tools/brand/build.py` from the
repository root. `--preview DIR` also writes copies with short pauses and still eye states for
review. The web check fails when a committed icon differs from the generator output.

## Animation settings

Animations run in the viewer's browser. The hub stores the switches: the instance ones in the
appearance (`motion`, admin only) and each user's overrides in `/me/settings`.

| Category | Animations | When off |
| --- | --- | --- |
| `brand` | Logo eye: `glance`, `blink`, `pupil` (separate switches), random pauses | The eye rests; the tab icon is the `-static` copy |
| `recording` | REC indicator and control: fill and dot pulse, dot ring, sheen, the swap between the length menu and the countdown | The indicator stays, static; the swap is instant |
| `interface` | Panel reveal | Changes are instant |

The logo eye's pace is the instance's `brand_pace`, set once for everyone; users have no pace
setting. `normal` (the default) pauses 4 to 30 seconds between movements, about 15 on average.
`lively` pauses 2 to 14 seconds, about 7 on average, and `calm` pauses 10 to 80 seconds, about 40,
as the generator's icons do. The test-mode pause scale multiplies the pauses on top of the pace.
The tab icon keeps the timing in its file, so where a browser animates the favicon, it does not
follow the pace.

Nothing is shown only through animation. A new category (timeline, notifications) joins this
table, the contract and `src/lib/motion.ts`.

Each switch resolves in this order:

1. The instance master switch, category and eye action. Off there is off for everyone.
2. If the instance lets users change animations, the user's own value applies. A user value is
   On, Off or Default (null, follow the instance).
3. With no user value, a reduced-motion request (the browser's `prefers-reduced-motion` media
   query) turns the switch off, but only for a category that follows the system.
4. Otherwise it is on.
5. An admin's test mode forces chosen switches on, in that browser only.

An eye action runs only while the brand category is on.

Whether a category follows the system is the user's `follow_system` (Yes, No, or Default to
follow the instance), else the instance's `follow_system` for that category. No category follows
it by default, so the switches alone decide. The media query reflects the operating system's
animation setting, which other programs can change per session without the user noticing; the
recording indicator reports state, and it should not disappear for that reason. A user or an
admin who wants the reduced-motion request honoured turns it on, and an explicit Off always
applies.

Test mode is for admins and lives in the browser (`localStorage`, never on the hub). It forces
categories or eye actions on, scales the pauses between eye actions from 1 down to 0.02 (the
actions keep their speed), and plays an action on demand. A banner shows while it is on, and
signing out ends it.
