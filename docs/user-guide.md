# User guide

## Contents

- [Before you start](#before-you-start)
- [Sign in](#sign-in)
  - [The header and the account menu](#the-header-and-the-account-menu)
  - [Sign out](#sign-out)
- [First admin setup](#first-admin-setup)
- [Live view](#live-view)
- [Recordings and the timeline](#recordings-and-the-timeline)
  - [Open a camera's recordings](#open-a-cameras-recordings)
  - [The camera page](#the-camera-page)
  - [Use the timeline](#use-the-timeline)
  - [Playback controls](#playback-controls)
- [Manual recording](#manual-recording)
- [Clips](#clips)
  - [Create a clip](#create-a-clip)
  - [Find clips](#find-clips)
  - [Play a clip](#play-a-clip)
  - [Export a clip](#export-a-clip)
  - [Export a time range](#export-a-time-range)
- [Events](#events)
- [PTZ controls and presets](#ptz-controls-and-presets)
- [Cameras](#cameras)
  - [Add a camera](#add-a-camera)
  - [Edit or remove a camera](#edit-or-remove-a-camera)
- [When a camera is offline](#when-a-camera-is-offline)
- [Users](#users)
  - [The user list](#the-user-list)
  - [Create a user](#create-a-user)
  - [Approve or reject a request](#approve-or-reject-a-request)
  - [Change an account](#change-an-account)
- [Sign-up and approval](#sign-up-and-approval)
- [Settings](#settings)
  - [Appearance](#appearance)
    - [Layouts](#layouts)
    - [Text size](#text-size)
  - [Animations](#animations)
  - [Language](#language)
  - [Time zone](#time-zone)
  - [Account](#account)
  - [Notifications](#notifications)
  - [General (admin and operator)](#general-admin-and-operator)
  - [Storage and retention (admin and operator)](#storage-and-retention-admin-and-operator)
  - [Sign-up (admin)](#sign-up-admin)
  - [Nodes (admin)](#nodes-admin)
- [System (admin and operator)](#system-admin-and-operator)
- [Not found](#not-found)

This guide is for people who use the Picket NVR web interface. It explains each page in
the order you are likely to need it. Button and field names are the names on the screen.

Sections marked **not available yet** describe features the hub does not offer today.

## Before you start

You need a web browser, the address of your hub, and an account.

Open the address your administrator gave you. The hub expects HTTPS.

Some pages only show for certain roles. Your role decides what you can see:

| Role | What you can do |
| --- | --- |
| Admin | Everything. Admins see every camera without grants. |
| Viewer | Only the cameras you were given access to, with live view and recordings as granted. |

The **Users** page creates admin and viewer accounts. The hub also has an operator role, which
can see the cameras and the system status. The web interface does not offer it when you create an
account.

The menu only lists pages your role can use.

## Sign in

1. Open the hub address.
2. Type your user name.
3. Type your password.
4. Select **Sign in**.

If you do not have an account and the hub accepts sign-up requests, select **Sign up** on the
sign-in page. See [Sign-up and approval](#sign-up-and-approval).

If your account needs a one-time code, the page says so. The web interface does not support that
step yet, so you cannot finish sign-in with that account there. Ask an admin for help.

If an admin set a temporary password for your account, the hub asks you to choose a new password
before anything else. Enter the current password, then the new password twice, and select
**Change password**. The new password must have at least 12 characters.

To sign out, see [Sign out](#sign-out).

### The header and the account menu

The top right corner of every page has three controls:

- The bell opens your notifications.
- The theme button shows a sun or a moon. It switches the colour theme and saves the choice to your
  account. From a dark theme it switches to **light**. From **light** it switches back to
  **graphite**. The button is disabled when the admin locks the appearance.
- Your picture and your name open the account menu.

The account menu starts with your name and your roles. Its items follow:

- **Account**: your avatar and your password. See [Account](#account).
- **Appearance**: the appearance settings. See [Appearance](#appearance).
- **Settings**: the settings list. Only admins see this item.
- **Notifications**
- **Sign out**, after a separator line. See [Sign out](#sign-out).

Below 640 px wide the menu opens from the bottom of the screen. On a wider screen it opens under the
button. Arrow keys move between the items. Escape closes the menu and returns the focus to the button.
Choosing an item opens its page. A press outside the menu closes it.

### Sign out

Choose **Sign out** in the account menu. A dialog asks **Sign out of Picket?**. Select **Sign out** in
the dialog to end your session. Select **Cancel**, or press Escape, to stay signed in. **Cancel** has
the focus when the dialog opens, so pressing Enter by mistake keeps you signed in. The menu does not
sign you out by itself.

## First admin setup

The first admin is created once, when the hub has no users yet.

1. Open the hub address. The page **Create the first admin** appears.
2. Paste the setup token. The hub wrote it to a file in its data directory. The hub logs the
   path to that file when it starts. Ask the person who installed the hub for the path.
3. Type a **User name**. Use 3 to 32 characters: lowercase letters, digits, dot, dash or
   underscore.
4. Type an **E-mail**.
5. Optional: type a **Display name**.
6. Type a **Password** with at least 12 characters.
7. Select **Create admin**.

The hub signs the new admin in. Keep the setup token private. After the first admin exists, this
page no longer appears.

## Live view

The **Live** page is the start page. It shows one picture for each camera you may watch.

1. Wait a moment. The picture starts after the browser connects to the camera.
2. Read the badge on the camera. The badge shows the camera state. See
   [When a camera is offline](#when-a-camera-is-offline).
3. Select a camera name to open its camera page. Recordings open from there too.
4. Select **Move** to open the pan and tilt pad, if the camera supports it and you may move it.
   See [PTZ controls and presets](#ptz-controls-and-presets).

If the picture cannot load, the page shows the reason. When the problem may go away, the page
says when it will try again.

Sound: each picture has a sound icon at its bottom right corner. Only one picture plays sound at a
time. The other pictures stay muted.

The live picture runs about one second behind the newest frame. This delay is normal.

## Recordings and the timeline

Recordings are the footage the storage node keeps for each camera, around the clock.

### Open a camera's recordings

1. Open the **Live** page.
2. Select the camera name. The camera page opens and plays the live picture.
3. Pick a day in the date box, or select a point on the timeline. The player then plays the recording
   from that time.
4. Select **Go live** to return to the live picture.

### The camera page

The camera page has these parts, from top to bottom, in the Classic layout:

- The camera name and its state.
- The player. A **LIVE** label means the live picture. A **PLAYBACK** label means a recording.
- The day controls: **Earlier by a day**, the date box, and **Later by a day**.
- The timeline bar.
- The playback controls.
- **Recent clips**.

Workspace puts **Clips**, **PTZ** and **Details** in a panel beside the player. Wall shows the video
full screen and opens the same panel from **Clips and PTZ**. See [Layouts](#layouts).

### Use the timeline

The bar always shows the two days before today in full, and today up to the present. Its right edge
runs about four hours past the present. The hatched part on the right is the future. It cannot be
played.

- Select a point on the bar to play from that time.
- Drag the bar to move through time. You can go back 60 days at most.
- Pick a day in the date box to jump to that day.
- Select **Go live** to return to the live picture.

Markers above the bar show clips and events. Hover a marker to see its time range and what it is. A
marker with a number groups several items.

Below the bar, a thin muted line marks recorded time without audio. A small crossed speaker marks where
each such stretch starts. The legend under the bar names the lanes: recorded, no audio, uncertain and
gap.

Times use the instance time zone. An admin sets it in **Settings**, **General**, **Instance time**.
The default is UTC. Requests to the hub use UTC.

### Playback controls

- **Back** and **Forward** move by the step. The step is 10 s, 1 min (the default), 10 min or
  1 h. Choose **Custom** to type a length, such as `45s`, `5m` or `2h`. A custom step is 1 second
  to 24 hours.
- Choose a speed of 0.5x, 1x, 1.5x, 2x or 4x for recordings. The live picture always plays at 1x.
- Type a time, such as `14:05` or `14:05:30`, in the **Go to** box beside **Speed**, then select **Go**.
- Select **?** to see the keyboard shortcuts for this page.

Keyboard shortcuts on the page:

| Key | Action |
| --- | --- |
| Left and right arrows | Step back and forward |
| `j` and `l` | Move 10 s back and forward |
| `k` or Space | Play or pause |
| `g` | Go live |
| `f` | Full screen |

The shortcuts do not work while a form field, a button or the timeline has keyboard focus.

On the timeline, press Tab to reach it. The arrow keys move one minute, with Shift ten minutes. Page Up
and Page Down move one hour. Enter plays from that point.

## Manual recording

A manual recording saves the main stream of a camera for a set time. It creates a clip you can
find later in **Recent clips** and on the **Media** page.

You need the live grant for the camera to start a recording.

1. Open the camera page.
2. Choose a length in the menu next to **Record**. The choices are 5min, 15min, 30min, 1h, 1h 30min, 3h and **Custom**. The menu starts on the
   instance default that an admin sets in **Settings**, **General**, **Instance time** (30min by default).
3. For **Custom**, type a whole number and choose **seconds** or **minutes**. The length must be
   between 5 seconds and 8 hours.
4. Select **Record**. The button changes to **Recording** and a countdown shows the time left.
5. To stop early, select **Recording** again.

The server keeps the deadline. The countdown shows the time left for the recording.

When you stop a recording, the note says that the parts already saved are kept. The note stays
for 12 seconds. Select the note to keep it open. Press Escape or select elsewhere to close it.

## Clips

A clip is a saved part of a camera's footage.

### Create a clip

Make a manual recording. See [Manual recording](#manual-recording). Motion and object
detection do not create clips yet.

### Find clips

Clips appear in two places:

- **Recent clips** on a camera page. It shows the last 7 days for that camera, six at a time,
  newest first. Use the filter to show **All**, **Manual**, **Motion** or **Scheduled** clips.
  Select **All media** to open the Media page for that camera.
- **Media** in the menu. It lists the clips of every camera you may see, grouped by day. Use these
  filters:
  - **Cameras**: choose which cameras to show. **All** and **None** are shortcuts.
  - **Type**: **All types**, **Manual**, **Motion** or **24/7 recording**.
  - **Show 24/7**: shows or hides the 24/7 recording of each day. Your choice is kept in this
    browser.
  - **Period**: **Last 24 hours**, **Last 7 days** (the default) or **Last 30 days**.

  Select **Show more** to see the next 24 clips.

Viewers with only live access see the last 24 hours on the Media page. Those cameras are marked
**24 h**.

Each clip card shows a still picture, a title with the camera, the start time and the quality
(**FHD** for the main stream, **SD** for the sub stream), and the clip type.

Below the clips of each day, a folded **24/7 recording** row holds the continuous recording, one
card per hour. These cards carry a **24/7 · SD** mark on the picture and a coloured edge, a title
such as `cam01 · 26/11/2026 08:00–09:00 · SD · 24/7`, and the recorded minutes with any gaps. An
hour plays as one piece across the recording's internal joins. **Open in timeline** opens the
camera page and plays the recording from the start of that hour. To download part of
the 24/7 recording, use the [**Exports** page](#export-a-time-range). Only viewers with archive access see 24/7 recording.

### Play a clip

Select the play icon on the still picture of the card. Only one card plays at a time. The clip plays
with its sound and the browser's own controls. On a camera page, the **Recent clips** rows have a
**Play** button instead.

### Export a clip

To keep a copy of a clip, select **Download** on the card. The browser saves the clip file.

### Export a time range

The **Exports** page makes one video file from the 24/7 recordings of a camera. You need the **Export** permission on
that camera; administrators have it on every camera.

1. Choose the camera, the start and the end. A range can be up to one hour unless your administrator changed the limit.
2. Select **Export**. The job waits, runs, and then shows **Ready** with its size.
3. Select **Download**. The file stays for one day by default, then expires. **Delete** removes it sooner, and
   **Cancel** stops a job that has not finished.

Stretches without a recording are skipped, so the file can be shorter than the range. The most recent minutes may be
missing, because a recording can be exported only after its segment is closed.

## Events

The **Events** page lists the events of the cameras you may review or play back, newest first, with
camera and severity filters. Select **Open recordings** to play the footage from the start of the event.
Events also appear as markers on the timeline.

An event marks a moment or a range on one camera. To create, review or delete events you need the
**Review** permission on the camera.

1. On the camera page, go to the moment and select **Mark event**. The form opens with the camera and
   the time filled in. You can also open **Events** and fill in the form there.
2. Choose what it shows and the severity. Add an end for a range of up to 24 hours, and a note.
3. Select **Create event**.

Select **Mark reviewed** when you have seen an event. The mark is yours: other users keep their own.
**Not reviewed only** hides the events you have marked. **Delete** removes the event; the recording stays.

Detected motion is not shown in the web interface yet, and object detection is not built, so there are
no motion or detection notifications.

## PTZ controls and presets

PTZ means pan, tilt and zoom. The pad appears only when the camera supports PTZ and your account
may move it. Admins may move every camera that supports PTZ.

1. Open the **Live** page or a camera page.
2. Select **Move** on the camera. The pad opens where the layout shows it (see below).
3. Press a direction button. Pan left, Pan right, Tilt up and Tilt down move the camera.
   Zoom in and Zoom out appear when the camera supports zoom.
4. Select **Stop** to stop the camera at once.

Each press moves the camera for a short fixed time, then the camera stops. If you press faster than
the camera turns, up to two presses wait for their turn. A press in another direction, or **Stop**,
cancels the waiting ones. On some cameras the first tilt after a change of direction takes a few
seconds to show.

Pad controls:

- **Float** moves the pad over the picture. **Dock** puts it under the timeline. The pad floats at
  first, in the top right corner of the video. Below 768 px wide the pad is always under the timeline,
  so Float and Dock are not shown.
- **Keep open** stops the pad from hiding. A floating pad that is not kept open hides by itself: after
  12 seconds if you did not use it, or 25 seconds after your last press. It stays while the pointer is
  on it.
- **Hide** closes the pad. When the pad floats, a small tab stays at the edge of the window so you can
  open it again.

On a phone (below 640 px wide) a docked pad starts at the right edge. Where the screen is too narrow for
the pad and the space beside it, the pad starts in the centre. The button at the top right of the pad
moves it to the centre, then to the left edge, then back to the right edge. Your choice stays in this
browser. The pad keeps its place when you move it, and the empty space beside it stays empty. A camera
with saved presets lists them below the pad.

Where the pad appears: the **Move** button on the Live page opens the pad for that camera. On a camera
page in the Classic layout the pad sits under the timeline. In the Workspace layout it is in the
**PTZ** tab of the side panel. In the Wall layout it is in the **Clips and PTZ** drawer. When the pad
floats in the Workspace layout, the tab says so and offers **Show pad** and **Dock**.

Keyboard: Shift with the arrow keys pans and tilts. Shift with Page Up and Page Down zooms.

Only one user can control a camera at a time. If another user controls it, the pad shows a message
with the number of seconds to wait.

Presets: the **Presets** list shows the presets of the camera. Select a preset name to move the
camera to that position. To save the current position, type a name in the **Preset name** field and select
**Save current position**. To remove a preset, select its delete control (its title is
**Delete preset**). Changing the position of an existing preset is **not available yet**.

An administrator gives a viewer the **PTZ** permission for each camera on the **Users** page, beside
**View live**, **View recordings** and **Export**.

## Cameras

Admins and operators can see the **Cameras** page.

### Add a camera

Only admins can add a camera. The wizard has four steps: **Name and address**, **Camera login**,
**Probe and test** and **Save**. Select **Next** to go forward and **Back** to change an earlier
step.

**Step 1: Name and address.**

- **Name** is the name shown on the screen. Use up to 100 characters.
- **ID** is the short name the system uses. It is filled in from the name. Use lowercase letters,
  digits and dashes. Start with a letter or digit. Use 32 characters at most.
- **Address** is the host name or IP address of the camera, with an optional port, such as
  `camera.example.net` or `camera.example.net:8000`. Do not type a scheme such as `http` or a path.

If the address has no port, select **Find ports**. The page checks the usual camera ports on that
one host. It sends no login. If the camera answers on an ONVIF port, the address is filled in with
that port. If no ONVIF port answers, type the port the camera uses.

**Step 2: Camera login.**

- Select **Enter a login for this camera** and type a **User name** and a **Password**. The hub
  passes the login to the storage node and does not keep it.
- Or select **Use the login of another camera** and choose a camera. The new camera uses that
  camera's login.

**Step 3: Probe and test.**

1. If more than one storage node is available, choose the **Storage node**.
2. Select **Probe camera**. The page shows the streams of the camera, and whether it has PTZ or audio.
3. Choose the **24/7 recording profile**:
   - **Sub, the low profile (about 360p)**, the default for a new camera.
   - **Main, the full profile (about 1080p)**.
4. Select **Test this stream**. The storage node opens the stream and reports the result.

**Next** stays disabled until the stream test for the chosen profile works. A failed test on the
other profile does not block saving.

**Step 4: Save.** The page shows a summary of the name, ID, address, login, storage node and profile.
Select **Save camera**.

After saving, the result shows for each node:

- **Accepted**, when the node accepted the camera.
- **Refused**, when the node refused the camera. The page gives the reason.
- **Not reachable**, when the node could not be contacted.

The result says **Camera added: every node accepted** when all nodes accepted. If only some nodes
accepted, the page says so. Accepted changes are not rolled back. Select **Open camera** or **Back
to cameras**.

If the save fails, the wizard stays open so you can fix the address or the login. The login is
cleared after the save is sent. Go back to step 2 and type it again.

To add several cameras from a file, select **Import configuration**. This is for admins.

### Edit or remove a camera

Admins can change a camera on its page under **Cameras**:

- **Settings**: change the name, the 24/7 recording profile or the PTZ behavior, then select **Save changes**.
  A new profile applies to new recordings only. The storage node tests the stream and keeps the old
  profile if the test fails.
  - **PTZ behavior** offers **Standard (ONVIF)**, where a move runs for the time requested, and **Timed
    steps**. The select shows the stored behavior when the storage node reports one. Without one, it
    starts at **No change**. Choose timed steps only for a camera that drops or ignores PTZ commands sent
    in quick succession, or that turns the same small amount whatever the speed. Each press is then two
    steps of the camera, about a fifth of the picture.
- **Address**: a change of port or path keeps the stored login. A change of host needs the camera
  login, and the page asks for it when the save is refused. The stored login is never sent to a new host.
- **Camera login**: type a new user name and password, then select **Change login**. The stored
  login is never shown.
- **Remove camera...**: opens a confirmation. Select **Remove camera** to confirm. Recordings
  already made stay on the storage node until retention removes them. You can add the camera again
  later.

Operators can see the camera details on the page. They cannot change them.

## When a camera is offline

Read the badge on the Live tile or on the camera page.

| Badge | Meaning |
| --- | --- |
| `offline` | The hub cannot reach the node that records this camera. |
| `stale` | The latest status of the camera is more than one minute old, or missing. |
| `capturing` | The camera is recording. |
| `stalled`, `unreachable`, `stopped`, `unknown` | The node reports this capture state. The text is shown as the node sent it. |

When a camera is offline, check these things in order:

1. Wait a few minutes. Some states clear by themselves.
2. Check that the camera has power and a network connection, and that it answers at its address.
3. Open the camera on the **Cameras** page as an admin or operator. The **State** card shows
   **Last segment** and **Offline since**.
4. Check the **System** page. It lists each node with its state, its last contact and its free space.
5. If the camera login changed, an admin replaces it. See [Edit or remove a camera](#edit-or-remove-a-camera).
6. If the node is listed as unreachable, tell an administrator. The node or its network needs an
   operator on site.

Recordings made before the outage stay available in the timeline. Live view may not start while the
camera is offline.

The camera details page also shows the detection state. Object detection is not built yet, and detected motion is not shown.

## Users

Only admins can see the **Users** page.

### The user list

- Filter by **Role** and **Status**. Statuses are **active**, **pending** and **disabled**.
- Select **Waiting for approval** to see the sign-up requests. The number shows how many are waiting.
- Select **Manage** next to a user to change the account. Select **Review** next to a pending request.

### Create a user

1. Select **Create user** on the page.
2. Type a **User name**, an **E-mail** and optionally a **Display name**.
3. Type a **Temporary password**. The user must choose a new password at the first sign-in.
4. Choose a **Role**: **viewer** or **admin**.
5. Select **Create**.

A viewer sees no camera until you give access under **Manage**. An admin sees every camera.

### Approve or reject a request

1. Select **Review** next to the pending user.
2. Choose the **Role**.
3. For a viewer, tick the permissions for each camera the viewer may use.
4. Select **Approve**, or select **Reject**.

Rejecting deletes the request. The user may ask again with the same name.

### Change an account

On the **Manage** panel:

- **Role**: choose a role and select **Change role**.
- **Camera access**: tick the permissions for each camera, then select **Save camera access**.
  Admins see every camera without grants, so grants matter only for viewers.
- **Reset password**: type a **New temporary password**, then select **Reset password**. The user must
  choose a new password at the next sign-in.
- **End sessions**: signs the user out everywhere.
- **Disable** and **Enable**: a disabled account cannot sign in.
- **Delete account**: removes the account after you select **Confirm delete**. Select **Keep** to
  cancel. The audit log entries stay.

Some changes ask you to confirm your own password. Type it in the **Confirm your password** dialog.
This happens when your last sign-in is old.

The hub does not let you remove the last active admin.

## Sign-up and approval

People can ask for an account only when the admin turned sign-up on.

**For a new user:**

1. Select **Sign up** on the sign-in page.
2. Type a **User name** (3 to 32 characters), an **E-mail**, optionally a **Display name** and a
   **Password** with at least 12 characters.
3. Select **Ask for an account**.
4. The page says **Waiting for approval**. If the name or e-mail was already in use, no account is
   created. The page shows the same message either way.

Signing in does not work until an admin approves the account.

**For an admin:**

1. Open **Settings** and select **Sign-up**.
2. Choose **Open with approval** to accept requests, or **Off** to create accounts only through the
   **Users** page.
3. Approve or reject requests on the **Users** page. See [Approve or reject a request](#approve-or-reject-a-request).

## Settings

Open **Settings** in the menu. The page has a list of sections. The list depends on your role. You can
also open **Appearance** and **Account** from the account menu.

### Appearance

The Appearance page holds these settings. Each one saves to your account unless the text says otherwise.

- **Language**: see [Language](#language).
- **Theme**: choose **Instance default**, **graphite**, **amoled**, **light** or a palette the admin added.
  The theme button in the top right corner switches to **light** from a dark theme, and back to
  **graphite** from **light**. See [The header and the account menu](#the-header-and-the-account-menu).
- **Density**: **Comfortable** or **Compact**. The wall layout uses compact spacing when you choose no
  density.
- **Layout**: see [Layouts](#layouts).
- **Text size**: see [Text size](#text-size).
- **Side menu**: choose **Full**, **Icons only** or **Hidden**. This choice is saved in this browser for
  your account, and the button at the top left of the page collapses the menu too. The setting is
  disabled in the Workspace layout, which shows the navigation as a top bar.
- **Instance default**: shows the default theme and text size the admin chose, and whether the admin
  locked them. Admins also choose the instance theme, text size, density and layout here, and set the
  lock.

### Layouts

A layout changes how the pages are arranged. It does not change what the hub stores or the requests the
page sends. Choose a layout in **Settings**, **Appearance**, under **Layout**. Choose **Instance default**
to follow the layout the admin set. Admins set that layout under **Instance default**, in **Instance
layout**.

- **Classic**: the pages stacked one below the other, as before.
- **Workspace**: the navigation is a top bar. On the **Live** page with two or more cameras, the first
  camera is large and the other cameras form a strip below it. Select **Focus** on a strip camera to make it the large one. On a
  camera page, **Clips**, **PTZ** and **Details** sit in a panel beside the player. Select the button on
  the panel edge to fold the panel into a narrow rail, which leaves the picture more width. Your choice
  stays in this browser. Until you make a choice, the panel opens from 1280 px wide. Arrow keys move
  between the tabs. The **PTZ** tab appears only for cameras that can move.
- **Wall**: the tiles fill the screen, with the camera name at the bottom of each tile. The header and the
  controls hide after about three seconds without pointer movement or key presses. Move the pointer or
  press a key to show them again. On a camera page the video fills the screen, and **Clips and PTZ** opens
  the panel as a drawer. Escape hides the controls, or closes the drawer first. From 1024 px wide, the menu
  is a narrow icon rail at the right edge. It opens when you point at it or focus it.

Below 640 px wide, every layout shows the classic pages.

When the admin locks the appearance, users see the instance values. The theme, text size, density and
layout are then read only for users.

### Text size

Choose a text size from 85% to 130%, in steps of 5%, in **Settings**, **Appearance**, under **Text size**.
It scales the text and the controls. **Instance default** follows the size the admin set. Admins set the
instance text size in the **Instance default** card.

### Animations

Animations are the small movements in the logo eye, the recording indicator and control, and
the panel transitions.

Admins see **Animations for everyone**. They can turn animations on or off for all users. They can
choose three categories: **Logo eye**, **Recording indicator and control** and **Panel
transitions**. They can also choose the three logo eye actions: **Glances**, **Blinks** and
**Pupil changes**. **Logo eye pace** sets how often the logo eye moves: **Calm** about every 40
seconds, **Normal** about every 15 seconds (the default), or **Lively** about every 7 seconds. Under **Follow the system's reduced-motion setting**, they choose the categories
that turn off when the viewer's system asks for reduced motion and the user chose nothing. None
does by default. The option **Users may change their own animations** lets each user change them.

Users see **Your animations**, when the admin allows it. For each setting, choose **Default**, **On**
or **Off**. **Follow my system's reduced-motion setting** decides whether a reduced-motion request
from your system turns off the animations you left on **Default**: **Yes**, **No**, or **as the hub
sets it**. **On** and **Off** always apply. When your browser reports a reduced-motion
request, the card says so.

Admins also see **Animation test**. It applies only in this browser, until you turn it off or sign
out. Nothing is saved on the hub.

### Language

Choose **English** or **Português (Brasil)** under **Language** in **Settings**, **Appearance**.
The choice is saved to your account, so it follows you to other browsers. Choose **Instance default**
to use the language the admin set. An admin sets it under **Settings**, **General**, **Default
language**; **Follow the browser** means the browser's language decides.

This browser keeps the language it showed last, so the sign-in page starts in that language. A
first visit with no choice on the account follows the browser: Portuguese gives Português (Brasil),
anything else gives English.

Error text from a node for a case the web does not name, and the syntax detail of a TOML parse
error, stay in English.

### Time zone

An admin chooses the instance time zone in **Settings**, **General**, **Instance time**. Everyone
sees times in that zone. The default is UTC. The same card sets the default recording length.

### Avatar

Your avatar shows in the account button and in the account menu. Choose it on the **Account** page,
in the **Avatar** card. The default avatar is a design made from your account, so it stays the same
each time you see it, and it differs from the design of another user.

- **Designs**: the picker offers **Default** and 11 generated designs, in four styles: **Mosaic**,
  **Shapes**, **Rings** and **Orb**. A design is not stored as a picture. The hub keeps only the style
  and the design you chose.
- **Shuffle**: draws another set of designs. Nothing changes until you choose one of them.
- **Upload a picture**: choose an image from your device, up to 20 MB. The crop dialog opens. Drag the
  picture to move it, or use the **Zoom** slider. On a touch screen, pinch to zoom. With a keyboard, the
  arrow keys move the picture and the + and - keys zoom it. Select **Save picture** to keep the crop, or
  **Cancel** to keep your current avatar. The saved picture is a square of 256 by 256 pixels, at most
  256 KB.
- **Remove the picture**: appears when a picture is saved. It returns you to the default avatar.

### Account

The **Account** page has two cards:

- **Avatar**: see [Avatar](#avatar).
- **Change password**: type the **Current password**, the **New password** (at least 12 characters)
  and **Repeat new password**, then select **Change password**.

### Notifications

Notifications are off until you turn them on, separately in each browser. Use the bell at the top
of every page, or this page.

- **Show notifications in this browser**: the first time, the browser asks for permission. If you
  refuse, the bell shows a crossed-out bell and the switch stays off; allow notifications for this
  site in the browser's site settings, then turn the switch on again. Later changes do not ask
  again unless you reset the permission in the browser.
- **Notify me about**: **Camera offline** (and back), **24/7 recording stopped** (and resumed) and
  **Manual recordings** started or ended by someone else or from another browser. Admins also see
  **Storage node health** (unreachable, a new alert, free space below the reserve) and **Accounts
  waiting for approval**. All are on except manual recordings. These choices belong to your
  account, so every browser where you turned notifications on uses them.
- **Cameras**: every camera you may see, or only the ones you tick.
- **Quiet hours**: no notifications between two times, in the time zone of the browser where you
  set them.
- **Show a message in the page while it is in front**: while you look at Picket, a message appears
  in the corner of the page instead of a system notification.
- **Send a test notification** shows one system notification at once.

A notification arrives while Picket is open in a tab of that browser, also in a background tab,
which the browser checks about once a minute. A camera or node must stay down for two checks
(30 seconds to about two minutes) before you hear about it, so a short drop does not notify.
Nothing is sent about what was already down when you opened the page, and nothing about your own
recordings. You hear that something is back only if you heard that it went down: an outage during
quiet hours, or while its category was off, ends without a notification. Selecting a notification opens the camera, the System page or the Users page.
Each notification stays as its own entry in the system's notification list; a new one does not replace an earlier one.

On iPhone and iPad, web notifications need the site added to the Home Screen, which Picket does
not support yet. Phone push through ntfy is **not available yet**.

### General (admin and operator)

Shows your account. It also shows the instance time zone and recording defaults, and the default language
for users who have not chosen one. Admins change those settings. The page ends with the hub version, its
license and a link to the source.

### Storage and retention (admin and operator)

Shows the free space of each storage node against its reserve. Retention settings, including how long
recordings are kept and the reserve, are **not available yet**.

### Sign-up (admin)

Turns sign-up on or off. See [Sign-up and approval](#sign-up-and-approval).

### Nodes (admin)

Lists the storage and vision nodes, with their role, state, version and last contact. Adding or
removing a node in the web interface is **not available yet**.

## System (admin and operator)

The **System** page shows whether the hub is ready, each node with its state and free space, and the
state of each camera. Select **Refresh** to load the figures again.

## Not found

If you open a page your role cannot use, the page says **Not found**.
