// Visual QA harness for the browser interface. A development tool, not part of ci/check.
//
// It visits every route and the key states of the interface for a matrix of page layouts, themes and
// viewports. Each case gets a screenshot and a JSON report with automatic checks: horizontal overflow,
// page errors, console errors (known answers are allowed and listed), whether the focused element is on
// screen, and layout heuristics: blocks with a large gap between them, dead space above the first block,
// a floating panel over the player controls, a clipped time, low text contrast, and small touch targets
// below 1024 px. The report and a contact sheet (index.html) go to the output directory.
//
// The browser never writes to the hub: every request other than GET is answered by the harness with 501,
// except starting and ending a live view. Scenarios marked mockOnly answer some POST requests themselves
// (a probe, a stream test); they run against the mock hub only.
//
// Usage: see apps/web/qa/README.md. Run `node qa/visual.mjs --help` for the options.

import { spawn } from 'node:child_process';
import { createRequire } from 'node:module';
import { existsSync, readFileSync } from 'node:fs';
import { Buffer } from 'node:buffer';
import { crc32, deflateSync } from 'node:zlib';
import { mkdir, readFile, readdir, rm, writeFile } from 'node:fs/promises';
import { createServer } from 'node:net';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const WEB = resolve(HERE, '..');
const DEFAULT_OUT = join(WEB, 'qa-output');
const LAYOUTS = ['classic', 'workspace', 'wall'];
const THEMES = ['graphite', 'light'];
const VIEWPORTS = [
  { name: '1920x1047', width: 1920, height: 1047 },
  { name: '1440x900', width: 1440, height: 900 },
  { name: '1366x768', width: 1366, height: 768 },
  { name: '1024x768', width: 1024, height: 768 },
  { name: '390x844', width: 390, height: 844 },
  { name: '375x667', width: 375, height: 667 },
  { name: '360x740', width: 360, height: 740 },
];
/** The Playwright version these results were taken with. The harness warns when a different one is installed. */
const PLAYWRIGHT_PIN = '1.58.2';
/** Thresholds of the automatic checks. */
const LIMITS = {
  GAP_PX: 40,            // blocks more than this far apart, side by side, are a gap
  TOP_BAND_PX: 24,       // dead space above the first block, under the top bar
  TAP_PX: 44,            // smallest interactive target on a touch-width screen
  TOUCH_MAX_WIDTH: 1024, // below this width the touch rules apply
  CONTRAST_TEXT: 4.5,    // WCAG AA, normal text
  CONTRAST_LARGE: 3,     // WCAG AA, large text (24 px, or 18.66 px bold)
  GLYPH_DISTANCE: 24,    // pixels this close to the text colour are glyph, not backdrop (sampled contrast)
  SAMPLE_PERCENTILE: 0.1, // the contrast read at this percentile of the backdrop pixels (the worst tenth)
  BACKDROP_DISTANCE: 36, // a box that is mostly one colour: pixels this close to that colour are its backdrop
  CAP_PER_KIND: 12,      // warnings kept per kind in one case; the rest are counted
};
/** Mock hub account. The mock's data is synthetic; a real hub needs PICKET_QA_USER and PICKET_QA_PASSWORD. */
const MOCK_ACCOUNT = { user_name: 'demo', password: 'demo-password-123' };
/** The only non-GET requests that reach a hub: start and end SD-only live views. HD upgrades are stubbed below. */
const ALLOWED_WRITES = [
  ['POST', /^\/api\/v1\/cameras\/[^/]+\/live$/],
  ['DELETE', /^\/api\/v1\/live-sessions\/[^/]+$/],
];
/** A GET the hub answers 501 for, because the route is not implemented yet. Checked by path, not by status alone,
 *  so any other 501 on a screen is reported. Measured on the real hub: the events and exports lists. */
const UNIMPLEMENTED_GET = /^\/api\/v1\/(events|exports)$/;
/** The mock answers 404 capture_not_active while a camera is not recording; that is the normal idle state. */
const IDLE_CAPTURE = /^\/api\/v1\/cameras\/[^/]+\/capture$/;

// ---------------------------------------------------------------- scenarios

const CAM_FRONT = 'cam01';
const CAM_GARAGE = 'cam02';
const CLIPS_PATH = /^\/api\/v1\/cameras\/[^/]+\/clips$/;
const HUB_503 = { code: 'unavailable', message: 'The hub is not ready. Try again in a moment.' };
const NODE_DOWN = { code: 'node_unreachable', message: 'The camera node is not reachable.' };
/** The live start of a camera whose node is down: the hub refuses it, so the offline camera serves no frames. */
const nodeDownLive = (id) => ({ method: 'POST', path: `/api/v1/cameras/${id}/live`, status: 503, body: NODE_DOWN });
/** Empty lists keep the rest of the mock's answer: only the items are removed. */
const NO_EVENTS = { method: 'GET', path: '/api/v1/events', edit: (json) => ({ ...json, events: [], next_cursor: null }) };
const NO_EXPORTS = { method: 'GET', path: '/api/v1/exports', edit: (json) => ({ ...json, jobs: [] }) };
const NO_COVERAGE = { method: 'GET', path: /^\/api\/v1\/cameras\/[^/]+\/coverage$/, edit: (json) => ({ ...json, intervals: [] }) };
const PROBE_RESULT = {
  probed_by_node_id: 'storage-1',
  device: { manufacturer: 'Example', model: 'Cam-1' },
  profiles: [
    { token: 'p1', name: 'Main', codec: 'h264', width: 1920, height: 1080, frame_rate: 15 },
    { token: 'p2', name: 'Sub', codec: 'h264', width: 640, height: 360, frame_rate: 10 },
  ],
  capabilities: { ptz: false, zoom: false, presets: false, audio: true },
  suggested: { main: 'p1', sub: 'p2' },
};
const STREAM_OK = { node_id: 'storage-1', ok: true, codec: 'h264', width: 640, height: 360, frame_rate: 10, duration_ms: 2100 };

/** Marks one camera (or every camera of a list) as offline: its node does not answer. */
const offline = (id, single = false) => (json) => {
  const down = (c) => ({ ...c, state: { ...c.state, node_reachable: false, offline_since_utc: new Date(Date.now() - 600_000).toISOString() } });
  if (single) return down(json);
  return { ...json, cameras: json.cameras.map((c) => (c.id === id ? down(c) : c)) };
};

const tab = (name) => (page) => page.getByRole('tab', { name, exact: true });

/** Clicks the first visible match; returns false when nothing matched, so a state that a layout lacks is skipped.
 *  The wall layout hides its header and controls after a few idle seconds, and they come back on pointer
 *  movement. A move into the middle of the page brings them back, as a visitor's pointer would. */
async function clickIfPresent(page, locator) {
  const first = locator.first();
  if ((await first.count()) === 0) return false;
  const { width, height } = page.viewportSize();
  await page.mouse.move(width / 2, height / 2);
  await page.waitForTimeout(300);
  if (!(await first.isVisible())) return false;
  await first.click();
  return true;
}

/** The wall layout keeps its camera panels in a drawer; the other layouts show them in place. */
async function openWallDrawer(page) {
  return clickIfPresent(page, page.getByRole('button', { name: 'Clips and PTZ' }));
}

/** Opens the PTZ tab in the workspace, or the wall drawer. Classic shows the pad in place, so it has nothing to open. */
async function ptzTab(page) {
  if (await clickIfPresent(page, tab('PTZ')(page))) return;
  if (await openWallDrawer(page)) return;
  // The workspace side panel is closed below 1280 px: open it, then choose its PTZ tab. Classic shows the pad in place.
  if (await clickIfPresent(page, page.getByRole('button', { name: 'Show or hide the camera panels' }))) {
    await clickIfPresent(page, tab('PTZ')(page));
  }
}

/** The clips sit in a closed panel on some screens: the wall's drawer, and the workspace side panel below 1280 px. */
async function showClipsPanel(page) {
  await page.getByText('No clips or events yet.').first().waitFor({ state: 'attached', timeout: 5000 }).catch(() => {});
  if ((await page.getByText('No clips or events yet.').filter({ visible: true }).count()) > 0) return;
  if (await openWallDrawer(page)) return;
  await clickIfPresent(page, page.getByRole('button', { name: 'Show or hide the camera panels' }));
}

/** Fills the first step of the add-camera form with a documentation address. */
async function fillAddCamera(page) {
  await page.getByLabel('Name', { exact: true }).fill('Back Garden');
  await page.getByLabel(/^Address/).fill('192.0.2.10:554');
}

/** Gets the add-camera form to its login step: the first step filled, then Next. */
async function toLoginStep(page) {
  await fillAddCamera(page);
  must(await clickIfPresent(page, page.getByRole('button', { name: 'Next', exact: true })), 'the Next button of step 1, enabled');
}

/** Gets the add-camera form to its probe step: a synthetic login (never sent: the mock answers the probe). */
async function toProbeStep(page) {
  await toLoginStep(page);
  await page.getByLabel('User name', { exact: true }).fill('camera-user');
  await page.getByLabel('Password', { exact: true }).fill('synthetic-pass-1');
  must(await clickIfPresent(page, page.getByRole('button', { name: 'Next', exact: true })), 'the Next button of step 2, enabled');
}

/** The control a scenario needs is not drawn on this screen: the case is skipped, not failed. */
class NotApplicable extends Error {}
/** A check the page fails: the screen is kept as evidence and the case is a failure. */
class ExpectFailed extends Error {}

/** Throws NotApplicable naming the control that was expected, so a skip says what was missing. */
function must(ok, expected) {
  if (!ok) throw new NotApplicable(`expected ${expected}; it is not drawn on this screen`);
}

/** Expectations: what a state must show on the settled screen. A missing text or control fails the case, so an
 *  empty or error state that did not render is never a pass. */
