# Visual QA harness

`qa/visual.mjs` opens the browser interface in Chromium for a matrix of page layouts, themes and
viewports. It visits every route and the main states of each route, takes a full-page screenshot of
each case, and checks the page with a few automatic rules. It is a development tool and is not part
of `ci/check`.

## Run it

Playwright is not a dependency of this package. Install it without saving it to `package.json`:

```sh
npm install --no-save playwright
npx playwright install chromium       # or set PICKET_CHROMIUM to an installed Chromium
npm run qa:visual                     # starts the mock hub itself and runs every case
```

The harness starts a mock hub on a free port, runs the cases, stops the hub and writes the output.
Open `qa-output/index.html` to review the contact sheet. The exit status is 1 when a case fails or
errors, and 2 when the harness cannot start.

Filters narrow the matrix. Each one takes a comma-separated list:

| Option | Values | Default |
| --- | --- | --- |
| `--layout` | `classic`, `workspace`, `wall` | all three |
| `--theme` | `graphite`, `light` | both |
| `--viewport` | `1440x900`, `1024x768`, `390x844`, `360x740` | all four |
| `--route` | a group (`live`, `camera`, `media`, `events`, `exports`, `cameras`, `users`, `settings`, `system`, `signin`, `menu`) or a scenario id | all |
| `--out` | output directory | `qa-output/` (ignored by git) |
| `--jobs` | parallel browser pages | 3 |
| `--base-url` | a running hub to target instead of the mock | none |
| `--list` | print the cases that match the filters and exit | off |

Examples:

```sh
npm run qa:visual -- --layout workspace --route camera --viewport 1440x900
npm run qa:visual -- --route settings --theme light
node qa/visual.mjs --list                # the whole matrix, without running it
```

A layout that a scenario does not have (for example the workspace side panel on a phone, where the
layout falls back to classic) is reported as `skip`, not as a failure.

## Real hub

`--base-url` points the harness at a running hub. The account comes from the environment, never from
the command line:

```sh
PICKET_QA_USER=... PICKET_QA_PASSWORD=... npm run qa:visual -- --base-url https://hub.example --route live,camera
```

The harness does not write to the hub. It answers every request other than `GET` with `501` and an
error code of `qa_read_only`. Two requests pass: starting a live view (`POST /cameras/{id}/live`) and
ending it (`DELETE /live-sessions/{id}`), since the player cannot show a camera without them. So a
move, a preset, a recording or a save cannot reach the hub, even by mistake. The layout and theme of each case come from the harness too:
it rewrites the `layout` and `theme` fields of the `GET` answers, so the account's own settings are
not changed. Scenarios that need a write (the recording error case) run only against the mock.

## Scenarios

`--list` prints the matrix. The scenarios are in `SCENARIOS` in `qa/visual.mjs`:

- `live`, `live-move`, `live-focus`: the live grid, a camera's movement pad in its tile, and the focus
  tile of the workspace layout.
- `camera`, `camera-collapsed`, `camera-details`, `camera-ptz-floating`, `camera-ptz-docked`,
  `camera-ptz-pinned`, `camera-record-error`: the camera page with its side panel open and
  collapsed, its tabs, the movement pad floating, docked and pinned, and a failed recording request
  (mock only). The timeline is part of every camera screenshot, since each one is full page.
- `media`, `events`, `exports`, `cameras`, `cameras-new`, `cameras-import`, `camera-detail`, `users`,
  `system`, `not-found`: the other routes.
- `settings-*`: each settings section.
- `signin`: the sign-in screen, signed out.
- `menu-side`, `menu-notify`, `menu-wall-drawer`: the side menu toggle, the notifications menu and the
  wall's camera drawer.

Each scenario has a `setup` step that clicks what the state needs, and an optional `init` that sets
local storage before the page loads. A scenario added to `SCENARIOS` is picked up by the filters.

## Output

```text
qa-output/
  index.html                       contact sheet: thumbnails, status and issues, failures first
  report.json                      every case, with counts
  shots/<layout>/<theme>/<viewport>/<scenario>.png   full-page screenshot
  shots/<layout>/<theme>/<viewport>/<scenario>.json  the checks of that case
```

Each case has a `status`:

- `ok`: no issue and no warning.
- `warn`: a heuristic warning, which a person should look at.
- `fail`: an automatic check failed.
- `error`: the harness could not finish the case (for example, a sign-in was refused).
- `skip`: the scenario's control is not drawn at that viewport or layout.

## Checks

Automatic checks (a failure makes the case `fail`):

- `horizontal-overflow`: the page is wider than the viewport, or a visible element extends past the
  right edge and is not inside a scroller that contains it.
- `page-error`: an uncaught exception in the page.
- `console-error`: a console error. A `501` answer is allowed, since the mock answers `501` for the
  areas it does not implement and the harness answers `501` to every write. On the sign-in screen a
  `401` for the account check is allowed too.
- `focus-not-visible`: the focused element is hidden or outside the viewport.

Heuristics (a warning, so the case is `warn`):

- `gap`: two blocks of the page are more than 64 px apart vertically, that overlap horizontally.
- `nav-band`: in the classic layout, the first item of the side menu starts more than 24 px below the
  top bar. This is the empty band the spacing fix removed.

Heuristics can be wrong. A tall empty area is sometimes the intended design, so read the screenshot
before changing the code.

## Adding a check

The page-side checks are the `MEASURE` script in `qa/visual.mjs`. It runs after each case settles and
returns plain data; `runCase` turns that data into issues and warnings. Keep a new rule to a
measurement that a person could also verify on the screenshot.
