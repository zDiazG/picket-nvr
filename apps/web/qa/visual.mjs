// Visual QA harness for the browser interface. A development tool, not part of ci/check.
//
// It visits every route and the key states of the interface for a matrix of page layouts, themes
// and viewports. Each case gets a full-page PNG and a JSON report with automatic checks: horizontal
// overflow, page errors, console errors (known 501 answers are allowed), whether the focused element
// is on screen, and two layout heuristics (large gaps between blocks, and a gap under the top bar of
// the side menu). The report and a contact sheet (index.html) go to the output directory.
//
// The browser never writes to the hub: every request other than GET is answered by the harness with
// 501, except starting and ending a live view, so a PTZ move, a save or a recording cannot reach a real hub.
//
// Usage: see apps/web/qa/README.md. Run `node qa/visual.mjs --help` for the options.

import { spawn } from 'node:child_process';
import { mkdir, writeFile } from 'node:fs/promises';
import { createServer } from 'node:net';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const WEB = resolve(HERE, '..');
const DEFAULT_OUT = join(WEB, 'qa-output');
const LAYOUTS = ['classic', 'workspace', 'wall'];
const THEMES = ['graphite', 'light'];
const VIEWPORTS = [
  { name: '1440x900', width: 1440, height: 900 },
  { name: '1024x768', width: 1024, height: 768 },
  { name: '390x844', width: 390, height: 844 },
  { name: '360x740', width: 360, height: 740 },
];
/** Gaps between blocks taller than this are reported as a warning. The interface spaces blocks by 8 to 12 px. */
const GAP_PX = 40;
/** Mock hub account. The mock's data is synthetic; a real hub needs PICKET_QA_USER and PICKET_QA_PASSWORD. */
const MOCK_ACCOUNT = { user_name: 'demo', password: 'demo-password-123' };
/** The only non-GET requests the page may send to a hub: start and end a live view. Nothing else reaches it. */
const ALLOWED_WRITES = [
  ['POST', /^\/api\/v1\/cameras\/[^/]+\/live$/],
  ['DELETE', /^\/api\/v1\/live-sessions\/[^/]+$/],
];
/** Responses that are expected: the mock answers 501 for the areas it does not implement. */
const ALLOWED_STATUS = new Map([[501, 'not implemented or read-only harness']]);

// ---------------------------------------------------------------- scenarios

const CAM_FRONT = 'cam01';
const CAM_GARAGE = 'cam02';

/**
 * Clicks the first visible match; returns false when nothing matched, so a state that a layout lacks is skipped.
 * The wall layout hides its header and controls after a few idle seconds, and they come back on pointer
 * movement. A move into the middle of the page brings them back, as a visitor's pointer would.
 */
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

const tab = (name) => (page) => page.getByRole('tab', { name, exact: true });

/** The wall layout keeps its camera panels in a drawer; the other layouts show them in place. */
async function openWallDrawer(page) {
  return clickIfPresent(page, page.getByRole('button', { name: 'Clips and PTZ' }));
}

