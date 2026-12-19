# Visual QA harness

`qa/visual.mjs` opens the browser interface in Chromium for a matrix of page layouts, themes and
viewports. It visits every route and the main states of each route, takes a screenshot of each case,
and checks the page with automatic rules. It is a development tool and is not part of `ci/check`.

## Run it

Playwright is not a dependency of this package. Install the pinned version without saving it to
`package.json`, then the Chromium it drives:

```sh
npm install --no-save playwright@1.58.2
npx playwright@1.58.2 install chromium   # or set PICKET_CHROMIUM to an installed Chromium
npm run qa:visual                        # starts the mock hub itself and runs every case
```

The results in this document were taken with Playwright 1.58.2. The harness prints a warning when
another version loads, and records the installed and pinned versions in `report.json`.
`PLAYWRIGHT_MODULE` points the harness at a Playwright module outside this package.

The harness starts a mock hub on a free port, runs the cases, stops the hub and writes the output.
Open `qa-output/index.html` to review the contact sheet. The exit status is 1 when a case fails or
errors, and 2 when the harness cannot start.

Filters narrow the matrix. Each one takes a comma-separated list:

| Option | Values | Default |
| --- | --- | --- |
| `--layout` | `classic`, `workspace`, `wall` | all three |
| `--theme` | `graphite`, `light` | both |
| `--viewport` | `1440x900`, `1024x768`, `390x844`, `360x740` | all four |
| `--route` | a group (`live`, `camera`, `media`, `events`, `exports`, `cameras`, `users`, `settings`, `locale`, `a11y`, `system`, `signin`, `menu`) or a scenario id | all |
| `--out` | output directory | `qa-output/` (ignored by git) |
| `--jobs` | parallel browser pages | 3 |
| `--base-url` | a running hub to target instead of the mock | none |
| `--list` | print the cases that match the filters and exit | off |

Examples:

```sh
npm run qa:visual -- --layout workspace --route camera --viewport 1440x900
npm run qa:visual -- --route settings --theme light
npm run qa:visual -- --route locale                  # the pt-BR pass
node qa/visual.mjs --list                            # the whole matrix, without running it
```

A control that a scenario needs but the screen does not draw (the workspace side panel on a phone,
where the layout falls back to classic) is reported as `skip`, and the skip names the control that was
expected. A skip is not a failure.

## Real hub

`--base-url` points the harness at a running hub. The account comes from the environment, never from
the command line:

```sh
PICKET_QA_USER=... PICKET_QA_PASSWORD=... npm run qa:visual -- --base-url https://hub.example --route live,camera
```

The harness does not write to the hub. It answers every request other than `GET` with `501` and an
error code of `qa_read_only`. Two requests pass: starting a live view (`POST /cameras/{id}/live`) and
ending it (`DELETE /live-sessions/{id}`), since the player cannot show a camera without them. So a
move, a preset, a recording or a save cannot reach the hub, even by mistake. The layout, theme and
language of each case come from the harness too: it rewrites those fields of the `GET` answers, so the
account's own settings are not changed.

A scenario marked `mockOnly` needs a write or a probe to show its state (the recording error, the
add-camera save step). The harness answers those requests itself, from canned results that never leave
the browser, and such scenarios run only against the mock.

## Scenarios

`--list` prints the matrix. The scenarios are in `SCENARIOS` in `qa/visual.mjs`:

- `live`, `live-move`, `live-focus`: the live grid, a camera's movement pad in its tile, and the focus
  tile of the workspace layout.
- `live-empty`, `live-hub-503`, `live-offline-camera`: no cameras, the hub answering 503, and a camera
  whose node is offline.
- `live-keyboard`: five Tab presses, so the focus ring of a keyboard user is in the picture.
- `live-motion`: the page with motion allowed (every other case runs with reduced motion).
- `camera`, `camera-collapsed`, `camera-details`, `camera-ptz-floating`, `camera-ptz-docked`,
  `camera-ptz-pinned`, `camera-offline`, `camera-clips-empty`, `camera-record-error`: the camera page
  with its side panel open and collapsed, its tabs, the movement pad floating, docked and pinned, an
  offline camera, a camera with no clips, and a failed recording request (mock only).
- `media`, `media-empty`, `events`, `exports`, `cameras`, `cameras-new`, `cameras-new-login`,
  `cameras-new-probe`, `cameras-new-save` (mock only), `cameras-import`, `camera-detail`, `users`,
  `users-create`, `system`, `not-found`: the other routes and their states. The add-camera form is
  shown at its login step, its probe step and its save step.
- `settings-*`: each settings section.
- `live-pt-br`, `settings-general-pt-br`: the Portuguese interface, in the `locale` group.
- `signin`: the sign-in screen, signed out.
- `menu-side`, `menu-notify`, `menu-wall-drawer`: the side menu toggle, the notifications menu and the
  wall's camera drawer.