async function expectVisible(page, locator, what) {
  try {
    await locator.filter({ visible: true }).first().waitFor({ state: 'visible', timeout: 5000 });
  } catch {
    throw new ExpectFailed(`${what} is not visible on this screen`);
  }
}
const expectText = (pattern) => (page) => expectVisible(page, page.getByText(pattern), `the text "${pattern}"`);
const expectAll = (...steps) => async (page) => {
  for (const step of steps) await step(page);
};
const retryButton = (page) => expectVisible(page, page.getByRole('button', { name: 'Try again', exact: true }), 'the Try again button');
const expectHub503 = expectAll(expectText(HUB_503.message), retryButton);
const expectNoClipsCamera = expectText('No clips or events yet.');
/** A floating pad that was never moved starts inside the picture, and never over the page's side menu (left of main). */
const expectPadInPicture = async (page) => {
  // Below 768 px, and in a picture too short to hold it, the pad opens docked (the screen shows the docked pad): nothing floats to place.
  if ((await page.locator('[data-floating]').count()) === 0) return;
  await expectVisible(page, page.locator('[data-floating]'), 'the floating pad');
  const rects = await page.evaluate(() => {
    const box = (el) => {
      const r = el?.getBoundingClientRect();
      return r && r.width > 0 ? [r.left, r.top, r.right, r.bottom] : null;
    };
    return { pad: box(document.querySelector('[data-floating]')), frame: box(document.querySelector('[data-video-frame]')), main: box(document.querySelector('main')) };
  });
  if (!rects.frame) throw new ExpectFailed('the picture the pad starts in is not drawn');
  const [l, t, r, b] = rects.pad;
  const [fl, ft, fr, fb] = rects.frame;
  const round = (xs) => xs.map((v) => Math.round(v)).join(', ');
  if (l < fl - 1 || t < ft - 1 || r > fr + 1 || b > fb + 1) {
    throw new ExpectFailed(`the floating pad (${round(rects.pad)}) starts outside the picture (${round(rects.frame)})`);
  }
  if (rects.main && l < rects.main[0] - 1) {
    throw new ExpectFailed(`the floating pad (${round(rects.pad)}) starts over the side menu, left of the page (${round(rects.main)})`);
  }
};
const expectNoClipsMedia = expectText(/No clips in this period\./);
const expectEmptyLive = async (page) => {
  await expectText('No cameras are shared with you yet.')(page);
  // The hint depends on the role: an administrator is told to add and share cameras, a viewer to ask for access.
  const adminHint = page.getByText('Add a camera, then share it with the people who should see it.').filter({ visible: true });
  if ((await adminHint.count()) > 0) {
    await expectVisible(page, page.getByRole('link', { name: 'Add camera', exact: true }), 'the Add camera link');
    return;
  }
  await expectText('Ask an administrator to share a camera with you.')(page);
};
/** A camera that is offline shows its offline state, no LIVE pill, and no advancing picture. */
const expectOffline = async (page) => {
  await expectVisible(page, page.getByTestId('offline-badge'), 'the offline badge');
  await expectVisible(page, page.getByText(/^Camera offline\. No live picture/), 'the offline overlay');
  if ((await page.getByTestId('live-badge').count()) > 0) throw new ExpectFailed('the LIVE pill shows on an offline camera');
  const moved = await page.evaluate(async () => {
    const videos = [...document.querySelectorAll('video')];
    const before = videos.map((v) => v.currentTime);
    await new Promise((r) => setTimeout(r, 1500));
    return videos.map((v, i) => v.currentTime - before[i]);
  });
  if (moved.some((d) => d > 0.2)) throw new ExpectFailed(`the video of an offline camera advanced by ${Math.max(...moved).toFixed(2)} s`);
};
const expectHdQuality = async (page) => {
  await expectVisible(page, page.getByRole('status', { name: /HD is live/ }), 'the HD quality badge');
  await expectVisible(page, page.getByLabel('Live quality'), 'the live quality selector');
  try {
    await page.locator('[data-visible-profile="hd"]').waitFor({ state: 'visible', timeout: 5000 });
  } catch {
    throw new ExpectFailed('the HD profile did not become visible after its stream joined');
  }
};
const expectDegradedLive = async (page) => {
  await expectVisible(page, page.getByRole('status', { name: /standard quality/ }), 'the SD quality badge');
  await expectVisible(page, page.getByText('Storage is unreachable.'), 'the degraded source reason');
};
const expectLivePoolSettings = async (page) => {
  await expectVisible(page, page.getByLabel('HD idle after no viewers'), 'the HD idle setting');
  await expectVisible(page, page.getByText('Pool status', { exact: true }), 'the pool status section');
  await expectVisible(page, page.getByText('cam01', { exact: true }), 'the camera pool list');
};

/** Each scenario: a route, the layouts it applies to, and setup steps run after the page settles.
 *  answers: requests the harness answers itself (a list of { method, path, status?, body?, edit? }).
 *  allowStatus: HTTP statuses that the state is meant to show, listed with the console messages.
 *  locale: the interface language for this case. motion: 'no-preference' keeps animations (default: reduced). */
/** A 64 by 64 PNG with a colour gradient, built here: the harness ships no image files. It stands in for an uploaded picture. */
function pngPicture(size = 64) {
  const rows = [];
  for (let y = 0; y < size; y++) {
    rows.push(0);
    for (let x = 0; x < size; x++) rows.push(Math.round((255 * x) / (size - 1)), Math.round((255 * y) / (size - 1)), 160);
  }
  const chunk = (type, data) => {
    const td = Buffer.concat([Buffer.from(type, 'ascii'), data]);
    const out = Buffer.alloc(12 + data.length);
    out.writeUInt32BE(data.length, 0);
    td.copy(out, 4);
    out.writeUInt32BE(crc32(td) >>> 0, 8 + data.length);
    return out;
  };
  const ihdr = Buffer.alloc(13);
  ihdr.writeUInt32BE(size, 0);
  ihdr.writeUInt32BE(size, 4);
  ihdr[8] = 8; // bit depth
  ihdr[9] = 2; // RGB
  return Buffer.concat([
    Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]),
    chunk('IHDR', ihdr),
    chunk('IDAT', deflateSync(Buffer.from(rows))),
    chunk('IEND', Buffer.alloc(0)),
  ]);
}
const PICTURE = pngPicture();
/** The uploaded picture as the hub serves it: an answer to GET /me/avatar. */
const PICTURE_ANSWER = { method: 'GET', path: '/api/v1/me/avatar', raw: { type: 'image/png', bytes: PICTURE } };

/** The account button of the header. The mock signs in as MOCK_ACCOUNT. */
const accountButton = (page) => page.getByRole('button', { name: MOCK_ACCOUNT.user_name, exact: true });
const openAccountMenu = (page) => clickIfPresent(page, accountButton(page));
const openSignOut = async (page) => {
  must(await openAccountMenu(page), 'the account button');
  return clickIfPresent(page, page.getByRole('menuitem', { name: 'Sign out', exact: true }));
};
/** The menu is a bottom sheet below 640 px, and a popover under the button from 640 px. */
async function expectAccountMenu(page) {
  await expectVisible(page, page.getByRole('menu', { name: 'Account menu' }), 'the account menu');
  const box = await page.getByRole('menu', { name: 'Account menu' }).boundingBox();
  const { innerWidth, innerHeight } = await page.evaluate(() => ({ innerWidth: window.innerWidth, innerHeight: window.innerHeight }));
  if (!box) throw new ExpectFailed('the account menu has no box');
  if (innerWidth < 640) {
    if (box.y + box.height < innerHeight - 2) throw new ExpectFailed(`the account sheet ends at ${Math.round(box.y + box.height)} px, not at the bottom edge (${innerHeight} px)`);
  } else if (box.y > 120) {
    throw new ExpectFailed(`the account popover starts at ${Math.round(box.y)} px, not under the header`);
  }
}
const expectSignOutDialog = async (page) => {
  await expectVisible(page, page.getByRole('dialog', { name: 'Sign out of Picket?' }), 'the sign-out confirmation');
  const focused = await page.evaluate(() => document.activeElement?.textContent?.trim() ?? '');
  if (focused !== 'Cancel') throw new ExpectFailed(`focus is on "${focused}" in the sign-out confirmation; it must start on Cancel`);
};
const expectAvatarPicture = (page) => expectVisible(page, page.locator('button[aria-haspopup="menu"] img[src^="blob:"]'), 'the uploaded picture in the account button');
const expectAvatarDesign = (page) => expectVisible(page, page.locator('button[aria-haspopup="menu"] img[src^="data:image/svg+xml"]'), 'a generated design in the account button');
const expectCropDialog = async (page) => {
  await expectVisible(page, page.getByRole('dialog', { name: 'Crop the picture' }), 'the crop dialog');
  await expectVisible(page, page.getByRole('img', { name: 'Crop area' }), 'the crop area');
};
const expectPicker = async (page) => {
  await expectVisible(page, page.getByRole('group', { name: 'Avatar' }), 'the avatar grid');
  await expectVisible(page, page.getByRole('button', { name: 'Shuffle', exact: true }), 'the Shuffle button');
  const n = await page.getByRole('group', { name: 'Avatar' }).getByRole('button').count();
  if (n !== 12) throw new ExpectFailed(`the avatar grid offers ${n} designs, not 12`);
};
const uploadPicture = (page) => page.setInputFiles('input[type="file"]', { name: 'me.png', mimeType: 'image/png', buffer: PICTURE });
const expectThemeToggle = (page) => expectVisible(page, page.getByRole('button', { name: 'Switch theme', exact: true }), 'the theme toggle');

/** One camera alone fills the live page: the page must not scroll, and the tile must stay in the window. */
const ONE_CAMERA = { method: 'GET', path: '/api/v1/cameras', edit: (json) => ({ ...json, cameras: json.cameras.filter((c) => c.id === CAM_FRONT) }) };
const expectSingleTileFits = async (page) => {
  const r = await page.evaluate(() => {
    const tiles = document.querySelectorAll('ul.tile-grid > li');
    const b = tiles[0]?.getBoundingClientRect();
    return {
      tiles: tiles.length,
      scrollBy: document.documentElement.scrollHeight - innerHeight,
      bottom: b ? Math.round(b.bottom) : null,
      right: b ? Math.round(b.right) : null,
      tileHeight: b ? Math.round(b.height) : null,
      pageBottom: Math.round(document.documentElement.scrollHeight),
      innerWidth,
      innerHeight,
    };
  });
  if (r.tiles !== 1) throw new ExpectFailed(`the live page shows ${r.tiles} tiles, not 1`);
  if (r.scrollBy > 1) throw new ExpectFailed(`the live page scrolls by ${r.scrollBy} px in a ${r.innerHeight} px window (tile ${r.tileHeight} px tall, page ${r.pageBottom} px)`);
  if (r.bottom > r.innerHeight) throw new ExpectFailed(`the tile ends at ${r.bottom} px, below the ${r.innerHeight} px window`);
  if (r.right > r.innerWidth) throw new ExpectFailed(`the tile ends at ${r.right} px, past the ${r.innerWidth} px window`);
};

/** The docked pad on a phone: its position, the toggle that moves it, and the 44 px target of that toggle. The pad
 *  must sit at the edge or in the centre of its row, the toggle must name the next position, and the case is skipped
 *  where the pad is not docked (at 640 px and wider). */