/** Each scenario: a route, the layouts it applies to, and setup steps run after the page settles. */
const SCENARIOS = [
  { id: 'live', group: 'live', route: '/' },
  { id: 'live-move', group: 'live', route: '/', layouts: ['classic', 'workspace'], setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: /^Move camera / }))) },
  { id: 'live-focus', group: 'live', route: '/', layouts: ['workspace'], setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: /large$/ }))) },
  { id: 'camera', group: 'camera', route: `/camera/${CAM_FRONT}` },
  { id: 'camera-collapsed', group: 'camera', route: `/camera/${CAM_FRONT}`, layouts: ['workspace'], setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: 'Show or hide the camera panels' }))) },
  { id: 'camera-details', group: 'camera', route: `/camera/${CAM_FRONT}`, layouts: ['workspace'], setup: async (page) => must(await clickIfPresent(page, tab('Details')(page))) },
  { id: 'camera-ptz-floating', group: 'camera', route: `/camera/${CAM_GARAGE}`, init: { 'picket.ptz.view': { floating: true, box: null, pinned: false } }, setup: ptzTab },
  { id: 'camera-ptz-docked', group: 'camera', route: `/camera/${CAM_GARAGE}`, init: { 'picket.ptz.view': { floating: false, box: null, pinned: false } }, setup: ptzTab },
  { id: 'camera-ptz-pinned', group: 'camera', route: `/camera/${CAM_GARAGE}`, init: { 'picket.ptz.view': { floating: true, box: null, pinned: true } }, setup: ptzTab },
  { id: 'camera-record-error', group: 'camera', route: `/camera/${CAM_FRONT}`, mockOnly: true, setup: async (page) => {
    must(await clickIfPresent(page, page.getByRole('button', { name: 'Record', exact: true })));
    await page.getByRole('status').first().waitFor({ timeout: 5000 });
  } },
  { id: 'media', group: 'media', route: '/media' },
  { id: 'events', group: 'events', route: '/events' },
  { id: 'exports', group: 'exports', route: '/exports' },
  { id: 'cameras', group: 'cameras', route: '/cameras' },
  { id: 'cameras-new', group: 'cameras', route: '/cameras/new' },
  { id: 'cameras-import', group: 'cameras', route: '/cameras/import' },
  { id: 'camera-detail', group: 'cameras', route: `/cameras/${CAM_FRONT}` },
  { id: 'users', group: 'users', route: '/users' },
  { id: 'settings-general', group: 'settings', route: '/settings/general' },
  { id: 'settings-storage', group: 'settings', route: '/settings/storage' },
  { id: 'settings-notifications', group: 'settings', route: '/settings/notifications' },
  { id: 'settings-appearance', group: 'settings', route: '/settings/appearance' },
  { id: 'settings-account', group: 'settings', route: '/settings/account' },
  { id: 'settings-sign-up', group: 'settings', route: '/settings/sign-up' },
  { id: 'settings-nodes', group: 'settings', route: '/settings/nodes' },
  { id: 'system', group: 'system', route: '/system' },
  { id: 'not-found', group: 'system', route: '/no-such-page' },
  { id: 'signin', group: 'signin', route: '/', signedOut: true },
  { id: 'menu-side', group: 'menu', route: '/', setup: async (page) => must(await clickIfPresent(page, page.locator('button.menu-toggle'))) },
  { id: 'menu-notify', group: 'menu', route: '/', setup: async (page) => must(await clickIfPresent(page, page.getByRole('button', { name: /^Notifications:/ }))) },
  { id: 'menu-wall-drawer', group: 'menu', route: `/camera/${CAM_GARAGE}`, layouts: ['wall'], setup: async (page) => must(await openWallDrawer(page)) },
];

/** Opens the PTZ tab in the workspace, or the wall drawer. Classic shows the pad in place, so it has nothing to open. */
async function ptzTab(page) {
  if (await clickIfPresent(page, tab('PTZ')(page))) return;
  await openWallDrawer(page);
}

/** The control a scenario needs is not drawn on this screen: the case is skipped, not failed. */
class NotApplicable extends Error {}

function must(ok) {
  if (!ok) throw new NotApplicable('control not drawn on this screen');
}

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
    else throw new Error(`unknown option ${a}`);
  }
  for (const l of opts.layouts) if (!LAYOUTS.includes(l)) throwUnknown('layout', l);
  for (const t of opts.themes) if (!THEMES.includes(t)) throwUnknown('theme', t);
  return opts;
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
    console.error('Playwright is not available. Install it without saving it to package.json, then run the harness:');
    console.error('  npm install --no-save playwright && npx playwright install chromium');
    console.error('or set PLAYWRIGHT_MODULE to the playwright module entry. Cause: ' + err.message.split('\n')[0]);
    process.exit(2);
  }
}