Each scenario has a `setup` step that clicks what the state needs, and optional `answers` (requests the
harness answers itself, for a state such as an empty list or an error), `init` (local storage before the
page loads), `locale`, `motion` and `allowStatus` (a status the state is meant to show, such as the
`503` of the hub-down case). A scenario added to `SCENARIOS` is picked up by the filters.

## Output

```text
qa-output/
  index.html                       contact sheet: thumbnails, status and issues, failures first
  report.json                      every case, with counts, the limits and the Playwright versions
  shots/<layout>/<theme>/<viewport>/<scenario>.png   screenshot
  shots/<layout>/<theme>/<viewport>/<scenario>.json  the checks of that case
```

Each case has a `status`:

- `ok`: no issue and no warning.
- `warn`: a heuristic warning, which a person should look at.
- `fail`: an automatic check failed.
- `error`: the harness could not finish the case (for example, a sign-in was refused).
- `skip`: the control the scenario needs is not drawn at that viewport or layout.

The case's `capture` field says how the screenshot was taken. `full-page` is a full-page shot. When the
page has fixed elements (the wall's header, a floating pad) and is taller than the viewport, the harness
resizes the viewport to the page height and takes a viewport shot instead, so those elements stay where a
visitor would see them. `consoleAllowed` lists the console messages the harness accepted, each with its
status and the reason it was accepted.

## Checks

Automatic checks (a failure makes the case `fail`):

- `horizontal-overflow`: the page is wider than the viewport, or a visible element extends past the
  right edge and is not inside a scroller that contains it.
- `page-error`: an uncaught exception in the page.
- `console-error`: a console error. A `501` answer is always allowed: the mock answers `501` for the
  areas it does not implement, and the harness answers `501` to every write. A scenario may allow a
  status its state shows (the `503` of the hub-down case). On the sign-in screen a `401` for the account
  check is allowed too. A `404` from a camera's `capture` route is allowed: the mock answers it while no
  recording runs, which is the idle state.
- `focus-not-visible`: the focused element is hidden or outside the viewport.
- `expectation`: a state that must show something does not. The record-error scenario needs the
  recording failure as an alert, visible on the screen with its message.

Heuristics (a warning, so the case is `warn`):

- `gap`: two blocks of the page are more than 40 px apart vertically and overlap horizontally.
- `uneven-columns`: the two columns of the workspace camera page end more than 40 px apart.
- `empty-band`: more than 24 px of empty space sits between the top bar and the first block of the page.
  On the wall, the header overlays the screens that fill it (the tile grid and the camera page), so those
  start at 0; other pages keep the band under the header. The centred sign-in card is exempt.
- `nav-band`: in the classic layout, the first item of the side menu starts more than 24 px below the
  top bar.
- `empty-tab`: a visible tab panel has no content in its flow.
- `floating-covers-controls`: a floating panel covers a button or field of the player's transport row.
- `truncated-time`: an element that clips its text cuts a time or date short.
- `low-contrast`: text is below the WCAG AA ratio (4.5:1 for normal text, 3:1 for large text) against
  the colour behind it, with the backgrounds of its ancestors blended in. Not measured, and counted per
  case as `unmeasured` in the report:
  - disabled, dimmed (`opacity` below 1) and `aria-hidden` text, exempt by WCAG;
  - `picture`: text whose centre sits over a video, image or canvas, with nothing painted above the picture that
    is a mostly solid surface (alpha above 0.5); a top bar that covers the picture is measured like a panel;
  Text inside a closed `<details>` is not painted, so it is not measured at all (only the summary is).
  - `scrim`: text in a box that has a gradient or image behind it, such as the wall's name bar, which is white
    text on a black gradient (the scrim keeps the text well above 4.5:1 over any picture).
  The check reads solid CSS colours only, so a warning elsewhere is a lead to check on the screenshot.
- `small-target`: below 1024 px, a button, field, select or link is smaller than 44 px in either direction.
  The size is the layout size (`offsetWidth`, `offsetHeight`), not the drawn box: the `reveal` entrance
  animation scales a control to 0.98 for 0.18 s, which made a 44 px button read as 43 px.
  The timeline markers are the exception: they are 24 px icons, measured against the WCAG 2.2 AA minimum of
  24 px, because a 44 px box would overlap the next marker at phone width. Visually hidden inputs
  (`sr-only`) are skipped: their visible label is measured instead.

Each kind keeps its first 12 warnings in a case; the report says how many were left out.

Heuristics can be wrong. A tall empty area is sometimes the intended design, so read the screenshot
before changing the code. The limits are in `LIMITS` in `qa/visual.mjs`.

## Adding a check

The page-side checks are the `measure` function in `qa/visual.mjs`. It runs in the page after each case
settles, receives `LIMITS` as its argument and returns plain data; `runCase` turns that data into issues
and warnings. The function is sent to the browser as text, so it must not use anything from the module
outside its argument. Keep a new rule to a measurement that a person could also verify on the screenshot.