const DEMO_USER_ID = '00000000-0000-4000-8000-000000000001';
const DOCK_NEXT = { right: 'Move the pad to the centre', centre: 'Move the pad to the left', left: 'Move the pad to the right' };
const expectDockAt = (side) => async (page) => {
  if (await page.evaluate(() => innerWidth >= 640)) throw new NotApplicable('a docked pad below 640 px wide');
  const r = await page.evaluate(() => {
    const row = document.querySelector('.ptz-row[data-side]');
    const pad = row?.querySelector(':scope > .ptz-pad');
    const toggle = row?.closest('section')?.querySelector('.ptz-dock-toggle');
    if (!row || !pad) return null;
    const a = row.getBoundingClientRect();
    const b = pad.getBoundingClientRect();
    const t = toggle?.getBoundingClientRect();
    return {
      side: row.getAttribute('data-side'),
      rowLeft: a.left, rowRight: a.right, padLeft: b.left, padRight: b.right,
      toggleLabel: toggle?.getAttribute('aria-label') ?? null,
      toggleW: t ? Math.round(t.width) : 0,
      toggleH: t ? Math.round(t.height) : 0,
    };
  });
  if (!r) throw new ExpectFailed('the live tile shows no docked pad after Move');
  if (r.side !== side) throw new ExpectFailed(`the pad is stored at ${r.side}, not ${side}`);
  const off = side === 'right' ? Math.abs(r.padRight - r.rowRight)
    : side === 'left' ? Math.abs(r.padLeft - r.rowLeft)
    : Math.abs((r.padLeft + r.padRight) / 2 - (r.rowLeft + r.rowRight) / 2);
  if (off > 1) throw new ExpectFailed(`the pad sits ${Math.round(off)} px off its ${side} position`);
  if (r.toggleLabel !== DOCK_NEXT[side]) throw new ExpectFailed(`the toggle is named "${r.toggleLabel}", not "${DOCK_NEXT[side]}"`);
  if (r.toggleW < 44 || r.toggleH < 44) throw new ExpectFailed(`the pad toggle is ${r.toggleW} by ${r.toggleH} px, under 44 px`);
};
/** With no stored choice a 360 px screen starts the docked pad in the centre; 375 px and wider start it on the right. */
const expectDefaultDockSide = async (page) => {
  const { vw, side } = await page.evaluate(() => ({ vw: innerWidth, side: document.querySelector('.ptz-row[data-side]')?.getAttribute('data-side') ?? null }));
  if (vw >= 640) throw new NotApplicable('a docked pad below 640 px wide');
  const want = vw <= 360 ? 'centre' : 'right';
  if (side !== want) throw new ExpectFailed(`at ${vw} px the docked pad starts at ${side}, not ${want}`);
};
const openMoveThenToggle = async (page) => {
  must(await clickIfPresent(page, page.getByRole('button', { name: /^Move camera / })), 'a "Move camera" button');
  must(await clickIfPresent(page, page.getByRole('button', { name: 'Move the pad to the centre', exact: true })), 'the pad toggle at the right position');
};

const SCENARIOS = [
  { id: 'live', group: 'live', route: '/' },
  { id: 'live-empty', group: 'live', route: '/', centred: true, answers: [{ method: 'GET', path: '/api/v1/cameras', body: { cameras: [], next_cursor: null } }], expect: expectEmptyLive },
  { id: 'live-hub-503', group: 'live', route: '/', centred: true, allowStatus: [503], answers: [{ method: 'GET', path: '/api/v1/cameras', status: 503, body: HUB_503 }], expect: expectHub503 },
  { id: 'live-offline-camera', group: 'live', route: '/', allowStatus: [503], answers: [{ method: 'GET', path: '/api/v1/cameras', edit: offline(CAM_GARAGE) }, nodeDownLive(CAM_GARAGE)] },
  { id: 'live-one-camera', group: 'live', route: '/', layouts: ['classic', 'workspace'], answers: [ONE_CAMERA], expect: expectSingleTileFits },
  { id: 'live-dock-default', group: 'live', route: '/', layouts: ['classic'], viewports: ['390x844', '375x667', '360x740'], setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: /^Move camera / })), 'a "Move camera" button'), expect: expectDefaultDockSide },
  { id: 'live-dock-right', group: 'live', route: '/', layouts: ['classic'], viewports: ['390x844', '375x667', '360x740'], init: { [`picket.ptz.dock.${DEMO_USER_ID}`]: 'right' }, setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: /^Move camera / })), 'a "Move camera" button'), expect: expectDockAt('right') },
  { id: 'live-dock-centre', group: 'live', route: '/', layouts: ['classic'], viewports: ['390x844', '375x667', '360x740'], init: { [`picket.ptz.dock.${DEMO_USER_ID}`]: 'centre' }, setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: /^Move camera / })), 'a "Move camera" button'), expect: expectDockAt('centre') },
  { id: 'live-dock-left', group: 'live', route: '/', layouts: ['classic'], viewports: ['390x844', '375x667', '360x740'], init: { [`picket.ptz.dock.${DEMO_USER_ID}`]: 'left' }, setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: /^Move camera / })), 'a "Move camera" button'), expect: expectDockAt('left') },
  { id: 'live-dock-toggle', group: 'live', route: '/', layouts: ['classic'], viewports: ['390x844', '375x667', '360x740'], init: { [`picket.ptz.dock.${DEMO_USER_ID}`]: 'right' }, setup: openMoveThenToggle, expect: expectDockAt('centre') },
  { id: 'live-move', group: 'live', route: '/', layouts: ['classic', 'workspace'], setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: /^Move camera / })), 'a "Move camera" button') },
  { id: 'live-focus', group: 'live', route: '/', layouts: ['workspace'], setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: /large$/ })), 'the large-focus button of a live tile') },
  { id: 'live-keyboard', group: 'a11y', route: '/', setup: async (page) => { for (let i = 0; i < 5; i++) await page.keyboard.press('Tab'); } },
  { id: 'live-motion', group: 'a11y', route: '/', motion: 'no-preference' },
  { id: 'camera', group: 'camera', route: `/camera/${CAM_FRONT}` },
  {
    id: 'camera-live-hd-quality', group: 'camera', route: `/camera/${CAM_FRONT}`, mockOnly: true,
    layouts: ['classic'], viewports: ['1440x900', '390x844'], init: { [`picket.live-profile.${DEMO_USER_ID}`]: 'hd' },
    answers: [
      { method: 'POST', path: `/api/v1/cameras/${CAM_FRONT}/live`, edit: (session) => ({ ...session, profile_preference: 'hd', hd_state: 'starting' }) },
      { method: 'POST', path: /^\/api\/v1\/live-sessions\/[^/]+\/upgrade$/, edit: (upgrade) => ({ ...upgrade, hd_state: 'ready', hd_reason: null }) },
    ],
    expect: expectHdQuality,
  },
  {
    id: 'camera-live-degraded', group: 'camera', route: `/camera/${CAM_FRONT}`, mockOnly: true,
    layouts: ['classic'], viewports: ['1440x900', '390x844'], init: { [`picket.live-profile.${DEMO_USER_ID}`]: 'sd' },
    answers: [{ method: 'POST', path: `/api/v1/cameras/${CAM_FRONT}/live`, edit: (session) => ({ ...session, profile_preference: 'sd', hd_state: 'unavailable', source: 'hub_direct', degraded_reason: 'storage_unreachable' }) }],
    expect: expectDegradedLive,
  },
  { id: 'camera-offline', group: 'camera', route: `/camera/${CAM_GARAGE}`, allowStatus: [503], answers: [{ method: 'GET', path: `/api/v1/cameras/${CAM_GARAGE}`, edit: offline(CAM_GARAGE, true) }, nodeDownLive(CAM_GARAGE)], expect: expectOffline },
  { id: 'camera-clips-empty', group: 'camera', route: `/camera/${CAM_FRONT}`, answers: [{ method: 'GET', path: CLIPS_PATH, body: { clips: [], next_cursor: null } }, NO_EVENTS, NO_EXPORTS], setup: showClipsPanel, expect: expectNoClipsCamera },
  { id: 'camera-collapsed', group: 'camera', route: `/camera/${CAM_FRONT}`, layouts: ['workspace'], setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: 'Show or hide the camera panels' })), 'the side panel toggle') },
  { id: 'camera-details', group: 'camera', route: `/camera/${CAM_FRONT}`, layouts: ['workspace'], setup: async (page) => must(await clickIfPresent(page, tab('Details')(page)), 'the Details tab') },
  { id: 'camera-ptz-floating', group: 'camera', route: `/camera/${CAM_GARAGE}`, init: { 'picket.ptz.view': { floating: true, box: null, pinned: false } }, setup: ptzTab, expect: expectPadInPicture },
  { id: 'camera-ptz-docked', group: 'camera', route: `/camera/${CAM_GARAGE}`, init: { 'picket.ptz.view': { floating: false, box: null, pinned: false } }, setup: ptzTab },
  { id: 'camera-ptz-pinned', group: 'camera', route: `/camera/${CAM_GARAGE}`, init: { 'picket.ptz.view': { floating: true, box: null, pinned: true } }, setup: ptzTab, expect: expectPadInPicture },
  {
    id: 'camera-record-error',
    group: 'camera',
    route: `/camera/${CAM_FRONT}`,
    mockOnly: true,
    setup: async (page) => {
      must(await clickIfPresent(page, page.getByRole('button', { name: 'Record', exact: true })), 'the Record button');
      // The failure must be an alert the user can see on this screen, with the words of the failure.
      const alert = page.getByRole('alert').filter({ hasText: 'The recording request failed.' }).first();
      try {
        await alert.waitFor({ state: 'visible', timeout: 5000 });
      } catch {
        throw new ExpectFailed('a failed recording request shows no visible alert with its message');
      }
      const box = await alert.boundingBox();
      const { height, width } = page.viewportSize();
      if (!box || box.x < 0 || box.y < 0 || box.x + box.width > width || box.y + box.height > height) {
        throw new ExpectFailed('the recording alert is drawn outside the screen');
      }
    },
  },
  { id: 'media', group: 'media', route: '/media' },
  { id: 'media-empty', group: 'media', route: '/media', answers: [{ method: 'GET', path: CLIPS_PATH, body: { clips: [], next_cursor: null } }, NO_EVENTS, NO_EXPORTS, NO_COVERAGE], expect: expectNoClipsMedia },
  { id: 'events', group: 'events', route: '/events' },
  { id: 'exports', group: 'exports', route: '/exports' },
  { id: 'cameras', group: 'cameras', route: '/cameras' },
  { id: 'cameras-new', group: 'cameras', route: '/cameras/new' },
  { id: 'cameras-new-login', group: 'cameras', route: '/cameras/new', setup: toLoginStep },
  { id: 'cameras-new-probe', group: 'cameras', route: '/cameras/new', setup: toProbeStep },
  {
    id: 'cameras-new-save',
    group: 'cameras',
    route: '/cameras/new',
    mockOnly: true,
    answers: [
      { method: 'POST', path: '/api/v1/cameras/probe', body: PROBE_RESULT },
      { method: 'POST', path: '/api/v1/cameras/test', body: STREAM_OK },
    ],
    setup: async (page) => {
      await toProbeStep(page);
      must(await clickIfPresent(page, page.getByRole('button', { name: 'Probe camera', exact: true })), 'the Probe camera button');
      await page.waitForTimeout(300);
      must(await clickIfPresent(page, page.getByRole('button', { name: 'Test this stream', exact: true })), 'the Test this stream button');
      await page.waitForTimeout(300);
      must(await clickIfPresent(page, page.getByRole('button', { name: 'Next', exact: true })), 'the Next button of step 3, enabled after a passing test');
    },
  },
  { id: 'cameras-import', group: 'cameras', route: '/cameras/import' },
  { id: 'camera-detail', group: 'cameras', route: `/cameras/${CAM_FRONT}` },
  { id: 'users', group: 'users', route: '/users' },
  { id: 'users-create', group: 'users', route: '/users', setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: 'Create user', exact: true })), 'the Create user button') },
  { id: 'settings-general', group: 'settings', route: '/settings/general' },
  { id: 'settings-storage', group: 'settings', route: '/settings/storage' },
  { id: 'settings-notifications', group: 'settings', route: '/settings/notifications' },
  { id: 'settings-appearance', group: 'settings', route: '/settings/appearance' },
  { id: 'settings-account', group: 'settings', route: '/settings/account' },
  { id: 'settings-sign-up', group: 'settings', route: '/settings/sign-up' },
  { id: 'settings-nodes', group: 'settings', route: '/settings/nodes' },
  { id: 'settings-live-pools', group: 'settings', route: '/settings/live', layouts: ['classic'], viewports: ['1440x900', '390x844'], expect: expectLivePoolSettings },
  { id: 'live-pt-br', group: 'locale', route: '/', locale: 'pt-BR' },
  { id: 'settings-general-pt-br', group: 'locale', route: '/settings/general', locale: 'pt-BR' },
  { id: 'system', group: 'system', route: '/system' },
  { id: 'not-found', group: 'system', route: '/no-such-page' },
  { id: 'signin', group: 'signin', route: '/', signedOut: true },
  { id: 'menu-side', group: 'menu', route: '/', setup: async (page) => must(await clickIfPresent(page, page.locator('button.menu-toggle')), 'the side menu toggle') },
  { id: 'menu-notify', group: 'menu', route: '/', setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: /^Notifications:/ })), 'the notifications button') },
  { id: 'menu-wall-drawer', group: 'menu', route: `/camera/${CAM_GARAGE}`, layouts: ['wall'], setup: async (page) => must(await openWallDrawer(page), 'the Clips and PTZ drawer button') },
  // The account menu: a popover from 640 px, a bottom sheet below. Sign out asks first.
  { id: 'account-menu', group: 'account', route: '/', layouts: ['classic', 'wall'], setup: async (page) => must(await openAccountMenu(page), 'the account button'), expect: expectAccountMenu },
  { id: 'account-signout', group: 'account', route: '/', layouts: ['classic', 'wall'], setup: async (page) => must(await openSignOut(page), 'the Sign out item'), expect: expectSignOutDialog },
  { id: 'account-theme-toggle', group: 'account', route: '/', layouts: ['classic'], expect: expectThemeToggle },
  // The avatar in the header: the default design, a chosen design and an uploaded picture.
  { id: 'account-avatar-design', group: 'account', route: '/', layouts: ['classic'], avatar: 'generated:rings:k7q2', expect: expectAvatarDesign },
  { id: 'account-avatar-image', group: 'account', route: '/', layouts: ['classic'], avatar: 'image', answers: [PICTURE_ANSWER], expect: expectAvatarPicture },
  // The account page: the picker, and the crop after an upload.
  { id: 'account-picker', group: 'account', route: '/settings/account', layouts: ['classic'], expect: expectPicker },
  { id: 'account-crop', group: 'account', route: '/settings/account', layouts: ['classic'], setup: uploadPicture, expect: expectCropDialog },
];

