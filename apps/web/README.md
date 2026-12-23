# Web interface

## Contents

- [Features](#features)
  - [Accounts and sign-in](#accounts-and-sign-in)
  - [Users (admin)](#users-admin)
  - [Cameras (admin)](#cameras-admin)
  - [Live grid (/)](#live-grid-)
  - [Sound](#sound)
  - [Camera page (/camera/{id})](#camera-page-cameraid)
  - [Clip titles](#clip-titles)
  - [Media page (/media)](#media-page-media)
  - [Events and exports](#events-and-exports)
  - [Notifications](#notifications)
  - [Side menu, themes and shell](#side-menu-themes-and-shell)
  - [Account menu and avatars](#account-menu-and-avatars)
  - [Animations](#animations)
- [Pages](#pages)
- [Languages](#languages)
- [Develop](#develop)
  - [Mock mode](#mock-mode)
  - [Visual QA harness](#visual-qa-harness)
  - [API types](#api-types)
- [Build and serve](#build-and-serve)
- [Import configuration](#import-configuration)
- [Hub dependencies](#hub-dependencies)
- [Planned, not built](#planned-not-built)
- [Contract gaps (hub.openapi.yaml 0.9.0)](#contract-gaps-hubopenapiyaml-090)
- [Status](#status)
- [Continuous integration](#continuous-integration)
- [License](#license)

The Picket NVR web interface, built with TypeScript, React, Vite and Tailwind. The hub
serves the production build.

Part of Picket NVR. See [docs/architecture.md](../../docs/architecture.md).

## Features

### Accounts and sign-in

- First-run setup: the setup token from the hub's data directory, plus the first admin's
  user name, e-mail, display name and password. The hub signs the new admin in.
- Sign-in with the hub's cookie session. Unsafe requests carry the per-session token in
  `X-CSRF-Token`. The token stays in memory and is read again from `GET /me` after a reload.
- Sign-up from the sign-in page while the hub's registration setting is `approval`. The
  page always ends on "Waiting for approval", because the hub gives the same answer whether
  or not the name or e-mail is taken. A pending account cannot sign in.
- Forced password change: a session in state `password_change_required` (new account, reset
  password) shows only the change form and sign-out.
- Recent sign-in. When the hub refuses an admin change with `recent_sign_in_required`, a
  dialog asks for the password, calls `POST /session/reauth` and repeats the request once
  (`src/components/ReauthDialog.tsx`, `request` in `src/api/client.ts`).
- The one-time code step (TOTP) is not built. The page says so and offers sign-out.

### Account menu and avatars

- The header holds the notification bell, the theme button and the account button
  (`src/views/ShellView.tsx`). The account button shows the user's avatar and name.
- The account menu (`src/components/AccountMenu.tsx`) starts with the name and roles and lists Account,
  Appearance, Settings (admins only), Notifications, a separator and Sign out. Below 640 px it is a bottom
  sheet; from 640 px it is a popover under the button. Arrow keys move between the items, Escape closes it
  and returns focus to the button.
- Sign out in the menu opens a modal confirmation (`SignOutDialog`, title "Sign out of Picket?"). Cancel has
  the focus when it opens; Escape and Cancel close it; only its Sign out button ends the session.
- Avatars (`src/lib/avatar.ts`, `src/components/Avatar.tsx`, `src/components/AvatarPicker.tsx`): a `null`
  avatar is the default design, generated from the user id; a generated design is saved as
  `generated:<style>:<seed>` in the `avatar` field of `PUT /me/settings`, so no image is kept for it. The
  styles are mosaic, shapes, rings and orb; the picker offers the default and 11 designs, and Shuffle draws
  another set. Nothing is saved until a design is chosen.
- An uploaded picture is cropped in the browser (`src/components/AvatarCrop.tsx`, `src/lib/avatar-crop.ts`):
  drag, pinch or the zoom slider, arrow keys to move, + and - to zoom. The crop is a 256 px square, encoded as
  WebP or JPEG and kept at 256 KB or less, and stored with `PUT /me/avatar`. `GET /me/avatar` returns it to
  the user; `GET /users/{user_id}/avatar` returns it to admins.

### Users (admin)

List with status and role filters, a badge for accounts waiting for approval, create,
approve with a role and camera grants, reject, change role, disable and enable, reset
password, end sessions, camera grants and delete. The hub's refusals (last active admin,
taken name or e-mail, common password) are shown in plain words. The page offers the roles
`viewer` and `admin` and the grants "Live" (`view_live`) and "Recordings" (`view_archive`),
the ones the hub accepts today. An admin sees every camera without grants.

### Cameras (admin)

- Add-camera wizard: name and ID, address, a login or "use the login of camera X", probe,
  a stream test on the storage node, the 24/7 profile and save. An address typed without a port
  offers "Find ports", which lists the camera ports open on that host and fills in `host:port`
  when an ONVIF port answers. A save without a port is refused with a plain sentence, and the
  wizard stays open so the address can be fixed. The stream test is kept per profile: a failed
  main test does not block saving with the sub profile.
- On the camera page: edit the name, profile, PTZ behavior and address, replace the login, and remove the camera. The
  page does not know the stored address, so a host change shows the login fields only after the hub
  refuses the save with `login_required`; a port or path change needs no login. The hub does not return
  the stored `ptz_profile` (admins get it when the storage node reports one). The select shows that value;
  without one it starts at "No change". The form sends `ptz_profile` only when the choice differs from the
  stored value.
  Removal keeps the footage under retention, and the confirmation says so.
- Import from TOML (see "Import configuration").
- The login is write-only. It goes with the probe, the test and the save, is shown nowhere,
  and is cleared once sent, so a retry asks for it again.
- A `207` answer is shown per node as accepted, refused or unreachable. A partial result is
  never reported as success.

### Live grid (`/`)

- One tile per camera the user may watch (`view_live`). Each tile creates a live session
  (`POST /cameras/{id}/live`) and deletes it when the tile unmounts.
- Video plays with Media Source Extensions from the session's `live.mp4` (`src/lib/mse.ts`).
  It detects the end of the cached GOP burst when buffered growth returns near real-time over
  a 100 ms window, with a one-second startup cap. It then seeks once to one second behind the
  newest frame when it is more than 1.5 seconds behind. Later drift jumps when it exceeds three
  seconds. During an SD to HD handoff, `LiveView` owns the HD alignment seek; the HD MSE pipeline
  suppresses automatic seeks until the handoff finishes.
- HLS (hls.js) plays the session's `index.m3u8` instead when the browser has no MSE, the
  codec is not H.264, the stream fails before it starts, or it fails again after three
  reconnects.
- A failed stream is rebuilt with backoff. A refused one gets a new session.
- Each tile shows the camera's state (`capturing`, `stale` or `offline`). A Move button opens
  the PTZ pad when the camera has PTZ and the user holds the `ptz` action.
- A single camera in the classic and workspace layouts is sized by the window height: its width is capped
  at 16:9 of the height left under the header and the page padding, and the tile is centred, so the page
  does not scroll (`src/styles/layouts.css`, the `ul.tile-grid > li:only-child` rules).

### Sound

- One camera at a time has sound. The choice (camera and volume) is kept in this browser
  under `picket.audio`, is shared between tabs, and is cleared at sign-in and sign-out.
  Every other player stays muted.
- The sound icon sits at the bottom right of each live and recorded picture. Muted, it is
  dim. With sound on, it fades after 2.5 s without pointer movement, comes back on hover, and
  shows a volume slider with the percentage.
- When the browser blocks sound before a user gesture, the icon says so. The next click or
  key press on the page turns sound on.
- Sound needs an AAC track in the stream. The player adds the `mp4a.40.2` codec to the source
  buffer only when the initial segment carries an audio track (`audioCodec` in
  `src/lib/mse.ts`). See "Contract gaps" for the live stream.
- Clips use the browser's own controls, which include sound.

### Camera page (`/camera/{id}`)

The page has a header with the camera name and its state, the player, the day controls, the
timeline, the transport row, the PTZ pad when available, and Recent clips.

**Player.** The live picture shows a LIVE badge. A recording shows PLAYBACK. While a manual
recording runs, a REC dot shows in the picture's top right corner.

**Timeline window** (`src/lib/window.ts`).

- The bar starts at midnight two days before the day under its right edge. Yesterday and the
  day before are always shown in full, and today is shown up to now.
- Its right edge follows the present by four hours. That part is the future: hatched and
  empty.
- Drag the bar to pan. Arrow keys past its edges pan too. The day buttons move by a day. A
  day picked in the date box puts that day's end plus four hours at the right, never past the
  present edge. Reaching the present follows it again, and Today returns to it. A pan reaches
  back 60 days at most.
- The bar is 27 px high. It has an hour scale whose labels thin out as the bar narrows, day
  boundaries with the date, and a time readout under the pointer or the keyboard cursor.
  Recorded, uncertain and gap colours have a legend.
- A click on the bar plays from that time. The future cannot be played.
- Keys with the bar focused: arrows move 1 min, Shift with arrows moves 10 min, Page Up and
  Page Down move 1 h, Home and End go to the span's start and to the latest playable second,
  and Enter or Space plays from the cursor.

**Markers.** Clips and events show as 24 px squares above the bar, all the same size, with the
icon of their kind. A manual clip has an accent border. An hour shows under a marker when there
is room. A count badge marks a group. Hovering shows the range and what it is. Clips up to five
minutes apart form one marker, and short clips (two minutes or less) up to ten minutes apart
do too. Markers of expired footage are dimmed.

**Transport.**

- Play or pause. Step back and forward by the step: 10 s, 1 min (the default), 10 min, 1 h, or
  a typed length such as `45s`, `5m` or `2h` (1 s to 24 h). Forward is disabled on the live
  picture.
- Speed of 0.5x, 1x, 1.5x, 2x or 4x for recordings. The live picture always plays at 1x.
- A typed time to go to, such as `14:05` or `14:05:30`, in the instance time zone.
- The Record control, centred in the free space, then Go live, and the `?` button that lists
  the keys.

**Recording** (manual capture, `src/components/CaptureControl.tsx`, `src/lib/capture.ts`).

- Record starts a recording of the camera's main stream for the length chosen in the menu:
  5min, 15min, 30min, 1h, 1h 30min, 3h or Custom. The menu starts on the instance default length
  (30min unless an admin changed it; a length not in the menu starts as Custom). A custom length
  is a whole number of seconds or minutes from 5 s to 8 h. The user needs the live grant on
  the camera.
- The server holds the deadline. While a recording runs, the page asks for its state every 10 s
  and shows the time left as a countdown, such as `-1:30:00`. While none runs, the page asks once
  when the control opens and again when the tab comes back to the front. It does not poll.
- While recording, the button reads Recording and a click stops it. The menu gives way to the
  countdown. The fill and the REC dot pulse together every 1.6 s, a ring grows from the dot on
  each pulse, and a sheen crosses the label about every 3 s. With the recording animation switch
  off the indicator stays, static, and the menu and countdown swap without moving.
- Stopping keeps the parts already saved, and the note says so. Notes appear in a popup under
  the control for 12 s. A click keeps the note, and a click elsewhere or Escape closes it.
- Two arrangements exist. `button-first` (the project default) keeps the button on the left
  and the menu on its right. The menu leaves downwards and the countdown comes from above.
  `select-first` puts the menu on the left and the button on its right. On start, the button
  slides left into the menu's place, and the countdown takes the right side.
- The default is `RECORD_LAYOUT` in `src/lib/capture.ts`. To try the other layout in one
  browser, run `localStorage.setItem('picket.record.layout', 'select-first')` in the console
  and reload. Remove the key to go back.

**Playing a recording.** The archive plays through `/cameras/{id}/playlist?from&to` (HLS, from
the 24/7 sub stream). The player starts at the requested instant: it seeks to that time's offset in
the playlist, measured from the wall-clock time of the first fragment, and the offset is capped at the
playlist length. When the stream is rebuilt after a failure, the player resumes at the last wall-clock
time it reported outside a seek. The position label shows the wall-clock time from the playlist. Stepping
forward into the present returns to live.

**Audio runs.** A playlist covers one audio run: complete audio, or video only. Within a run the
sound control works as usual. A video-only run shows the note "No audio in this stretch" over the
player and disables the sound control; the picture still plays. The note is read from the audio
tracks the init segment declares (hls.js `BUFFER_CODECS`: `audio` or `audiovideo`). When a run ends
and its playlist carries `#EXT-X-PICKET-NEXT:<ISO-8601 UTC>`, the player asks the camera page to
start the next run at that wall-clock time, and the playback state (playing or paused) carries over.
The tag is read from the playlist text in `LEVEL_LOADED` (`src/lib/archiveRun.ts`, `parseNextTag`);
a playlist without it ends as before, and a NEXT that is not after the run's start is ignored so
the player cannot loop. Live streams never continue this way. The timeline draws recorded time whose
interval has `audio_complete: false` as a thin muted lane under the bar, with a crossed speaker mark where
each stretch starts, and a "no audio" legend entry (`src/components/CoverageBar.tsx`); a missing flag
counts as complete audio, and `null` (no audio track, played video-only by the hub) counts as incomplete.

**Playing a clip.** A marker or a click on a clip plays the clip file itself, the main stream
in full HD (FHD), with its sound and the browser's controls. Stepping inside the clip stays on
the file. Past its ends, the recording takes over.

**Keys.**

- Left and right step by the chosen step. `j` and `l` move 10 s. `k` or Space plays or pauses.
  `g` goes live. `f` toggles full screen.
- The keys are ignored while a form control, a button or the timeline has focus.

**Time zone.** Times, day boundaries and typed times use the instance time zone that an admin sets
under Settings, General, Instance time (`time_zone` in the appearance, UTC by default). Until the
hub answers, or when this browser does not know the zone, the browser's own zone applies. Requests
to the hub use UTC.

**PTZ pad** (`src/components/PtzControl.tsx`, `src/lib/ptz.ts`, `src/lib/float.ts`).

- The pad shows when the camera reports PTZ and the user holds the `ptz` action. Zoom buttons
  show when the camera reports zoom. Presets (from `GET /cameras/{id}/presets`) show when the
  camera reports them. Recalling a preset sends `recall_preset`.
- "Save current position" posts the typed name (trimmed, 1 to 100 characters) to
  `POST /cameras/{id}/presets`; each preset has a Delete action (`DELETE /cameras/{id}/presets/{preset_id}`).
  Both show only to a user with the `ptz` action. A refusal, such as a full preset list, shows in the panel.
- A press sends one move at speed 0.25 for 800 ms (`duration_ms`). The camera stops by itself.
  The Stop button sends `stop`. Releasing the press sends nothing.
- Each press needs a control lease (`POST /cameras/{id}/ptz/control`), which the page renews
  before it expires. Each command carries an increasing sequence, so a delayed command cannot
  restart movement after a stop or after another controller.
- A lease that lapsed or was taken is taken again once, and the press is sent again.
- A camera held by another user answers 409 `ptz_control_held`. The pad says how many seconds
  to wait, from `Retry-After`.
- Shift with the arrow keys pans and tilts. Shift with Page Up and Page Down zooms.
- The pad floats over the page by default. Dock puts it under the timeline. Float returns it
  to the page. Keep open (pin) stops it from hiding. Hide hides it at once.
- Below 768 px the pad is always docked, whatever the stored choice, and Float and Dock are not
  shown, so the pad does not cover the clips or the timeline. The stored choice applies again on a
  wider screen.
- A floating pad hides after 12 s when it was not used and 25 s after its last use. It waits
  while the pointer is on it. A hidden pad leaves a PTZ tab on the window edge it sat closest
  to. In the workspace layout, choosing the PTZ tab shows a hidden floating pad again. The tab
  also holds a short note and a Dock button, so it is never empty. A docked pad shows in the tab.
- Below 640 px the docked pad sits in a three-track grid (`.ptz-row[data-side]` and `.ptz-pad`,
  `src/styles/index.css`): right, centre or left, with the other tracks kept empty. The toggle in the pad header
  cycles right, centre, left, and the choice is stored as JSON under `picket.ptz.dock.<userId>`
  (`src/lib/ptz-dock.ts`). With no choice the pad starts on the right, or in the centre when the free width is
  under 310 px (a 360 px screen). Saved presets stay in the pad's flow, on a row below it.
- A floating pad moves by its header. It snaps to the corners, the bottom centre and the side
  middles of the page area, and to the window's left corner and middle when dropped close to
  one. It resizes from its left and right sides, from 140 to 360 px. The choices stay on this
  device (`picket.ptz.view`).
- The speed slider exists in code and is off (`SPEED_CONTROL`).
- A 501 answer shows "Not available yet" and removes the pad. A 403 says the account may not
  move the camera. A 503 says the vision node cannot be reached.

**Recent clips.**

- The camera's clips from the last week, newest first, six shown. A filter offers All, Manual,
  Motion and Scheduled. A link opens the Media page for this camera. The list refreshes each
  minute.
- Each row has a still picture, the heading (see "Clip titles"), and a detail line such as
  `1min · manual · by <name>`. The line shows the length, the kind, who made the clip (`by
  Vision`, `by system`), and the export state or `footage expired` when it applies.
- Play plays a clip file in the row, with the browser's controls and its sound. An event with no
  clip file plays the recording from the event's start. Download saves a file that exists.
- Still pictures are taken in the browser from the first half second of the clip file, when the
  row is near the screen. At most two are taken at a time. They stay for the page's life. Nothing
  is transcoded.

### Clip titles

Titles read `Cam01 · Sun, 22/11/2026, 09:22:34am · FHD` (`stampOf` and `clipHeading` in
`src/lib/clips.ts`):

- the camera, with `Camera 01` shortened to `Cam01` (other names stay as written),
- the start in the viewer's time zone: weekday, day/month/year, and a 12-hour clock with a
  lowercase `am` or `pm` (Portuguese uses a 24-hour clock). The layout is built by hand so it stays
  the same; only the weekday name follows the language,
- the quality: `FHD` for the main stream, `SD` for the sub stream. Events without a clip file
  have no quality part.

Each clip file names who made it: a user (the name, or `a removed user`), `Vision` for a
detection, `system`, or `unknown` for recordings made before the hub kept the name.

### Media page (`/media`)

- Clip files of every camera the account may see, newest first, grouped as Today, Yesterday
  and then by date.
- Filters: cameras (also `?camera=ID` from a camera page), type (All, Manual, Motion, 24/7) and period
  (last 24 hours, last 7 days (the default), last 30 days). The page shows 24 cards and a Show
  more button.
- A card plays in place. Only one card plays at a time.
- 24/7 recording (`src/lib/continuous.ts`): one coverage request per camera with `view_archive`,
  cut into hours of the instance time zone. An hour card plays the hub's HLS playlist for that
  hour and takes its picture from the hour's first segment. It is marked `24/7 · SD` and the type
  filter has a `24/7 recording` entry. Its `Open in timeline` link goes to
  `/camera/{id}?at=<hour start, UTC>`; the camera page plays the recording from there once its
  clip markers are loaded, and ignores a time in the future.
- Layout: under each day's clips, in a folding row, with a `Show 24/7` toggle kept in
  `localStorage` (`picket.media.show247`). Setting `localStorage['picket.dev.continuousLayout']`
  to `tab` moves the hours to a tab of their own instead, for comparison during development.
- Access follows the grants. `view_archive` shows all of a camera's clips. `view_live` shows the
  last 24 hours and the page marks such cameras "24 h". An admin holds both. A camera with
  neither is not listed. The hub enforces the limit.

### Events and exports

- `/events`: events with camera and severity (alert, detection, motion) filters.
- `/exports`: export jobs with their state, size and the quota in use, and a download link for
  ready jobs. Starting an export is not built, and the page says so.

### Notifications

Off by default, switched on per browser from the bell in the header or Settings, Notifications.
The switch is stored in `localStorage` per user (`picket.notify.<user id>`); the browser
permission is read live from `Notification.permission` and the Permissions API, so a reset in
the browser's site settings is seen at once. The first turn-on calls
`Notification.requestPermission()` from the click; later turn-ons reuse a granted permission
without a prompt, and a reset permission is asked for again.

While the switch is on, `src/lib/notify/engine.ts` polls every 30 s (browsers stretch this to
about a minute in a background tab): `GET /cameras`, plus `GET /cameras/{id}/capture` for up to
16 cameras when manual recordings are watched, and, for an admin with an admin category on,
`GET /health/overview` and `GET /users?status=pending`. One tab per browser polls, chosen with
the Web Locks API.
`src/lib/notify/rules.ts` compares each answer with the previous one: the first answer is a
baseline, a down state must hold for two polls, a "back" notice follows only a shown "down",
and sessions this browser started are not announced. The account's categories, camera filter
and quiet hours (`/me/notifications`) then choose what is shown. A page in front shows an
in-page message when `browser.toast` is on; otherwise `public/sw.js`, a service worker that
caches nothing, shows a system notification and opens the right page on click. Each system
notification gets its own browser tag (`picket:<key>:<unique>`), so a browser lists it as new
instead of replacing an earlier one; `<key>` is the notice's `tag` in `rules.ts`.

### Side menu, themes and shell

- From 1024 px a button at the top left collapses the menu to an icon rail, or hides it and brings
  it back. The Appearance page under Settings offers the same choice as three radio buttons: Full,
  Icons only and Hidden. The choice is kept per user in this browser (`src/lib/sidebar.ts`).
- Below 1024 px the menu is an off-canvas drawer, opened by the button in the top bar. Escape or a
  tap on the dimmed page closes it, Tab stays inside it, focus returns to the button, and choosing
  a page closes it (`src/components/Shell.tsx`).
- The theme button in the top bar (`toggleTheme` in `src/hooks/useShell.ts`) saves `light` from a dark theme
  and `graphite` from `light`. It is disabled when the instance locks the appearance.
- Themes: graphite (dark, default), amoled, light, and the palettes the instance defines. The user's
  theme is saved with `PUT /me/settings`; the instance default and the lock come from
  `GET /settings/appearance`. A locked instance disables the user's choice. The OS setting decides
  only until the hub answers. `src/appearance/resolve.ts` picks the values; `src/styles/index.css`
  maps the `--tok-*` variables that the provider writes onto the names the components use.
  Scale applies as a font-size percentage on `<html>`.
- Density: `comfortable` (the spacing the interface has always had) or `compact`. The user's choice is
  `density` in `PUT /me/settings` (null follows the instance); the instance default is
  `default_density` in `GET`/`PUT /settings/appearance`. A locked instance disables the user's choice
  and applies the instance default. `resolve.ts` picks the value and the provider sets `data-density`
  on `<html>`. `src/styles/index.css` defines the density tokens (`--space-1` to `--space-4`,
  `--control-h`, `--radius`, `--btn-px`, `--btn-gap`, `--field-px`) and the shared classes (`.btn`,
  `.field`, `.tile-grid`, the shell header and side menu) read them; components do not fork by density.
  `public/appearance-boot.js` applies the cached density before the bundle loads.
- Layout: `classic` (the stacked pages the interface has always had), `workspace` or `wall`. The user's choice
  is `layout` in `PUT /me/settings` (null follows the instance); the instance default is `default_layout`.
  `resolve.ts` picks the value and the provider sets `data-layout` on `<html>`. The layouts are CSS-first
  (`src/styles/layouts.css`) and share the same data and requests as classic; only the camera page and the
  live grid have their own view components. `workspace` keeps the navigation in a top bar, promotes the first
  live tile on the live page (focus wall, no remount), and puts clips, PTZ and details in a side panel on the
  camera page. The side panel folds to a rail with a toggle on its edge, which gives the picture the width;
  the choice is kept per user in this browser (`src/lib/side-panel.ts`). Without a choice the panel opens from
  1280 px wide. `wall` runs the video full screen with the header and controls hidden until pointer or focus
  activity (Escape hides them, or closes the clips and PTZ drawer first). Phones (below 640px) always use classic. The Side menu setting is disabled where the menu is
  not the sidebar: in the workspace layout (a top bar), and below 1024 px (a drawer). Phones always draw classic.
  The wall layout implies compact spacing when the user has no density of their own. A locked instance applies
  the instance layout.
- Settings > Appearance, admin: the instance theme, text size, density, page layout, a custom accent, the lock, and up
  to 8 palettes with 10 colors each (`src/pages/InstanceAppearanceSettings.tsx`). The palette editor
  saves the whole list with `PUT /settings/appearance`. When the hub refuses a color for contrast, the
  message appears next to the token it names; the form keeps the draft so the color can be corrected.
- The shell wraps every page. The nav lists only the areas the signed-in role may use. The top bar holds
  the bell, the theme button and the account menu at every width; Sign out is in the account menu.
- Tables stack into cards below 640 px. Mark a table `table-stack` and give each cell a
  `data-label` (`src/styles/index.css`); every list table uses this one pattern.
- Player, PTZ and transport controls use the `hit` class: 44 px on phones and touch screens.
- Usable at phone width (360 px): checked by the overflow sweep below.

### Animations

- The logo in the top bar is the generated tab icon, inlined. Its eye glances, blinks and changes
  its pupil at random, at the instance's `brand_pace` (`PACES` in `src/lib/eye/scheduler.ts`; normal
  by default). The movements are a port of `tools/brand/eyegen.py`. requestAnimationFrame
  runs only during an action, and nothing runs while the tab is hidden. With brand motion off the
  eye rests and the tab icon is the `-static` copy.
- Three categories: `brand` (the eye), `recording` (the REC indicator and the record control's
  swap; the indicator stays visible and static when off) and `interface` (panel transitions).
  `src/lib/motion.ts` resolves the instance switches, the user's overrides, the
  `prefers-reduced-motion` media query and the admin test mode into `data-motion-brand`,
  `-recording` and `-interface` on the root element; the CSS follows those attributes only. The
  media query turns a switch off only for the categories set to follow it (`follow_system`, none
  by default), and only while the user left the switch on Default. Before the attributes are set,
  the media query alone decides. The order is in
  [docs/design.md](../../docs/design.md#animation-settings).
- Settings, Appearance: admins set the switches for everyone, the categories that follow the
  system's reduced-motion setting and whether users may change them; each user may override what
  is on (Default, On, Off) and choose whether to follow their system (Default, Yes, No). The card
  notes when the browser reports a reduced-motion request. Admins also get a test panel for this
  browser only (`localStorage` key `picket.motion.test`, cleared on sign-out): force switches on,
  shorten the pauses between eye actions, and play an action now. A banner shows while it is on.
  Admins also set the logo eye pace (`brand_pace`: calm, normal or lively) in the same card.

## Pages

| Route | Page | Roles | Hub routes it reads |
| --- | --- | --- | --- |
| `/` | Live grid | all | `GET /cameras`, `POST /cameras/{id}/live`, `DELETE /live-sessions/{id}` |
| `/recordings`, `/recordings/*` | Redirect to `/` (Live); the camera page holds the recordings | all | none |
| `/camera/{id}` | Camera page: player, timeline, transport, recording, PTZ, Recent clips | all | `GET /cameras/{id}`, `/coverage`, `/playlist`, `/live`, `GET /cameras/{id}/clips`, `POST`, `GET`, `DELETE /cameras/{id}/capture`, `GET /events`, `GET /exports`, `POST /cameras/{id}/ptz/control`, `POST /cameras/{id}/ptz`, `GET /cameras/{id}/presets` |
| `/media` | Clip files of every camera you may open, newest first, by day. A card plays in place | all | `GET /cameras`, `GET /cameras/{id}/clips`, `GET /media/{id}` |
| `/events` | Events with camera and severity filters | all | `GET /events` |
| `/exports` | Export jobs, quota, download link | all | `GET /exports`, `GET /exports/{id}/download` |
| `/cameras`, `/cameras/{id}` | Camera list and detail; admins also edit name, profile and login, and remove the camera | admin, operator | `GET /cameras`, `PATCH /cameras/{id}`, `PUT /cameras/{id}/credentials`, `DELETE /cameras/{id}?keep_footage=true` |
| `/cameras/import` | Import cameras from TOML: preview, merge or replace, per-camera results | admin | `GET /cameras`, `GET /nodes`, `POST /cameras`, `PATCH /cameras/{id}`, `DELETE /cameras/{id}?keep_footage=true` |
| `/cameras/new` | Add-camera wizard: port discovery, probe, stream test, 24/7 profile, save | admin | `GET /nodes`, `POST /cameras/discover`, `POST /cameras/probe`, `POST /cameras/test`, `POST /cameras` |
| `/users` | Users: filters, approval queue, create, role, status, password reset, sessions, grants, delete | admin | `/users`, `/users/{id}/*`, `/grants` |
| `/settings/general` | Account and version | admin, operator | `GET /about`, `GET /me` |
| `/settings/storage` | Free space against the reserve | admin, operator | `GET /health/overview` |
| `/settings/notifications` | This browser's notification switch, categories, cameras, quiet hours, in-page messages | all | `GET`, `PUT /me/notifications`, `GET /cameras` |
| `/settings/appearance` | Theme and density (account, instance default), side menu choice, animations; admins also set the instance text size, density, accent, lock, palettes and animations | all | `GET`, `PUT /settings/appearance`, `GET`, `PUT /me/settings` |
| `/settings/account` | Change your password | all | `PUT /me/password` |
| `/settings/sign-up` | Sign-up on (with approval) or off | admin | `GET`, `PUT /settings/registration` |
| `/settings/nodes` | Node registry | admin | `GET /nodes` |
| `/system` | Hub readiness, nodes, free space, camera health | admin, operator | `GET /health`, `/health/overview`, `/about` |

Roles follow `x-access` in the hub contract. A direct link to a page the role may not use
shows "Not found" and does not call the hub. The hub still checks every request. The nav
filter is a convenience, not the protection.

When the hub answers a route with 501, the page shows "Not available yet" and what the page
will do once the hub offers it. It never shows a success for work the hub did not do. A 403 or
a 5xx shows the hub's message as an error.

## Languages

The interface ships in English and Brazilian Portuguese (`pt-BR`). The shown language is the first of these that is set: the signed-in user's language (`UserSettings.language`), the instance default (`Appearance.default_language`), the language this browser showed last (`localStorage` key `picket.locale`, which also serves the sign-in page), and the browser language (any language starting with `pt` gives `pt-BR`, anything else English). Settings > Appearance saves the user's choice to the account; an admin sets the instance default under Settings > General. The document `lang` follows the shown language.

Messages live in `src/i18n/en.ts`, which defines the keys, and `src/i18n/pt-BR.ts`, typed as `Record<MessageKey, string>`, so a missing Portuguese entry fails the type check. Components call `t('key', { name })` for text, `tp('key', count, vars)` for a count (the catalog holds `key.one` and `key.other`, and `Intl.PluralRules` picks one), or `useT()` when the text must follow a language change while the component stays mounted. `locale()` is the locale for `Intl` calls that show text: `en-GB` for English (day-first dates, 24-hour clock) and `pt-BR`. Calls that only read numbers from a date keep their fixed locale.

The words the hub sends for states, roles, grant actions, export states and detector classes are shown through the maps in `src/i18n/labels.ts`. The maps keep the value itself unchanged; a contract enum that gains a member fails the type check until the map has a key for it, and `labels.test.ts` checks that every key exists in both catalogs. A value a map does not know is shown as it arrives.

`src/i18n/untranslated.test.ts` fails when a page or component types visible English in JSX: text, braces, and label, title, hint or aria attributes. Brand names, units and technical attributes are listed there. The test does not read strings built in plain TypeScript, so such text still goes through `t()`. Hub errors go through `describeHubError` in `src/lib/errors.ts`: a code the map names (`err.code.<code>` keys) shows the translated text, and any other code shows the hub's English message. The TOML parser's own syntax message in the import page stays English.

Decision record: `../../docs/adr/0001-typed-catalogs-and-plural-rules.md`.

## Develop

Needs Node 22.22.2 or newer and npm.

```sh
npm ci
npm run dev        # http://127.0.0.1:5173, proxies /api to the hub on 127.0.0.1:18800
```

`PICKET_HUB=http://host:port npm run dev` points the proxy elsewhere.

Checks, in the order the component check (`ci/check`) runs them. `sh ci/check` runs all four:

```sh
npm run lint
npm run typecheck
npm test           # vitest, once; `npm run test:watch` keeps it running
npm run build      # writes dist/; `npm run preview` serves it
```

### Mock mode

`npm run dev:mock` runs the interface without the hub. A Vite plugin (`mock/plugin.ts`) answers
the part of `/api/v1` the pages use, from memory:

- sign-in, accounts (`mock/accounts.ts`: setup token, sign-up, approval, roles, grants, password
  change, re-auth and the last-admin guard, with the hub's error codes),
- cameras, coverage with gaps, live and archive playlists,
- PTZ on the Garage camera, with three presets and the `duplicate` answer for a repeated command
  ID,
- sample events and exports, which feed the timeline markers and Recent clips,
- simulated camera management,
- the instance appearance and per-user settings, including the animation switches.

Any other route answers 501 "not implemented".

- Sign in as `demo`. The password is printed in the terminal. The sample accounts include one
  waiting for approval. A viewer sees only the cameras it has grants for.
- `PICKET_MOCK_FIRST_RUN=1` starts with no account and prints a setup token.
- `PICKET_MOCK_REAUTH=1` asks for the password before every admin change.
- `PICKET_MOCK_ROLE=viewer` (or `operator`) signs the demo user in with that role. The default
  is `admin`.
- `PICKET_MOCK_UNAVAILABLE=events,exports` answers 501 for the named areas: `events`,
  `exports`, `ptz`, `users`, `nodes`, `health-overview`, `about`, `notifications` and
  `appearance`.
- Camera management: a password of `wrong-password` fails the probe, and an address starting
  with `192.0.2.99` fails the stream test. The ID `partial-demo` gives a `207` with the vision
  node unreachable. Removing `partial-demo` answers `207` with the storage node unreachable, and
  the camera stays. An ID that starts with `pinned` is refused with `409 defined_by_operator`.
- The mock has no clip files (`/cameras/{id}/clips`, `/media/{id}`) and no manual recording
  (`/cameras/{id}/capture`). Those answer 501 there. The Media page has no clips to list, the
  Record control reports a failed request, and clip playback does not run.
- The live and archive playlists need a test video once: `npm run mock:media` (needs FFmpeg).
  The files go to the ignored `mock/media/`.

### Overflow sweep

`ci/overflow-sweep.mjs` opens every route of the mock hub at 360x740 and 390x844, in the graphite,
amoled and light themes, and reports any page that scrolls sideways. It also lists the horizontal
scrollers that clip their content (a table cut off at the edge). It is not part of `ci/check`:
Playwright is not a dependency of this package. Run it against a mock hub:

```sh
npm run dev:mock &                       # keep it running; the default URL is http://127.0.0.1:5173
mkdir -p /tmp/pw && (cd /tmp/pw && npm i --no-audit --no-fund playwright && npx playwright install chromium)
PLAYWRIGHT_MODULE=/tmp/pw/node_modules/playwright/index.mjs node ci/overflow-sweep.mjs > sweep.json
```

Set `PICKET_CHROMIUM` to a Chromium binary to skip the browser download, `PICKET_SWEEP_OUT` to a
directory for one full-page PNG per case, and `PICKET_SWEEP_THEMES` to change the themes. The
script exits 1 when a page overflows, 2 when it cannot start.

### Visual QA harness

`qa/visual.mjs` (`npm run qa:visual`) takes a full-page screenshot of every route and key state for each
layout, theme and viewport, with automatic checks for overflow, errors and focus, and writes a contact sheet
to `qa-output/`. It is not part of `ci/check`; see `qa/README.md` for the options and the read-only rule
against a real hub.

### API types

`src/api/schema.d.ts` is generated from the hub contract
(`contracts/openapi/hub.openapi.yaml`, version 0.9.0) and committed:

```sh
npm run gen:api
```

`CONTRACT=path/to/hub.openapi.yaml` reads another copy of the contract.

## Build and serve

`npm run build` writes the static site to `dist/`. The router uses the URL hash, so the hub
needs no rewrite rules. It serves `dist/` at the site root (`/index.html`, `/assets/*`) next to
`/api/v1`. Point the hub's web directory setting at this folder.

## Import configuration

Replacement skips removals after any failed or partial change. Refresh the camera list and
reconcile the per-camera results before retrying. Successful changes are not rolled back.
Invalid plans send no requests.

`/cameras/import` (admin) takes TOML pasted or loaded from a file, up to 256 KiB and 100
cameras. The text may be a whole node configuration or only `[[camera]]` tables. Other
sections are listed as not read. The preview is a parsed view of the cameras, not the file a
node will hold. The hub sends each node what it needs, and the node writes its own managed
file. Fields of a `[[camera]]` table:

| Field | Meaning |
| --- | --- |
| `id` (required) | Lower case letters, digits and dashes, 32 characters at most. |
| `name` (required) | 1 to 100 characters. |
| `onvif` (required) | Camera address, `host` or `host:port`. `address` works as an alias. No scheme, path or bracketed IPv6 address. |
| `profile` | 24/7 recording profile: `main`, `sub`, `primary` or `secondary`. Absent means `sub` for a new camera and no change for an existing one. |
| `username`, `password` | The camera login, both or neither. Sent once and dropped. |
| `use_login_of` | ID of a camera on the same node whose login to reuse. Not combined with `username`. |
| `storage_node` | Storage node ID. Absent uses the node chosen on the page. |
| `vendor` | Sent when an existing camera is updated; not sent for a new one. |
| `verify` | `false` keeps a camera that is offline now. Absent means true. |

`credential`, `main_path`, `sub_path`, `restreamer_source`, `recording`, `motion`, `detection`
and `zone` belong to the node files. They are ignored with a warning. A new camera needs a
login: its own, `use_login_of`, or one entered on the page for all of them.

With `address` updates on, a camera whose host changes is refused without a login. The page then
asks for one for that camera only, and applies its address with the login in one more request.

```toml
[[camera]]
id = "front-door"
name = "Front door"
onvif = "192.0.2.10:5000"
profile = "sub"
username = "viewer"
password = "change-me"

[[camera]]
id = "garage"
name = "Garage"
onvif = "192.0.2.11:5000"
use_login_of = "front-door"
```

With cameras already on the hub, the page offers two modes. Merge, the default and the
recommended one, adds new cameras and updates the ones with the same ID (name, profile and
vendor). The address changes only when its box is ticked, because the hub does not show
addresses and a change restarts the node's stream relay. Merge leaves the other cameras alone.
Replace also removes the cameras that are not in the text, behind a warning that names them and
a checkbox. The footage stays under retention. Changes go out one camera at a time (additions,
then updates, then removals), and each result is shown, including `207` and node refusals.
Nothing is sent while any camera has an error. Passwords in the text or the login form are not
shown in the preview. They are sent once, and the text and the form are cleared afterwards, so a
retry asks for them again.

[smol-toml](https://www.npmjs.com/package/smol-toml) 1.9.1 does the parsing (BSD-3-Clause,
no dependencies, pinned). TOML has enough edge cases, such as multi-line and escaped strings,
dotted keys and inline tables, that a subset parser written for this page would read some node
files wrongly without saying so.

## Hub dependencies

- Served by the hub build described in its README: sign-in and accounts, cameras and their
  management, live sessions, coverage, archive playlist, PTZ and presets, manual capture, clip
  files and the media relay, the node list, and the settings routes used above.
- Answered with 501 by the hub today: events, exports, the ntfy and test notification routes,
  groups and node settings. The timeline markers and
  the Events and Exports pages show nothing or "Not available yet" until the hub serves them.
  Recent clips and the Media page read clip files and do not need them.

## Planned, not built

- Retention settings (the page is read-only). Notifications with the page closed (Web Push), ntfy.
- Starting exports from a camera's recordings.
- Vision-node assignment in the add-camera wizard.
- The TOTP step. The page explains it and offers sign-out.

## Contract gaps (hub.openapi.yaml 0.9.0)

- Live view. The live session answer is the session's status (`connect_path`) and carries
  `playlist_path`, the HLS playlist. The player takes `playlist_path` and uses `connect_path`
  only when the answer has no `playlist_path` (`liveManifestPath` in
  `src/components/LiveView.tsx`). The `live.mp4` stream is used only when the manifest path ends
  in `index.m3u8`.
- `UserSettings` (`PUT /me/settings`) holds a theme, a scale, a density, the camera layout and animation
  switches, and it refuses other fields. The side menu choice therefore lives in this browser, per user
  (`src/lib/sidebar.ts`). A field for it in the contract would let the choice follow the user
  across devices.
- `EventSource` is `detector`, `motion` or `manual`. There is no scheduled clip. The interface
  maps the three it knows, and a `scheduled` source should the contract add one, to the clip kinds
  Manual, Motion and Scheduled. No data produces Scheduled today. Exports count as manual clips.
- PTZ refusals. A move held by another user answers 409 `ptz_control_held` with `Retry-After`,
  and the pad shows the seconds. The hub README also lists 429 for the rate limit, with
  `Retry-After`. The pad shows the hub's message for that answer and for other refusals.

The archive playlist is HLS with `EXT-X-PROGRAM-DATE-TIME` per segment, as the contract describes
from 0.5.0. The playhead marker takes its wall-clock time from it.

## Status

Checked in headless Chromium against a hub that serves recordings from a physical camera: sign-in,
the camera page, the coverage bar and click-to-play.

Open:

- Firefox and mobile Chrome.
- Live view on a physical camera, including live sound.
- PTZ on a real camera. PTZ has not moved a real camera.
- Manual recording, clip playback and the Media page against a hub with a camera.

The shell and the pages beyond live and recordings are checked by unit tests against a stubbed
hub and by the mock hub. They have not been run against a hub that serves those routes. The
account pages (setup, sign-up, password change, re-auth, Users, sign-up setting) are checked by
unit tests and the mock hub, and they have not run against the hub's account routes yet. The
camera management pages, the removal and the import are checked by unit tests and the mock hub
only. They have not run against the hub's camera routes or a camera. The transport, timeline,
markers and PTZ pad are checked by unit tests and the mock hub. The recording control and the
clip titles are checked by unit tests only.

## Continuous integration

The component check (`ci/check`) runs the install, lint, type-check, tests and the production
build, in that order. The repository check (`tools/check` at the root) calls it. The pipeline
that runs it on the project's runners is kept outside this repository.

## License

AGPL-3.0-or-later. See [LICENSE](../../LICENSE).
