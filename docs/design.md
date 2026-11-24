# Design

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