// ---------------------------------------------------------------- options

function parseArgs(argv) {
  const opts = { layouts: LAYOUTS, routes: null, viewports: VIEWPORTS, themes: THEMES, baseUrl: null, out: DEFAULT_OUT, jobs: 3, list: false, help: false };
  const list = (v) => v.split(',').map((x) => x.trim()).filter(Boolean);
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    const next = () => {
      const v = argv[++i];
      if (v === undefined) throw new Error(`${a} needs a value`);
      return v;
    };
    if (a === '--help' || a === '-h') opts.help = true;
    else if (a === '--list') opts.list = true;
    else if (a === '--layout') opts.layouts = list(next());
    else if (a === '--route') opts.routes = list(next());
    else if (a === '--viewport') opts.viewports = list(next()).map((n) => VIEWPORTS.find((v) => v.name === n) ?? throwUnknown('viewport', n));
    else if (a === '--theme') opts.themes = list(next());
    else if (a === '--base-url') opts.baseUrl = next().replace(/\/$/, '');
    else if (a === '--out') opts.out = resolve(next());
    else if (a === '--jobs') opts.jobs = Math.max(1, Number(next()) || 1);
    else if (a === '--shard') opts.shard = parseShard(next());
    else throw new Error(`unknown option ${a}`);
  }
  for (const l of opts.layouts) if (!LAYOUTS.includes(l)) throwUnknown('layout', l);
  for (const t of opts.themes) if (!THEMES.includes(t)) throwUnknown('theme', t);
  return opts;
}

/** i/n: this run takes every n-th case, starting with case i (1-based). Each shard writes its own report. */
function parseShard(value) {
  const m = /^(\d+)\/(\d+)$/.exec(value);
  if (!m || Number(m[1]) < 1 || Number(m[1]) > Number(m[2])) throw new Error(`--shard takes i/n with 1 <= i <= n, got "${value}"`);
  return { index: Number(m[1]), total: Number(m[2]) };
}

function throwUnknown(kind, value) {
  throw new Error(`unknown ${kind} "${value}"`);
}

function selectScenarios(opts) {
  return SCENARIOS.filter((s) => {
    if (s.mockOnly && opts.baseUrl) return false;
    if (!opts.routes) return true;
    return opts.routes.includes(s.group) || opts.routes.includes(s.id);
  });
}

function buildCases(opts) {
  const cases = [];
  for (const s of selectScenarios(opts)) {
    for (const layout of opts.layouts) {
      if (s.layouts && !s.layouts.includes(layout)) continue;
      for (const theme of opts.themes) {
        for (const viewport of opts.viewports) {
          if (s.viewports && !s.viewports.includes(viewport.name)) continue;
          cases.push({ scenario: s, layout, theme, viewport });
        }
      }
    }
  }
  return cases;
}

// ---------------------------------------------------------------- mock server

function freePort() {
  return new Promise((ok, fail) => {
    const srv = createServer();
    srv.unref();
    srv.on('error', fail);
    srv.listen(0, '127.0.0.1', () => {
      const { port } = srv.address();
      srv.close(() => ok(port));
    });
  });
}

async function startMock() {
  const port = await freePort();
  const vite = join(WEB, 'node_modules', 'vite', 'bin', 'vite.js');
  const child = spawn(process.execPath, [vite, '--host', '127.0.0.1', '--port', String(port), '--strictPort'], {
    cwd: WEB,
    env: { ...process.env, PICKET_MOCK: '1' },
    detached: true,
    stdio: ['ignore', 'ignore', 'pipe'],
  });
  let stderr = '';
  child.stderr.on('data', (d) => (stderr += d));
  const base = `http://127.0.0.1:${port}`;
  const deadline = Date.now() + 90_000;
  for (;;) {
    if (child.exitCode !== null) throw new Error(`mock hub did not start: ${stderr.trim().slice(0, 400)}`);
    try {
      const res = await fetch(base + '/', { signal: AbortSignal.timeout(2000) });
      if (res.ok) break;
    } catch {
      // Not listening yet.
    }
    if (Date.now() > deadline) throw new Error('mock hub did not answer within 90 s');
    await new Promise((r) => setTimeout(r, 400));
  }
  const stop = () => {
    try {
      process.kill(-child.pid, 'SIGTERM');
    } catch {
      // Already gone.
    }
  };
  return { base, stop };
}

// ---------------------------------------------------------------- one case

async function loadPlaywright() {
  const spec = process.env.PLAYWRIGHT_MODULE;
  try {
    return spec ? await import(pathToFileURL(resolve(spec)).href) : await import('playwright');
  } catch (err) {
    console.error(`Playwright is not available. Install the pinned version without saving it to package.json, then run the harness:`);
    console.error(`  npm install --no-save playwright@${PLAYWRIGHT_PIN} && npx playwright@${PLAYWRIGHT_PIN} install chromium`);
    console.error('or set PLAYWRIGHT_MODULE to the playwright module entry. Cause: ' + err.message.split('\n')[0]);
    process.exit(2);
  }
}

/** The version of the Playwright module the harness loaded: the package that holds its entry file. */
function playwrightVersion(spec) {
  try {
    let dir = dirname(spec ? resolve(spec) : createRequire(import.meta.url).resolve('playwright'));
    for (let up = 0; up < 6; up++) {
      const file = join(dir, 'package.json');
      if (existsSync(file)) {
        const pkg = JSON.parse(readFileSync(file, 'utf8'));
        if (pkg.name === 'playwright' || pkg.name === 'playwright-core') return pkg.version;
      }
      dir = dirname(dir);
    }
  } catch {
    // Not resolvable: reported as unknown.
  }
  return 'unknown';
}

/**
 * The page-side checks, run on the settled page. It receives its limits as an argument: the function is
 * sent to the browser as text, so it must not use anything from this module.
 */