/** The page-side checks: run after the setup, on the settled page. */
const MEASURE = `(() => {
  const doc = document.documentElement;
  const vw = doc.clientWidth;
  const vh = window.innerHeight;
  const visible = (el) => {
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) return null;
    for (let n = el; n; n = n.parentElement) {
      const cs = getComputedStyle(n);
      if (cs.display === 'none' || n.hidden) return null;
      if (cs.visibility === 'hidden') return null;
    }
    return r;
  };
  const label = (el) => {
    const name = el.getAttribute('aria-label') || el.getAttribute('data-testid') || el.id;
    const cls = typeof el.className === 'string' ? el.className.trim().split(/\\s+/).slice(0, 2).join('.') : '';
    return (el.tagName.toLowerCase() + (name ? '[' + name.slice(0, 60) + ']' : '') + (cls ? '.' + cls : '')).slice(0, 140);
  };
  const offenders = [];
  for (const el of document.querySelectorAll('body *')) {
    const r = visible(el);
    if (!r) continue;
    if (r.right > vw + 0.5) {
      let p = el.parentElement;
      let contained = false;
      while (p && p !== document.body) {
        const ox = getComputedStyle(p).overflowX;
        if ((ox === 'auto' || ox === 'scroll' || ox === 'hidden') && p.scrollWidth > p.clientWidth) { contained = true; break; }
        p = p.parentElement;
      }
      if (!contained) offenders.push({ el: label(el), right: Math.round(r.right) });
    }
  }
  const overflow = { scrollWidth: doc.scrollWidth, clientWidth: vw, offenders: offenders.slice(0, 6) };

  const active = document.activeElement;
  let focus = { state: 'none' };
  if (active && active !== document.body) {
    const r = visible(active);
    if (!r) focus = { state: 'hidden', el: label(active) };
    else if (r.bottom < 0 || r.top > vh || r.right < 0 || r.left > vw) focus = { state: 'offscreen', el: label(active) };
    else focus = { state: 'visible', el: label(active) };
  }

  // Heuristics: a large gap between the blocks of <main>, and a gap under the top bar of the side menu.
  const warnings = [];
  const main = document.querySelector('main');
  if (main) {
    const blocks = [...main.querySelectorAll(':scope > *, :scope > * > .workspace-cols > *, :scope > * > .workspace-cols > * > *')]
      .map((el) => ({ el, r: visible(el) }))
      .filter((b) => b.r && b.r.width > 40 && b.r.height > 8)
      .sort((a, b) => a.r.top - b.r.top);
    // Side-by-side columns of the workspace camera page: when one column ends well above the other, the
    // space under it is dead.
    const columns = [...main.querySelectorAll('.workspace-cols > *')].map((el) => visible(el)).filter(Boolean);
    for (const x of columns) for (const y of columns) {
      if (x === y || x.left >= y.left || x.right > y.left) continue;
      if (Math.abs(x.top - y.top) < 4 && Math.abs(x.bottom - y.bottom) > ${GAP_PX}) warnings.push({ kind: 'uneven-columns', px: Math.round(Math.abs(x.bottom - y.bottom)), first: 'workspace columns end at different heights' });
    }
    let bottom = null;
    for (const b of blocks) {
      if (bottom && b.r.top - bottom.r.bottom > ${GAP_PX} && b.r.left < bottom.r.right && b.r.right > bottom.r.left) {
        warnings.push({ kind: 'gap', px: Math.round(b.r.top - bottom.r.bottom), between: [label(bottom.el), label(b.el)] });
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
    if (!content) warnings.push({ kind: 'empty-tab', first: label(panel) });
  }
  const header = document.querySelector('header.app-header');
  const nav = document.querySelector('#main-nav');
  const firstLink = nav && nav.querySelector('a[href]');
  if (header && nav && firstLink && visible(nav) && getComputedStyle(nav).position === 'sticky') {
    const navTop = visible(firstLink);
    const headerBottom = header.getBoundingClientRect().bottom;
    if (navTop && navTop.top - headerBottom > 24) warnings.push({ kind: 'nav-band', px: Math.round(navTop.top - headerBottom), first: label(firstLink) });
  }
  return { overflow, focus, warnings, scrollHeight: doc.scrollHeight, viewport: { width: vw, height: vh } };
})()`;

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
    status: 'ok',
    issues: [],
    warnings: [],
    notes: [],
    consoleAllowed: 0,
  };
  const context = await browser.newContext({
    viewport: { width: viewport.width, height: viewport.height },
    reducedMotion: 'reduce',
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
      if (r.status() >= 400) responses.push({ status: r.status(), url: r.url() });
    });

    await context.addInitScript((init) => {
      if (window.sessionStorage.getItem('qa-init-done')) return;
      window.sessionStorage.setItem('qa-init-done', '1');
      for (const [k, v] of Object.entries(init)) window.localStorage.setItem(k, JSON.stringify(v));
    }, s.init ?? {});

    // Settings come from the harness, so the layout and theme of each case are exact.
    const appearance = { default_layout: layout, default_theme: theme };
    const userSettings = { layout, theme };
    await page.route('**/api/v1/**', async (route) => {
      const req = route.request();
      const path = new URL(req.url()).pathname;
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
      const signIn = await context.request.post(base + '/api/v1/session', { data: opts.account });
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
        result.status = 'error';
        result.issues.push({ check: 'setup', detail: err.message.split('\n')[0].slice(0, 300) });
      }
    }

    const measured = await page.evaluate(MEASURE);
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

    for (const e of pageErrors) result.issues.push({ check: 'page-error', detail: e });
    for (const e of consoleErrors) {
      const hit = responses.find((r) => e.url && r.url === e.url);
      const status = hit?.status ?? parseStatus(e.text);
      if (status && ALLOWED_STATUS.has(status)) {
        result.consoleAllowed++;
        continue;
      }
      // The sign-in screen asks who is signed in before anyone is; that 401 is the expected answer.
      if (s.signedOut && status === 401) {
        result.consoleAllowed++;
        continue;
      }
      if (/net::ERR_ABORTED/.test(e.text)) continue;
      result.issues.push({ check: 'console-error', detail: { text: e.text, url: e.url, status: status ?? null } });
    }

    await page.screenshot({ path: join(shotsDir, `${s.id}.png`), fullPage: true, animations: 'disabled', caret: 'hide' });
  } catch (err) {
    result.status = 'error';
    result.issues.push({ check: 'harness', detail: err.message.split('\n')[0].slice(0, 400) });
  } finally {
    await context.close();
  }
  if (result.status !== 'error') {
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

function contactSheet(results, out) {
  const counts = { ok: 0, warn: 0, fail: 0, error: 0, skip: 0 };
  for (const r of results) counts[r.status] = (counts[r.status] ?? 0) + 1;
  const order = { fail: 0, error: 1, warn: 2, ok: 3, skip: 4 };
  const rows = [...results].sort((a, b) => order[a.status] - order[b.status] || a.id.localeCompare(b.id));
  const card = (r) => {
    const rel = `shots/${r.layout}/${r.theme}/${r.viewport}/${r.id}.png`;
    const notes = [...r.issues.map((i) => `<li class="${i.check === 'setup' || i.check === 'harness' ? 'err' : 'fail'}">${esc(i.check)}: ${esc(typeof i.detail === 'string' ? i.detail : JSON.stringify(i.detail)).slice(0, 320)}</li>`),
      ...r.warnings.map((w) => `<li class="warn">${esc(w.kind)} ${w.px}px ${esc(w.between ? w.between.join(' | ') : w.first ?? '')}</li>`)];
    return `<figure class="card ${r.status}" data-status="${r.status}" data-layout="${r.layout}" data-theme="${r.theme}" data-viewport="${r.viewport}" data-group="${r.group}">
  <a href="${esc(rel)}"><img loading="lazy" src="${esc(rel)}" alt=""></a>
  <figcaption><strong>${esc(r.id)}</strong> <span class="badge ${r.status}">${r.status}</span><br>${esc(r.layout)} · ${esc(r.theme)} · ${esc(r.viewport)}${r.scrollHeight > (r.viewportSize?.height ?? 0) + 1 ? ` · page ${r.scrollHeight - r.viewportSize.height}px below the fold` : ''}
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
ul{margin:4px 0 0;padding-left:16px}li.fail{color:#ff8a86}li.warn{color:#f0c060}li.err{color:#f0c060}
</style>
<header><h1 style="font-size:16px;margin:0">Picket visual QA</h1>
<span>${results.length} cases</span><span class="badge ok">${counts.ok} ok</span><span class="badge warn">${counts.warn} warn</span><span class="badge fail">${counts.fail} fail</span><span class="badge error">${counts.error} error</span><span class="badge skip">${counts.skip} skipped</span></header>
<div class="grid">${rows.map(card).join('\n')}</div></html>`;
  return { html, counts };
}

// ---------------------------------------------------------------- main

async function main() {
  const opts = parseArgs(process.argv.slice(2));
  if (opts.help) {
    console.log(`usage: node qa/visual.mjs [--layout classic,workspace,wall] [--route live,camera,...] [--viewport 1440x900,...]
                          [--theme graphite,light] [--base-url URL] [--out DIR] [--jobs N] [--list]
  --route accepts a group (live, camera, media, events, exports, cameras, users, settings, system, signin, menu)
  or a scenario id. Without --base-url the harness starts the mock hub itself.
  --base-url targets a running hub: sign in with PICKET_QA_USER and PICKET_QA_PASSWORD. Writes are refused locally.
  PLAYWRIGHT_MODULE, PICKET_CHROMIUM: see qa/README.md.`);
    return;
  }
  const cases = buildCases(opts);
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
  const mock = opts.baseUrl ? null : await startMock();
  const base = opts.baseUrl ?? mock.base;
  const launch = { executablePath: process.env.PICKET_CHROMIUM || undefined };
  const browser = await playwright.chromium.launch(launch).catch((err) => {
    throw new Error(`cannot start Chromium (${err.message.split('\n')[0]}). Install it with npx playwright install chromium or set PICKET_CHROMIUM.`);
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
        const detail = [...r.issues.map((i) => i.check), ...r.warnings.map((w) => w.kind)].join(', ');
        console.log(`${String(done).padStart(4)}/${cases.length} ${r.status.padEnd(5)} ${r.layout}/${r.theme}/${r.viewport}/${r.id}${detail ? ` (${detail})` : ''}`);
      }
    };
    await Promise.all(Array.from({ length: Math.min(opts.jobs, cases.length) }, worker));
  } finally {
    await browser.close();
    mock?.stop();
  }

  results.sort((a, b) => a.id.localeCompare(b.id) || a.layout.localeCompare(b.layout));
  const { html, counts } = contactSheet(results, opts.out);
  await writeFile(join(opts.out, 'index.html'), html);
  await writeFile(join(opts.out, 'report.json'), JSON.stringify({ generated: new Date().toISOString(), target: opts.baseUrl ?? 'mock hub (started by the harness)', counts, results }, null, 2));
  console.log(`\n${results.length} cases: ${counts.ok} ok, ${counts.warn} warn, ${counts.fail} fail, ${counts.error} error, ${counts.skip} skipped`);
  console.log(`contact sheet: ${join(opts.out, 'index.html')}`);
  if (counts.fail || counts.error) process.exitCode = 1;
}

main().catch((err) => {
  console.error(err.message);
  process.exit(2);
});
