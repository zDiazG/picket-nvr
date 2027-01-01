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
| `--viewport` | `1920x1047`, `1440x900`, `1366x768`, `1024x768`, `390x844`, `375x667`, `360x740` | all seven |
| `--route` | a group (`live`, `camera`, `media`, `events`, `exports`, `cameras`, `users`, `settings`, `locale`, `a11y`, `system`, `signin`, `menu`, `account`) or a scenario id | all |
| `--out` | output directory | `qa-output/` (ignored by git) |
| `--jobs` | parallel browser pages | 3 |
| `--shard` | `i/n`: run every n-th case, starting at case i (see below) | the whole matrix |
| `--base-url` | a running hub to target instead of the mock | none |
| `--list` | print the cases that match the filters and exit | off |

Examples:

```sh
npm run qa:visual -- --layout workspace --route camera --viewport 1440x900
npm run qa:visual -- --route settings --theme light
npm run qa:visual -- --route locale                  # the pt-BR pass
node qa/visual.mjs --list                            # the whole matrix, without running it
```

### Shards

The full matrix is about 1,000 cases. One run of all of them takes too long for a single check, so the
matrix is split with `--shard i/n`. Each shard takes every n-th case of the matrix, runs it, and writes
`reports/shard-i-of-n.json` into the output directory. After each shard the harness regenerates
`index.html` and `report.json` from every report in that directory, so the summary always covers the
shards run so far. Run all n shards of one set into one directory:

```sh
rm -rf qa-output
for i in 1 2 3 4; do npm run qa:visual -- --shard $i/4 --jobs 4 --out qa-output; done
```

Four shards at `--jobs 4` took about 11 minutes in total on the development workstation (the first run of
this round took about 40 minutes, while another session loaded the machine), so a shard takes a few minutes. A full unsharded run
(`--shard` left out) writes `reports/all.json`. One output directory holds one set: a full run removes
the shard reports, a shard removes a full run, and a case that appears in two reports stops the run, so
delete `reports/` and run the set again.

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
error code of `qa_read_only`. Its sign-in request carries the `Origin` header a browser sends, which the
hub requires. Two requests pass: starting a live view (`POST /cameras/{id}/live`) and
ending it (`DELETE /live-sessions/{id}`), since the player cannot show a camera without them. So a
move, a preset, a recording or a save cannot reach the hub, even by mistake. The layout, theme and
language of each case come from the harness too: it rewrites those fields of the `GET` answers, so the
account's own settings are not changed.

The cameras of the mock are `cam01` (Front door) and `cam02` (Garage). The scenarios that take the Garage
camera (`live-offline-camera`, `camera-offline`, `camera-ptz-*`) need it, so against a real hub that has
other cameras they report `404` and fail. Run the other scenarios there.

A scenario marked `mockOnly` needs a write or a probe to show its state (the recording error, the
add-camera save step). The harness answers those requests itself, from canned results that never leave
the browser, and such scenarios run only against the mock.

## Live startup probe

`qa:ttff` measures navigation to the first decoded video frame with `requestVideoFrameCallback`.
It runs camera first open, a warm return to the camera page, a full page reload and the live grid
for each iteration. It also records how many `POST /cameras/{id}/live` requests were made and the
time to the response headers for those requests and `GET .../live.mp4`. Header timings are per
request; the table reports their median. Besides sign-in, it only opens and deletes its own live
sessions. It never sends PTZ commands or other writes.

```sh
npm run qa:ttff                         # starts the mock hub
npm run qa:ttff -- --runs 5
PICKET_QA_USER=... PICKET_QA_PASSWORD=... npm run qa:ttff -- --base-url https://hub.example
```

Options are `--runs` (1 to 20, default 3), `--base-url` (otherwise the mock hub is started), and
`--out` (default `qa-output/`). The mock account is the same synthetic account used by the visual
harness. The report is written to `qa-output/live-ttff.json`; it includes every run and a summary
table with median first-frame time, total POST count, and median response-header timings. Before
each browser context closes, the probe deletes the live sessions it opened.

## Scenarios

`--list` prints the matrix. The scenarios are in `SCENARIOS` in `qa/visual.mjs`:

- `live`, `live-move`, `live-focus`: the live grid, a camera's movement pad in its tile, and the focus
  tile of the workspace layout.
- `live-one-camera`: the live page with one camera (the list answer keeps only `cam01`), in the classic and
  workspace layouts. The page must not scroll and the tile must end inside the window, at every viewport.
- `live-empty`, `live-hub-503`, `live-offline-camera`: no cameras, the hub answering 503, and a camera
  whose node is offline. The empty state must show its text and, for an administrator, the hint and the
  Add camera link; the 503 state must show its message and the Try again button.
- `live-dock-default`, `live-dock-right`, `live-dock-centre`, `live-dock-left`, `live-dock-toggle`: the docked pad
  of a phone (below 640 px): the default position (the centre at 360 px, the right from 375 px), the three stored
  positions, and the toggle moving the pad from the right to the centre. Each checks the pad's place in its row, the
  toggle's name for the next position and its 44 px target. Wider screens skip these cases.
- `live-keyboard`: five Tab presses, so the focus ring of a keyboard user is in the picture.
- `live-motion`: the page with motion allowed (every other case runs with reduced motion).
- `camera`, `camera-collapsed`, `camera-details`, `camera-ptz-floating`, `camera-ptz-docked`,
  `camera-ptz-pinned`, `camera-offline`, `camera-clips-empty`, `camera-record-error`: the camera page
  with its side panel open and collapsed, its tabs, the movement pad floating, docked and pinned, an
  offline camera, a camera with no clips, and a failed recording request (mock only).
- `camera-live-hd-quality` and `camera-live-degraded`: the focused view's HD quality control and the
  SD fallback reason. The mock HD case uses a canned MSE upgrade response; the real hub harness
  suppresses upgrade writes. A browser without MSE stays on SD and is covered by the web unit tests.
- `media`, `media-empty`, `events`, `exports`, `cameras`, `cameras-new`, `cameras-new-login`,
  `cameras-new-probe`, `cameras-new-save` (mock only), `cameras-import`, `camera-detail`, `users`,
  `users-create`, `system`, `not-found`: the other routes and their states. The add-camera form is
  shown at its login step, its probe step and its save step.
- `settings-*`: each settings section, including the admin-only live pool idle setting and pool
  state table.
- `live-pt-br`, `settings-general-pt-br`: the Portuguese interface, in the `locale` group.
- `signin`: the sign-in screen, signed out.
- `menu-side`, `menu-notify`, `menu-wall-drawer`: the side menu toggle, the notifications menu and the
  wall's camera drawer.
- `account-menu`, `account-signout`, `account-theme-toggle`, `account-avatar-*`, `account-picker`, `account-crop`:
  the account menu (a popover from 640 px, a bottom sheet below, and the Sign out confirmation), the theme toggle,
  the avatar in the header (a design, an uploaded picture), the picker on the account page and the crop after an
  upload. The uploaded picture is answered by the harness (`GET /me/avatar`, a PNG built in the harness).

Each scenario has a `setup` step that clicks what the state needs, and optional:

- `answers`: requests the harness answers itself, for a state such as an empty list or an error. An
  `edit` answer takes the mock's own reply and changes it (an empty list keeps the rest of the reply).
  A `raw` answer sends bytes with a content type (the uploaded picture).
- `avatar`: the avatar value the user's settings hold (`null`, `image`, or `generated:<style>:<seed>`).
- `expect`: a check that runs after the setup, and fails the case when the state does not show what it
  must (see `expectation` below).
- `init` (local storage before the page loads), `locale`, `motion`, `allowStatus` (a status the state
  is meant to show, such as the `503` of the hub-down case) and `centred` (a state card placed on purpose,
  so the space above it is not an `empty-band`).

A scenario added to `SCENARIOS` is picked up by the filters.

## Output