function measure(cfg) {
  const doc = document.documentElement;
  const vw = doc.clientWidth;
  const vh = window.innerHeight;
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) return null;
    for (let n = el; n; n = n.parentElement) {
      const cs = getComputedStyle(n);
      if (cs.display === 'none' || n.hidden || cs.visibility === 'hidden') return null;
      // Text clipped out of sight is not painted: a screen-reader label, a rail's collapsed label, text outside its scroller.
      if (n.classList.contains('sr-only') || cs.clipPath.startsWith('inset(50%')) return null;
      if (n !== el && /hidden|clip|auto|scroll/.test(cs.overflowX + cs.overflowY)) {
        const p = n.getBoundingClientRect();
        if (r.right <= p.left || r.left >= p.right || r.bottom <= p.top || r.top >= p.bottom) return null;
      }
      // A closed disclosure lays out its content but does not paint it; only its summary is on screen.
      if (n.tagName === 'DETAILS' && !n.open) {
        const summary = n.querySelector(':scope > summary');
        if (!summary || !summary.contains(el)) return null;
      }
    }
    return r;
  };
  const label = (el) => {
    const name = el.getAttribute('aria-label') || el.getAttribute('data-testid') || el.id;
    const cls = typeof el.className === 'string' ? el.className.trim().split(/\s+/).slice(0, 2).join('.') : '';
    return (el.tagName.toLowerCase() + (name ? '[' + name.slice(0, 60) + ']' : '') + (cls ? '.' + cls : '')).slice(0, 140);
  };
  const warnings = [];
  const warn = (kind, detail) => warnings.push({ kind, detail });

  // Overflow past the right edge, outside any box that scrolls.
  const offenders = [];
  for (const el of document.querySelectorAll('body *')) {
    const r = visible(el);
    if (!r || r.right <= vw + 0.5) continue;
    let p = el.parentElement;
    let contained = false;
    while (p && p !== document.body) {
      const ox = getComputedStyle(p).overflowX;
      if ((ox === 'auto' || ox === 'scroll' || ox === 'hidden') && p.scrollWidth > p.clientWidth) { contained = true; break; }
      p = p.parentElement;
    }
    if (!contained) offenders.push({ el: label(el), right: Math.round(r.right) });
  }
  const overflow = { scrollWidth: doc.scrollWidth, clientWidth: vw, offenders: offenders.slice(0, 6) };

  // Focus: the focused element must be on screen.
  const active = document.activeElement;
  let focus = { state: 'none' };
  if (active && active !== document.body) {
    const r = visible(active);
    if (!r) focus = { state: 'hidden', el: label(active) };
    else if (r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw) focus = { state: 'offscreen', el: label(active) };
    else focus = { state: 'visible', el: label(active) };
  }

  // Vertical fit. A page whose content fits the window must not scroll, and the side menu must show every item
  // (its footer is not cut off behind its own scroll, nor below the window). Floating panels are not content.
  const main = document.querySelector('main');
  if (main && doc.scrollHeight > vh + 1) {
    let contentBottom = 0;
    for (const el of main.querySelectorAll('*')) {
      if (getComputedStyle(el).position === 'fixed' || !visible(el)) continue;
      contentBottom = Math.max(contentBottom, el.getBoundingClientRect().bottom + window.scrollY);
    }
    const bottomPad = parseFloat(getComputedStyle(main).paddingBottom) || 0;
    if (contentBottom + bottomPad <= vh) {
      warn('scrolls-when-fits', `the page is ${doc.scrollHeight} px in a ${vh} px window, but its content ends at ${Math.round(contentBottom)} px`);
    }
  }
  const sideMenu = document.getElementById('main-nav');
  if (sideMenu && !sideMenu.hidden && window.innerWidth >= 1024) {
    if (sideMenu.scrollHeight > sideMenu.clientHeight + 1) {
      warn('nav-clipped', `the side menu holds ${sideMenu.scrollHeight} px in a ${sideMenu.clientHeight} px box, so its items scroll out of sight`);
    }
    const links = sideMenu.querySelectorAll('a');
    const last = links[links.length - 1];
    if (last && last.getBoundingClientRect().bottom > vh + 1) {
      warn('nav-clipped', `the last side menu item ends at ${Math.round(last.getBoundingClientRect().bottom)} px, below the ${vh} px window`);
    }
  }

  // Gaps between blocks of <main>, uneven workspace columns, empty tab panels and the side menu's top band.
  if (main) {
    const blocks = [...main.querySelectorAll(':scope > *, :scope > * > .workspace-cols > *, :scope > * > .workspace-cols > * > *')]
      .map((el) => ({ el, r: visible(el) }))
      .filter((b) => b.r && b.r.width > 40 && b.r.height > 8 && getComputedStyle(b.el).position !== 'fixed')
      .sort((a, b) => a.r.top - b.r.top);
    const columns = [...main.querySelectorAll('.workspace-cols > *')].map((el) => visible(el)).filter(Boolean);
    for (const x of columns) for (const y of columns) {
      if (x === y || x.left >= y.left || x.right > y.left) continue;
      if (Math.abs(x.top - y.top) < 4 && Math.abs(x.bottom - y.bottom) > cfg.LIMITS.GAP_PX) {
        warn('uneven-columns', `${Math.round(Math.abs(x.bottom - y.bottom))}px between the ends of two workspace columns`);
      }
    }
    let bottom = null;
    for (const b of blocks) {
      if (bottom && b.r.top - bottom.r.bottom > cfg.LIMITS.GAP_PX && b.r.left < bottom.r.right && b.r.right > bottom.r.left) {
        warn('gap', `${Math.round(b.r.top - bottom.r.bottom)}px between ${label(bottom.el)} and ${label(b.el)}`);
      }
      if (!bottom || b.r.bottom > bottom.r.bottom) bottom = b;
    }
  }
  // A visible tab panel with nothing in flow in it. A floating pad is position: fixed, so it does not count.
  const inFlow = (el, panel) => {
    for (let n = el; n && n !== panel; n = n.parentElement) if (getComputedStyle(n).position === 'fixed') return false;
    return visible(el) !== null;
  };
  for (const panel of document.querySelectorAll('[role="tabpanel"]')) {
    if (!visible(panel)) continue;
    const controls = ['BUTTON', 'INPUT', 'SELECT', 'TEXTAREA', 'IMG', 'SVG', 'VIDEO'];
    const content = [...panel.querySelectorAll('*')].some((el) => inFlow(el, panel) && (controls.includes(el.tagName) || (el.children.length === 0 && el.textContent.trim() !== '')));
    if (!content) warn('empty-tab', label(panel));
  }
  const header = document.querySelector('header.app-header');
  const nav = document.querySelector('#main-nav');
  const firstLink = nav && nav.querySelector('a[href]');
  if (header && nav && firstLink && visible(nav) && getComputedStyle(nav).position === 'sticky') {
    const navTop = visible(firstLink);
    const headerBottom = header.getBoundingClientRect().bottom;
    if (navTop && navTop.top - headerBottom > cfg.LIMITS.TOP_BAND_PX) warn('nav-band', `${Math.round(navTop.top - headerBottom)}px under the top bar, before the side menu`);
  }

  // Dead space above the first block of the page, under the top bar. A wall header that slides away ends at the
  // top edge, so its band is 0 when it is hidden.
  // The workspace layout's navigation is a horizontal row under the top bar; it is part of the bar, not a band.
  const headerBox = header ? visible(header) : null;
  const navBox = nav ? visible(nav) : null;
  const navRow = navBox && navBox.width > navBox.height ? navBox : null;
  if (main) {
    let first = null;
    for (const el of main.children) {
      const r = visible(el);
      if (!r || r.height <= 8 || getComputedStyle(el).position === 'fixed') continue;
      if (first === null || r.top < first) first = r.top;
    }
    let top0 = headerBox ? headerBox.bottom : 0;
    if (navRow && first !== null && navRow.bottom <= first + 1) top0 = Math.max(top0, navRow.bottom);
    // A centred card (the sign-in card, an empty or error state) is placed on purpose, so the space above it is not a band.
    if (!cfg.centred && first !== null && first - top0 > cfg.LIMITS.TOP_BAND_PX) {
      warn('empty-band', `${Math.round(first - top0)}px of empty space above the first block`);
    }
  }

  // A floating panel over the player's own controls (the buttons and fields of the transport row).
  const overlap = (a, b) => {
    const w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
    const h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    return w > 4 && h > 4;
  };
  const controls = [...document.querySelectorAll('[data-player-controls] button, [data-player-controls] select, [data-player-controls] input')]
    .map((el) => ({ el, r: visible(el) }))
    .filter((c) => c.r);
  for (const f of document.querySelectorAll('[data-floating]')) {
    if (parseFloat(getComputedStyle(f).opacity) < 0.5) continue;
    const fr = visible(f);
    if (!fr) continue;
    const hit = controls.find((c) => overlap(fr, c.r));
    if (hit) warn('floating-covers-controls', `${label(f)} covers ${label(hit.el)}`);
  }

  // A time that is cut short. Only elements that clip their text are checked.
  const timed = /\d{1,2}:\d{2}|\d{2}\/\d{2}\/\d{4}/;
  for (const el of document.querySelectorAll('body *')) {
    if (el.childElementCount !== 0 || !timed.test(el.textContent || '') || !visible(el)) continue;
    const cs = getComputedStyle(el);
    if ((cs.textOverflow === 'ellipsis' || cs.overflow !== 'visible') && el.scrollWidth > el.clientWidth + 1) {
      warn('truncated-time', `${label(el)} "${el.textContent.trim().slice(0, 60)}"`);
    }
  }

  // Text contrast: the colour of each text against the colour behind it. A solid backdrop is read from the CSS (the
  // backgrounds of its ancestors, blended). Text with a picture or a gradient behind it is collected here and measured
  // on the screenshot pixels by sampleContrast, after the capture. Only dimmed, disabled, aria-hidden and
  // closed-disclosure text is exempt; each exemption is counted by its kind.
  const ctx = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
  const rgba = (css) => {
    ctx.clearRect(0, 0, 1, 1);
    ctx.fillStyle = 'rgba(0, 0, 0, 0)';
    ctx.fillStyle = css;
    ctx.fillRect(0, 0, 1, 1);
    const d = ctx.getImageData(0, 0, 1, 1).data;
    return [d[0], d[1], d[2], d[3] / 255];
  };
  const over = (top, bottom) => {
    const a = top[3];
    return [top[0] * a + bottom[0] * (1 - a), top[1] * a + bottom[1] * (1 - a), top[2] * a + bottom[2] * (1 - a), 1];
  };
  const backdrop = (el) => {
    const chain = [];
    for (let n = el; n; n = n.parentElement) chain.unshift(n);
    let base = [255, 255, 255, 1];
    for (const n of chain) {
      const c = rgba(getComputedStyle(n).backgroundColor);
      if (c[3] > 0) base = over(c, base);
    }
    return base;
  };
  const channel = (v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  const luminance = (c) => 0.2126 * channel(c[0]) + 0.7152 * channel(c[1]) + 0.0722 * channel(c[2]);
  const ratioOf = (a, b) => {
    const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };
  const exemptKind = (el) => {
    for (let n = el; n; n = n.parentElement) {
      if (parseFloat(getComputedStyle(n).opacity) < 1) return 'dimmed';
      if (n.matches('[disabled], [aria-disabled="true"]')) return 'disabled';
      if (n.matches('[aria-hidden="true"]')) return 'aria-hidden';
    }
    return null;
  };
  const inClosedDetails = (el) => {
    for (let n = el; n; n = n.parentElement) {
      if (n.tagName === 'DETAILS' && !n.open) {
        const summary = n.querySelector(':scope > summary');
        if (!summary || !summary.contains(el)) return true;
      }
    }
    return false;
  };
  const overScrim = (el) => {
    for (let n = el; n; n = n.parentElement) if (getComputedStyle(n).backgroundImage !== 'none') return true;
    return false;
  };
  const meets = (a, b) => a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
  const media = [...document.querySelectorAll('video, img, canvas')].map((m) => visible(m)).filter(Boolean);
  const exempt = { dimmed: 0, disabled: 0, 'aria-hidden': 0, 'closed-details': 0, covered: 0, 'behind-modal': 0 };
  // A modal dialog dims the page behind it by design: that page is inert, so its text is not read here.
  const modal = document.querySelector('[role="dialog"][aria-modal="true"]');
  const pixelTargets = [];
  let checked = 0;
  for (const el of document.querySelectorAll('body *')) {
    const text = [...el.childNodes].filter((n) => n.nodeType === 3).map((n) => n.textContent).join('').trim();
    if (!text) continue;
    const box = visible(el);
    if (!box) {
      if (inClosedDetails(el)) exempt['closed-details'] += 1;
      continue;
    }
    const kind = exemptKind(el);
    if (kind) {
      exempt[kind] += 1;
      continue;
    }
    if (modal && !modal.contains(el)) {
      exempt['behind-modal'] += 1;
      continue;
    }
    // Text under a surface painted above it, such as a drawer or an opaque overlay, is not on the screen. A translucent
    // overlay does not cover it: the pixels behind it are sampled below.
    const cx = box.left + box.width / 2;
    const cy = box.top + box.height / 2;
    const stack = cx >= 0 && cy >= 0 && cx < vw && cy < vh ? document.elementsFromPoint(cx, cy) : [];
    const own = stack.findIndex((e) => e === el || el.contains(e) || e.contains(el));
    if (own > 0 && stack.slice(0, own).some((e) => !e.contains(el) && rgba(getComputedStyle(e).backgroundColor)[3] >= 0.95)) {
      exempt.covered += 1;
      continue;
    }
    const cs = getComputedStyle(el);
    const size = parseFloat(cs.fontSize);
    const bold = parseInt(cs.fontWeight, 10) >= 700;
    const need = size >= 24 || (bold && size >= 18.66) ? cfg.LIMITS.CONTRAST_LARGE : cfg.LIMITS.CONTRAST_TEXT;
    // A picture under any part of the box, or a gradient in an ancestor: the pixels decide, including UI chrome over video.
    if (media.some((m) => meets(m, box)) || overScrim(el)) {
      if (cfg.phase === 'pixels') {
        pixelTargets.push({
          id: pixelTargets.length,
          label: label(el),
          text: text.slice(0, 40),
          box: { x: box.left + window.scrollX, y: box.top + window.scrollY, w: box.width, h: box.height },
          fg: rgba(cs.color),
          need,
        });
      }
      continue;
    }
    if (cfg.phase === 'pixels') continue;
    checked += 1;
    const bg = backdrop(el);
    const fg = over(rgba(cs.color), bg);
    const ratio = ratioOf(fg, bg);
    if (ratio < need) warn('low-contrast', `${ratio.toFixed(2)}:1, needs ${need}:1, ${label(el)} "${text.slice(0, 40)}"`);
  }
  if (cfg.phase === 'pixels') return { pixelTargets };

  // Touch targets on touch-width screens: a control smaller than the minimum is hard to tap.
  if (vw < cfg.LIMITS.TOUCH_MAX_WIDTH) {
    const targets = 'button, select, textarea, summary, [role="button"], a.btn, input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"])';
    for (const el of document.querySelectorAll(targets)) {
      if (!visible(el)) continue;
      // A visually hidden input (sr-only) is driven through its visible label, which is measured instead.
      if (el.classList.contains('sr-only')) continue;
      // A timeline marker is a 24 px icon on the bar; its minimum is the WCAG 2.2 AA size, since 44 px would overlap the next one.
      const min = el.closest('[data-testid="markers"]') ? 24 : cfg.LIMITS.TAP_PX;
      // The layout size, not the drawn box: an entrance animation scales a control for a moment (the drawn box is smaller).
      const w = el.offsetWidth;
      const h = el.offsetHeight;
      if (w >= min && h >= min) continue;
      const cs = getComputedStyle(el);
      warn('small-target', `${w}x${h} px (min-height ${cs.minHeight}, height ${cs.height}, box-sizing ${cs.boxSizing}), needs ${min}: ${label(el)}`);
    }
  }

  // Dead space in the page: a fixed element means the page must be captured at its full height, not by a full-page shot.
  let fixed = false;
  for (const el of document.body.querySelectorAll('*')) {
    if (getComputedStyle(el).position === 'fixed' && visible(el)) { fixed = true; break; }
  }

  // Keep the first few warnings of each kind; the case says how many were left out.
  const kept = [];
  const counts = {};
  for (const w of warnings) {
    counts[w.kind] = (counts[w.kind] ?? 0) + 1;
    if (counts[w.kind] <= cfg.LIMITS.CAP_PER_KIND) kept.push(w);
  }
  for (const [kind, n] of Object.entries(counts)) {
    if (n > cfg.LIMITS.CAP_PER_KIND) kept.push({ kind, detail: `${n - cfg.LIMITS.CAP_PER_KIND} more of this kind` });
  }

  return { overflow, focus, warnings: kept, contrast: { checked, exempt }, scrollHeight: doc.scrollHeight, viewport: { width: vw, height: vh }, fixed };
}

/**
 * Page side: reads the screenshot (a data URL) and returns, for each text box, the contrast of the text colour
 * against the backdrop pixels inside the box. Glyph pixels (close to the text colour) are left out; the result is the
 * contrast at the worst tenth of the rest, so one bright patch in a dark box does not hide a dark one. When every
 * pixel is glyph-like, all pixels are used, so text that matches its backdrop still fails.
 */
async function sampleContrast({ dataUrl, targets, cfg }) {
  const img = new Image();
  img.src = dataUrl;
  await img.decode();
  const canvas = document.createElement('canvas');
  canvas.width = img.naturalWidth;
  canvas.height = img.naturalHeight;
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  ctx.drawImage(img, 0, 0);
  const channel = (v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  };
  const lum = (c) => 0.2126 * channel(c[0]) + 0.7152 * channel(c[1]) + 0.0722 * channel(c[2]);
  const ratio = (a, b) => {
    const [hi, lo] = [lum(a), lum(b)].sort((x, y) => y - x);
    return (hi + 0.05) / (lo + 0.05);
  };
  const keyOf = (px) => ((px[0] >> 4) << 8) | ((px[1] >> 4) << 4) | (px[2] >> 4);
  return targets.map((t) => {
    const x0 = Math.max(0, Math.floor(t.box.x));
    const y0 = Math.max(0, Math.floor(t.box.y));
    const x1 = Math.min(canvas.width, Math.ceil(t.box.x + t.box.w));
    const y1 = Math.min(canvas.height, Math.ceil(t.box.y + t.box.h));
    if (x1 <= x0 || y1 <= y0) return { id: t.id, ratio: null };
    const d = ctx.getImageData(x0, y0, x1 - x0, y1 - y0).data;
    const [fr, fgc, fb, fa] = t.fg;
    const all = [];
    for (let i = 0; i < d.length; i += 4) all.push([d[i], d[i + 1], d[i + 2]]);
    // Glyph pixels are close to the text colour. The rest are candidates for the backdrop.
    const pixels = all.filter((px) => Math.hypot(px[0] - fr, px[1] - fgc, px[2] - fb) >= cfg.GLYPH_DISTANCE);
    // A box that is mostly one colour (a panel, a bar, a badge) has that colour as its backdrop. Then only pixels close
    // to it count, so the anti-aliased edges of the glyphs (between the text and the backdrop) are not read as backdrop.
    const bins = new Map();
    for (const px of pixels) {
      const k = keyOf(px);
      bins.set(k, (bins.get(k) ?? 0) + 1);
    }
    let top = null;
    let topN = 0;
    for (const [k, n] of bins) if (n > topN) { top = k; topN = n; }
    let dom = null;
    if (topN >= pixels.length * 0.5) {
      const bin = pixels.filter((px) => keyOf(px) === top);
      dom = [0, 1, 2].map((c) => bin.reduce((s, px) => s + px[c], 0) / bin.length);
    }
    const values = [];
    for (const px of pixels) {
      if (dom && Math.hypot(px[0] - dom[0], px[1] - dom[1], px[2] - dom[2]) > cfg.BACKDROP_DISTANCE) continue;
      const eff = [fr * fa + px[0] * (1 - fa), fgc * fa + px[1] * (1 - fa), fb * fa + px[2] * (1 - fa)];
      values.push(ratio(eff, px));
    }
    if (values.length === 0) {
      for (const px of all) values.push(ratio([fr * fa + px[0] * (1 - fa), fgc * fa + px[1] * (1 - fa), fb * fa + px[2] * (1 - fa)], px));
    }
    values.sort((a, b) => a - b);
    return { id: t.id, ratio: values[Math.floor((values.length - 1) * cfg.SAMPLE_PERCENTILE)] };
  });
}

/** Keeps the first warnings of a kind, as measure does, and says how many were left out. */
function capWarnings(list) {
  const kept = list.slice(0, LIMITS.CAP_PER_KIND);
  if (list.length > LIMITS.CAP_PER_KIND) kept.push({ kind: list[0].kind, detail: `${list.length - LIMITS.CAP_PER_KIND} more of this kind` });
  return kept;
}