```text
qa-output/
  index.html                       contact sheet: thumbnails, status and issues, failures first
  report.json                      every case, with counts, contrast counts, the limits and the Playwright versions
  reports/<set>.json               the results of one run or shard (all.json or shard-i-of-n.json)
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
- `console-error`: a console error. A `501` is allowed in two cases only: a `GET` of `/events` or `/exports`,
  which the hub does not implement yet (measured on a real hub), and a write, which the harness answers
  `501` itself. Any other `501` is reported. A scenario may allow a status its state shows (the `503` of the
  hub-down case). On the sign-in screen a `401` for the account
  check is allowed too. A `404` from a camera's `capture` route is allowed: the mock answers it while no
  recording runs, which is the idle state.
- `focus-not-visible`: the focused element is hidden or outside the viewport.
- `scrolls-when-fits`: the page scrolls although its content ends within the window (the bottom padding
  included). The warning gives both heights, so a page that is long by design is told apart from one that is not.
- `nav-clipped`: at 1024 px and wider the side menu holds more than its box (its items scroll out of sight), or
  its last item ends below the window. The footer (Settings, System) must stay in view.
- `expectation`: a state that must show something does not. The record-error scenario needs the
  recording failure as an alert, visible on the screen with its message. The empty-clip, empty-media,
  empty-live and hub-503 scenarios need their text on the screen (and the Try again button for the 503).
  The offline camera needs its offline badge and overlay, no LIVE pill, and a video that does not
  advance over 1.5 s. A missing text fails the case; the harness never passes a state it did not see.
  A floating pad that was never moved starts inside the video picture, not over the side menu; where the
  screen shows the pad docked (below 768 px, or a short picture), there is no floating pad to place.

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
- `low-contrast`: text is below the WCAG AA ratio (4.5:1 for normal text, 3:1 for large text) against the
  solid colour behind it, with the backgrounds of its ancestors blended in. Read from the CSS.
- `low-contrast-pixels`: the same ratio for text that has a picture (video, image, canvas) under any part
  of its box, or a gradient or image in an ancestor (the wall's name bar, the transport bar over video).
  The ratio is read from the screenshot, the pixels behind the text box as they were drawn. Glyph pixels
  (within 24 levels of the text colour) are left out; the ratio is the worst tenth of the rest, so one
  bright patch in a dark box does not hide a dark one. When a box holds only glyph-like pixels, all its
  pixels are used. A picture never exempts text: the screenshot decides, including UI chrome over video.

Exempt text is not measured and is counted by kind, per case and in the summary (`contrast` in
`report.json` and the contact sheet header):

- `behind-modal`: text outside an open modal dialog (`role="dialog"` with `aria-modal`). The dialog dims the page behind it
  by design, and that page is inert while the dialog is open.
- `dimmed`: text under an element with `opacity` below 1;
- `disabled`: text in a `disabled` or `aria-disabled="true"` control (WCAG exempts inactive controls);
- `aria-hidden`: text hidden from assistive technology;
- `closed-details`: text inside a closed `<details>`, which is not painted (only its summary is measured);
- `covered`: text under an opaque surface painted above it (a drawer, an opaque overlay), which is not on the
  screen at that point. A translucent overlay does not count: the pixels behind it are sampled.

The contrast counts also give `measured` (solid CSS checks) and `sampled` (pixel checks) totals, and
`unsampled` for a box that had no pixels inside the screenshot.
- `small-target`: below 1024 px, a button, field, select or link is smaller than 44 px in either direction.
  The size is the layout size (`offsetWidth`, `offsetHeight`), not the drawn box: the `reveal` entrance
  animation scales a control to 0.98 for 0.18 s, which made a 44 px button read as 43 px.
  The timeline markers are the exception: they are 24 px icons, measured against the WCAG 2.2 AA minimum of
  24 px, because a 44 px box would overlap the next marker at phone width. Visually hidden inputs
  (`sr-only`) are skipped: their visible label is measured instead.

Each kind keeps its first 12 warnings in a case; the report says how many were left out.
The `reports/` directory keeps the case results of each run; `report.json` at the top of the output
directory merges them.

Heuristics can be wrong. A tall empty area is sometimes the intended design, so read the screenshot
before changing the code. The limits are in `LIMITS` in `qa/visual.mjs`.

## Adding a check

The page-side checks are the `measure` function in `qa/visual.mjs`. It runs in the page after each case
settles, receives `LIMITS` as its argument and returns plain data; `runCase` turns that data into issues
and warnings. The function is sent to the browser as text, so it must not use anything from the module
outside its argument. Keep a new rule to a measurement that a person could also verify on the screenshot.