async function runCase(browser, opts, c, shotsDir) {
  const { scenario: s, layout, theme, viewport } = c;
  const started = Date.now();
  const base = opts.baseUrl ?? c.base;
  const result = {
    id: s.id,
    group: s.group,
    layout,
    theme,
    viewport: viewport.name,
    route: s.route,
    locale: s.locale ?? 'en',
    status: 'ok',
    issues: [],
    warnings: [],
    notes: [],
    consoleAllowed: [],
  };
  const context = await browser.newContext({
    viewport: { width: viewport.width, height: viewport.height },
    reducedMotion: s.motion === 'no-preference' ? 'no-preference' : 'reduce',
    deviceScaleFactor: 1,
  });
  try {
    const page = await context.newPage();
    const pageErrors = [];
    const consoleErrors = [];
    const responses = [];
    page.on('pageerror', (e) => pageErrors.push(e.message.slice(0, 300)));
    page.on('console', (m) => {
      if (m.type() !== 'error') return;
      const url = m.location()?.url ?? '';
      consoleErrors.push({ text: m.text().slice(0, 300), url });
    });
    page.on('response', (r) => {
      if (r.status() >= 400) responses.push({ status: r.status(), url: r.url(), method: r.request().method() });
    });

    await context.addInitScript((init) => {
      if (window.sessionStorage.getItem('qa-init-done')) return;
      window.sessionStorage.setItem('qa-init-done', '1');
      for (const [k, v] of Object.entries(init)) window.localStorage.setItem(k, JSON.stringify(v));
    }, s.init ?? {});

    // Settings come from the harness, so the layout, theme and language of each case are exact.
    const appearance = { default_layout: layout, default_theme: theme };
    const userSettings = { layout, theme, ...(s.locale ? { language: s.locale } : {}), ...(s.avatar !== undefined ? { avatar: s.avatar } : {}) };
    const answerFor = (req, path) =>
      (s.answers ?? []).find((a) => a.method === req.method() && (typeof a.path === 'string' ? a.path === path : a.path.test(path)));
    await page.route('**/api/v1/**', async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
      // A scenario's own answer is given here and never reaches the hub.
      const answer = answerFor(req, path);
      if (answer) {
        if (answer.edit) {
          const res = await route.fetch();
          const body = await res.json().catch(() => ({}));
          return route.fulfill({ status: res.status(), contentType: 'application/json', body: JSON.stringify(answer.edit(body)) });
        }
        if (answer.raw) return route.fulfill({ status: answer.status ?? 200, contentType: answer.raw.type, body: answer.raw.bytes });
        return route.fulfill({ status: answer.status ?? 200, contentType: 'application/json', body: JSON.stringify(answer.body ?? {}) });
      }
      const upgradePath = /^\/api\/v1\/live-sessions\/([^/]+)\/upgrade$/.exec(path);
      if (req.method() === 'POST' && upgradePath) {
        const sessionId = upgradePath[1];
        return route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({
            hd_state: 'unavailable',
            retry_after_ms: 0,
            hd_path: `/api/v1/live-sessions/${sessionId}/hd`,
            hd_playlist_path: null,
            hd_reason: 'pool_disabled',
            source: 'storage',
            degraded_reason: null,
          }),
        });
      }
      if (req.method() === 'POST' && /^\/api\/v1\/cameras\/[^/]+\/live$/.test(path)) {
        const body = req.postDataJSON();
        return route.continue({ postData: JSON.stringify({ ...body, profile_preference: 'sd' }) });
      }
      if (req.method() !== 'GET') {
        // Opening and closing a live view are reads of the video: the player cannot show a camera without them.
        if (ALLOWED_WRITES.some(([method, pattern]) => method === req.method() && pattern.test(path))) return route.continue();
        return route.fulfill({ status: 501, contentType: 'application/json', body: JSON.stringify({ code: 'qa_read_only', message: 'The visual QA harness does not write.' }) });
      }
      if (path === '/api/v1/me/settings' || path === '/api/v1/settings/appearance') {
        const res = await route.fetch().catch(() => null);
        if (!res) return route.abort();
        const body = await res.json().catch(() => ({}));
        const merged = path === '/api/v1/me/settings' ? { ...body, ...userSettings } : { ...body, ...appearance };
        return route.fulfill({ status: res.status(), contentType: 'application/json', body: JSON.stringify(merged) });
      }
      return route.continue();
    });

    if (!s.signedOut) {
      // The hub checks the Origin of a session request, as the browser sends it on the sign-in form.
      const signIn = await context.request.post(base + '/api/v1/session', { data: opts.account, headers: { Origin: base } });
      if (!signIn.ok()) throw new Error(`sign-in refused: HTTP ${signIn.status()}`);
    }
    await page.goto(base + '/#' + s.route, { waitUntil: 'load' });
    await settle(page);

    if (s.setup) {
      try {
        await s.setup(page);
        await settle(page);
      } catch (err) {
        if (err instanceof NotApplicable) {
          result.status = 'skip';
          result.notes.push(err.message);
          await context.close();
          result.ms = Date.now() - started;
          return result;
        }
        if (err instanceof ExpectFailed) {
          result.issues.push({ check: 'expectation', detail: err.message });
        } else {
          result.status = 'error';
          result.issues.push({ check: 'setup', detail: err.message.split('\n')[0].slice(0, 300) });
        }
      }
    }

    if (s.expect) {
      try {
        await s.expect(page);
      } catch (err) {
        result.issues.push({ check: 'expectation', detail: err instanceof ExpectFailed ? err.message : `could not check: ${err.message.split('\n')[0].slice(0, 200)}` });
      }
    }

    const measured = await page.evaluate(measure, { LIMITS, centred: !!s.signedOut || !!s.centred, phase: 'layout' });
    result.scrollHeight = measured.scrollHeight;
    result.viewportSize = measured.viewport;
    if (measured.overflow.scrollWidth > measured.overflow.clientWidth) {
      result.issues.push({ check: 'horizontal-overflow', detail: measured.overflow });
    }
    if (measured.focus.state === 'hidden' || measured.focus.state === 'offscreen') {
      result.issues.push({ check: 'focus-not-visible', detail: measured.focus });
    }
    result.focus = measured.focus;
    result.warnings.push(...measured.warnings);
    result.contrast = measured.contrast;

    for (const e of pageErrors) result.issues.push({ check: 'page-error', detail: e });
    const allowed = new Map((s.allowStatus ?? []).map((n) => [n, 'expected for this state']));
    for (const e of consoleErrors) {
      const hit = responses.find((r) => e.url && r.url === e.url);
      const status = hit?.status ?? parseStatus(e.text);
      const path = e.url ? new URL(e.url).pathname : '';
      if (status === 404 && e.url && IDLE_CAPTURE.test(path)) {
        result.consoleAllowed.push({ status, reason: 'no recording is running on this camera', text: e.text, url: e.url });
        continue;
      }
      if (status === 501 && hit?.method === 'GET' && UNIMPLEMENTED_GET.test(path)) {
        result.consoleAllowed.push({ status, reason: 'the hub does not implement this route yet', text: e.text, url: e.url });
        continue;
      }
      // Writes never reach the hub: the harness answers them 501 itself.
      if (status === 501 && hit?.method && hit.method !== 'GET') {
        result.consoleAllowed.push({ status, reason: 'refused by the read-only harness', text: e.text, url: e.url });
        continue;
      }
      if (status && allowed.has(status)) {
        result.consoleAllowed.push({ status, reason: allowed.get(status), text: e.text, url: e.url });
        continue;
      }
      // The sign-in screen asks who is signed in before anyone is; that 401 is the expected answer.
      if (s.signedOut && status === 401) {
        result.consoleAllowed.push({ status, reason: 'the sign-in screen asks who is signed in first', text: e.text, url: e.url });
        continue;
      }
      if (/net::ERR_ABORTED/.test(e.text)) continue;
      result.issues.push({ check: 'console-error', detail: { text: e.text, url: e.url, status: status ?? null } });
    }

    // A page with fixed elements (the wall's header, a floating pad) is captured at its full height by resizing the
    // viewport: a full-page shot would place those elements at the wrong height. Other pages use a full-page shot.
    const tall = measured.scrollHeight > viewport.height + 1;
    const resized = measured.fixed && tall;
    if (resized) {
      await page.setViewportSize({ width: viewport.width, height: measured.scrollHeight });
      await page.waitForTimeout(400);
    }
    result.capture = resized ? 'viewport-resized' : 'full-page';
    const shot = join(shotsDir, `${s.id}.png`);
    await page.screenshot({ path: shot, fullPage: !resized, animations: 'disabled', caret: 'hide' });

    // Text over a picture or a gradient is measured on the pixels behind it, in the screenshot as drawn.
    const pixels = await page.evaluate(measure, { LIMITS, centred: false, phase: 'pixels' });
    const sampled = pixels.pixelTargets.length
      ? await page.evaluate(sampleContrast, {
        dataUrl: `data:image/png;base64,${(await readFile(shot)).toString('base64')}`,
        targets: pixels.pixelTargets,
        cfg: { GLYPH_DISTANCE: LIMITS.GLYPH_DISTANCE, BACKDROP_DISTANCE: LIMITS.BACKDROP_DISTANCE, SAMPLE_PERCENTILE: LIMITS.SAMPLE_PERCENTILE },
      })
      : [];
    const pixelWarnings = [];
    let unsampled = 0;
    for (const t of pixels.pixelTargets) {
      const hit = sampled.find((x) => x.id === t.id);
      if (!hit || hit.ratio === null) {
        unsampled += 1;
        continue;
      }
      if (hit.ratio < t.need) {
        pixelWarnings.push({ kind: 'low-contrast-pixels', detail: `${hit.ratio.toFixed(2)}:1 on the pixels behind the text, needs ${t.need}:1, ${t.label} "${t.text}"` });
      }
    }
    result.warnings.push(...capWarnings(pixelWarnings));
    result.contrast = { ...result.contrast, sampled: pixels.pixelTargets.length - unsampled, unsampled };
  } catch (err) {
    result.status = 'error';
    result.issues.push({ check: 'harness', detail: err.message.split('\n')[0].slice(0, 400) });
  } finally {
    await context.close();
  }
  if (result.status !== 'error' && result.status !== 'skip') {
    if (result.issues.length) result.status = 'fail';
    else if (result.warnings.length) result.status = 'warn';
  }
  result.ms = Date.now() - started;
  return result;
}

function parseStatus(text) {
  const m = /status of (\d{3})/.exec(text);
  return m ? Number(m[1]) : null;
}

/** Waits for the app to fetch and draw what it shows. Polling pages never go idle, so the wait is short. */
async function settle(page) {
  await page.waitForLoadState('load').catch(() => {});
  await page.waitForLoadState('networkidle', { timeout: 3000 }).catch(() => {});
  await page.waitForTimeout(700);
}

// ---------------------------------------------------------------- report

function shotPaths(out, c) {
  const dir = join(out, 'shots', c.layout, c.theme, c.viewport.name);
  return { dir, png: join(dir, `${c.scenario.id}.png`), json: join(dir, `${c.scenario.id}.json`) };
}

const esc = (s) => String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

/** Adds up the contrast counts of every case: measured in CSS, sampled from pixels, unsampled, and exemptions by kind. */
function tallyContrast(results) {
  const t = { checked: 0, sampled: 0, unsampled: 0, exempt: { dimmed: 0, disabled: 0, 'aria-hidden': 0, 'closed-details': 0, covered: 0, 'behind-modal': 0 } };
  for (const r of results) {
    const c = r.contrast;
    if (!c) continue;
    t.checked += c.checked;
    t.sampled += c.sampled ?? 0;
    t.unsampled += c.unsampled ?? 0;
    for (const [k, v] of Object.entries(c.exempt)) t.exempt[k] = (t.exempt[k] ?? 0) + v;
  }
  return t;
}

function contactSheet(results, out) {
  const contrast = tallyContrast(results);
  const counts = { ok: 0, warn: 0, fail: 0, error: 0, skip: 0 };
  for (const r of results) counts[r.status] = (counts[r.status] ?? 0) + 1;
  const order = { fail: 0, error: 1, warn: 2, ok: 3, skip: 4 };
  const rows = [...results].sort((a, b) => order[a.status] - order[b.status] || a.id.localeCompare(b.id));
  const card = (r) => {
    const rel = `shots/${r.layout}/${r.theme}/${r.viewport}/${r.id}.png`;
    const notes = [
      ...r.issues.map((i) => `<li class="${i.check === 'setup' || i.check === 'harness' ? 'err' : 'fail'}">${esc(i.check)}: ${esc(typeof i.detail === 'string' ? i.detail : JSON.stringify(i.detail)).slice(0, 320)}</li>`),
      ...r.warnings.map((w) => `<li class="warn">${esc(w.kind)}: ${esc(w.detail)}</li>`),
      ...r.notes.map((n) => `<li class="skip">skipped: ${esc(n)}</li>`),
    ];
    const below = r.scrollHeight > (r.viewportSize?.height ?? 0) + 1 ? ` · page ${r.scrollHeight - r.viewportSize.height}px below the fold` : '';
    return `<figure class="card ${r.status}" data-status="${r.status}" data-layout="${r.layout}" data-theme="${r.theme}" data-viewport="${r.viewport}" data-group="${r.group}">
  <a href="${esc(rel)}"><img loading="lazy" src="${esc(rel)}" alt=""></a>
  <figcaption><strong>${esc(r.id)}</strong> <span class="badge ${r.status}">${r.status}</span><br>${esc(r.layout)} · ${esc(r.theme)} · ${esc(r.viewport)}${below}
  ${notes.length ? `<ul>${notes.join('')}</ul>` : ''}</figcaption>
</figure>`;
  };
  const html = `<!doctype html><html lang="en"><meta charset="utf-8"><title>Picket visual QA</title>
<style>
body{font:13px system-ui,sans-serif;margin:16px;background:#111;color:#ddd}
header{display:flex;gap:16px;align-items:baseline;flex-wrap:wrap;margin-bottom:12px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:12px}
.card{margin:0;background:#1b1f27;border:1px solid #2b3240;border-radius:6px;padding:6px}
.card img{width:100%;height:auto;display:block;background:#000;border-radius:3px}
.card.fail{border-color:#c0302d}.card.error{border-color:#c98a00}.card.warn{border-color:#8a6d00}
.badge{padding:0 6px;border-radius:9px;font-size:11px;color:#000;background:#777}
.badge.skip{background:#556}.badge.ok{background:#34c06e}.badge.warn{background:#e0a526}.badge.fail{background:#ff6b66}.badge.error{background:#e0a526}
ul{margin:4px 0 0;padding-left:16px}li.fail{color:#ff8a86}li.warn{color:#f0c060}li.err{color:#f0c060}li.skip{color:#9aa3b8}
</style>
<header><h1 style="font-size:16px;margin:0">Picket visual QA</h1>
<span>${results.length} cases</span><span>contrast: ${contrast.checked} measured in CSS, ${contrast.sampled} sampled from pixels, ${contrast.unsampled} not sampled. Exempt: dimmed ${contrast.exempt.dimmed}, disabled ${contrast.exempt.disabled}, aria-hidden ${contrast.exempt['aria-hidden']}, closed details ${contrast.exempt['closed-details']}, covered ${contrast.exempt.covered}, behind a dialog ${contrast.exempt['behind-modal'] ?? 0}</span><span class="badge ok">${counts.ok} ok</span><span class="badge warn">${counts.warn} warn</span><span class="badge fail">${counts.fail} fail</span><span class="badge error">${counts.error} error</span><span class="badge skip">${counts.skip} skipped</span></header>
<div class="grid">${rows.map(card).join('\n')}</div></html>`;
  return { html, counts, contrast };
}

// ---------------------------------------------------------------- main

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.help) {
    console.log(`usage: node qa/visual.mjs [--layout classic,workspace,wall] [--route live,camera,...] [--viewport 1440x900,...]
                          [--theme graphite,light] [--base-url URL] [--out DIR] [--jobs N] [--shard i/n] [--list]
  --shard i/n runs every n-th case (1-based i); each shard writes reports/shard-i-of-n.json, and the summary
  is rebuilt from all reports in the output directory. See qa/README.md for the loop over shards.
  --route accepts a group (live, camera, media, events, exports, cameras, users, settings, locale, a11y, system,
  signin, menu, account) or a scenario id. Without --base-url the harness starts the mock hub itself; scenarios marked
  mock-only (a probe, a failure that needs the mock) run only then.
  --base-url targets a running hub: sign in with PICKET_QA_USER and PICKET_QA_PASSWORD. Writes are refused locally.
  PLAYWRIGHT_MODULE, PICKET_CHROMIUM: see qa/README.md.`);
    return;
  }
  const all = buildCases(opts);
  const cases = opts.shard ? all.filter((_, i) => i % opts.shard.total === opts.shard.index - 1) : all;
  if (opts.list) {
    for (const c of cases) console.log(`${c.layout} ${c.theme} ${c.viewport.name} ${c.scenario.id}`);
    console.log(`${cases.length} cases`);
    return;
  }
  if (cases.length === 0) throw new Error('no case matches these filters');

  if (opts.baseUrl) {
    const user = process.env.PICKET_QA_USER;
    const password = process.env.PICKET_QA_PASSWORD;
    if (!user || !password) throw new Error('--base-url needs PICKET_QA_USER and PICKET_QA_PASSWORD in the environment');
    opts.account = { user_name: user, password };
  } else {
    opts.account = MOCK_ACCOUNT;
  }

  const playwright = await loadPlaywright();
  const version = playwrightVersion(process.env.PLAYWRIGHT_MODULE);
  if (version !== PLAYWRIGHT_PIN) console.warn(`Playwright ${version} is installed; the results were taken with ${PLAYWRIGHT_PIN}. Compare with care.`);
  const mock = opts.baseUrl ? null : await startMock();
  const base = opts.baseUrl ?? mock.base;
  const launch = { executablePath: process.env.PICKET_CHROMIUM || undefined };
  const browser = await playwright.chromium.launch(launch).catch((err) => {
    throw new Error(`cannot start Chromium (${err.message.split('\n')[0]}). Install it with npx playwright@${PLAYWRIGHT_PIN} install chromium or set PICKET_CHROMIUM.`);
  });
  const results = [];
  try {
    await mkdir(opts.out, { recursive: true });
    const queue = cases.map((c) => ({ ...c, base }));
    let done = 0;
    const worker = async () => {
      for (let c = queue.shift(); c; c = queue.shift()) {
        const paths = shotPaths(opts.out, c);
        await mkdir(paths.dir, { recursive: true });
        const r = await runCase(browser, opts, c, paths.dir);
        await writeFile(paths.json, JSON.stringify(r, null, 2));
        results.push(r);
        done++;
        const detail = [...r.issues.map((i) => i.check), ...r.warnings.map((w) => w.kind), ...r.notes.map(() => 'skipped')].join(', ');
        console.log(`${String(done).padStart(4)}/${cases.length} ${r.status.padEnd(5)} ${r.layout}/${r.theme}/${r.viewport}/${r.id}${detail ? ` (${detail})` : ''}`);
      }
    };
    await Promise.all(Array.from({ length: Math.min(opts.jobs, cases.length) }, worker));
  } finally {
    await browser.close();
    mock?.stop();
  }

  // Each run writes its own report under reports/. A full run replaces shard files and a shard replaces a full run,
  // so one output directory holds one set. The summary is rebuilt from every report in the directory.
  const reports = join(opts.out, 'reports');
  await mkdir(reports, { recursive: true });
  const own = opts.shard ? `shard-${opts.shard.index}-of-${opts.shard.total}.json` : 'all.json';
  for (const f of await readdir(reports)) {
    if (!f.endsWith('.json') || f === own) continue;
    if (opts.shard ? f === 'all.json' : f.startsWith('shard-')) await rm(join(reports, f));
  }
  const generated = new Date().toISOString();
  await writeFile(join(reports, own), JSON.stringify({ generated, results }, null, 2));
  const files = (await readdir(reports)).filter((f) => f.endsWith('.json')).sort();
  const merged = [];
  for (const f of files) merged.push(...JSON.parse(await readFile(join(reports, f), 'utf8')).results);
  const seen = new Set();
  for (const r of merged) {
    const key = `${r.layout}/${r.theme}/${r.viewport}/${r.id}`;
    if (seen.has(key)) throw new Error(`${key} is in more than one report; delete ${reports} and run the set again`);
    seen.add(key);
  }
  merged.sort((a, b) => a.id.localeCompare(b.id) || a.layout.localeCompare(b.layout));
  const { html, counts, contrast } = contactSheet(merged, opts.out);
  await writeFile(join(opts.out, 'index.html'), html);
  await writeFile(
    join(opts.out, 'report.json'),
    JSON.stringify({ generated, target: opts.baseUrl ?? 'mock hub (started by the harness)', playwright: { installed: version, pinned: PLAYWRIGHT_PIN }, limits: LIMITS, reports: files, counts, contrast, results: merged }, null, 2),
  );
  console.log(`\n${results.length} cases in this run, ${merged.length} in the report: ${counts.ok} ok, ${counts.warn} warn, ${counts.fail} fail, ${counts.error} error, ${counts.skip} skipped`);
  console.log(`contact sheet: ${join(opts.out, 'index.html')}`);
  if (counts.fail || counts.error) process.exitCode = 1;
}

main().catch((err) => {
  console.error(err.message);
  process.exit(2);
});
