// Horizontal overflow sweep: opens every route of the browser interface in a real browser,
// at each viewport and theme, and reports whether the page scrolls sideways.
//
// Not part of ci/check. Playwright is not a devDependency of this repository. Run it against
// the mock hub, as described in apps/web/README.md ("Overflow sweep").
//
// Environment:
//   PLAYWRIGHT_MODULE  import path of the playwright package (required), for example
//                      /path/to/node_modules/playwright/index.mjs
//   PICKET_WEB_URL     base URL of the running interface (default http://127.0.0.1:5173)
//   PICKET_CHROMIUM    optional Chromium executable, when no Playwright browser is installed
//   PICKET_SWEEP_OUT   optional directory; when set, a full-page PNG is written per case
//   PICKET_SWEEP_THEMES  comma list (default graphite,amoled,light)
//   PICKET_SWEEP_DENSITIES  comma list (default comfortable,compact)
//
// Exit status: 0 when no route overflows, 1 when at least one does, 2 on setup failure.

import { mkdir } from 'node:fs/promises';
import { join } from 'node:path';

const BASE = (process.env.PICKET_WEB_URL ?? 'http://127.0.0.1:5173').replace(/\/$/, '');
const OUT = process.env.PICKET_SWEEP_OUT ?? '';
const THEMES = (process.env.PICKET_SWEEP_THEMES ?? 'graphite,amoled,light').split(',').map((s) => s.trim()).filter(Boolean);
const DENSITIES = (process.env.PICKET_SWEEP_DENSITIES ?? 'comfortable,compact').split(',').map((s) => s.trim()).filter(Boolean);
const VIEWPORTS = [
  { name: '360x740', width: 360, height: 740 },
  { name: '390x844', width: 390, height: 844 },
];
const DEMO = { user_name: 'demo', password: 'demo-password-123' };

async function loadPlaywright() {
  const spec = process.env.PLAYWRIGHT_MODULE;
  if (!spec) {
    console.error('Set PLAYWRIGHT_MODULE to the playwright package entry, see apps/web/README.md.');
    process.exit(2);
  }
  return import(spec);
}

// The route list. Ids for camera routes are read from the hub after sign-in.
function staticRoutes() {
  return [
    '/',
    '/recordings',
    '/media',
    '/events',
    '/exports',
    '/cameras',
    '/cameras/new',
    '/cameras/import',
    '/users',
    '/settings/general',
    '/settings/storage',
    '/settings/notifications',
    '/settings/appearance',
    '/settings/account',
    '/settings/sign-up',
    '/settings/nodes',
    '/system',
    '/no-such-page',
  ];
}

async function signIn(page) {
  await page.goto(BASE + '/', { waitUntil: 'load' });
  await page.locator('input[name="password"]').waitFor();
  const res = await page.request.post(BASE + '/api/v1/session', { data: DEMO });
  if (!res.ok()) throw new Error(`sign-in refused: HTTP ${res.status()}`);
  await page.reload({ waitUntil: 'load' });
}

async function setSettings(page, patch) {
  const me = await (await page.request.get(BASE + '/api/v1/me')).json();
  const csrf = findKey(me, 'csrf_token');
  const current = await (await page.request.get(BASE + '/api/v1/me/settings')).json();
  const res = await page.request.put(BASE + '/api/v1/me/settings', {
    data: { ...current, ...patch },
    headers: { 'X-CSRF-Token': csrf },
  });
  if (!res.ok()) throw new Error(`settings ${JSON.stringify(patch)} refused: HTTP ${res.status()}`);
}

function findKey(obj, key) {
  if (obj && typeof obj === 'object') {
    if (typeof obj[key] === 'string') return obj[key];
    for (const v of Object.values(obj)) {
      const hit = findKey(v, key);
      if (hit) return hit;
    }
  }
  return '';
}

async function cameraIds(page) {
  const body = await (await page.request.get(BASE + '/api/v1/cameras')).json();
  const list = body.cameras ?? [];
  return list.slice(0, 1).map((c) => c.id);
}

// Measures the page once it has settled: scroll width against the viewport, and the elements
// whose box extends past the viewport edge, so a failure names its cause.
async function measure(page) {
  return page.evaluate(() => {
    const doc = document.documentElement;
    const vw = doc.clientWidth;
    const offenders = [];
    for (const el of document.querySelectorAll('body *')) {
      const r = el.getBoundingClientRect();
      if (r.width === 0 || r.height === 0) continue;
      if (r.right > vw + 0.5) {
        // Skip elements inside a horizontal scroller: they scroll on purpose.
        let p = el.parentElement;
        let contained = false;
        while (p && p !== document.body) {
          const ox = getComputedStyle(p).overflowX;
          if ((ox === 'auto' || ox === 'scroll' || ox === 'hidden') && p.scrollWidth > p.clientWidth) {
            contained = true;
            break;
          }
          p = p.parentElement;
        }
        if (!contained) {
          const label = (el.getAttribute('data-testid') || el.id || el.tagName.toLowerCase()) + (el.className && typeof el.className === 'string' ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '');
          offenders.push({ el: label.slice(0, 120), right: Math.round(r.right) });
        }
      }
    }
    // Horizontal scrollers whose content is wider than their box. Scrolling is allowed, but a
    // table that needs a sideways scroll on a phone is a layout defect, so it is reported too.
    const clipped = [];
    for (const el of document.querySelectorAll('body *')) {
      const ox = getComputedStyle(el).overflowX;
      if ((ox === 'auto' || ox === 'scroll') && el.scrollWidth > el.clientWidth + 1) {
        const label = el.tagName.toLowerCase() + (typeof el.className === 'string' && el.className ? '.' + el.className.trim().split(/\s+/).slice(0, 2).join('.') : '');
        clipped.push({ el: label.slice(0, 120), by: el.scrollWidth - el.clientWidth });
      }
    }
    return {
      scrollWidth: doc.scrollWidth,
      clientWidth: vw,
      overflow: doc.scrollWidth > vw,
      offenders: offenders.slice(0, 5),
      clipped: clipped.slice(0, 5),
      htmlBg: getComputedStyle(doc).backgroundColor,
      bodyBg: getComputedStyle(document.body).backgroundColor,
    };
  });
}

async function main() {
  const { chromium } = await loadPlaywright();
  const launchOpts = process.env.PICKET_CHROMIUM ? { executablePath: process.env.PICKET_CHROMIUM } : {};
  const browser = await chromium.launch({ headless: true, ...launchOpts });
  const results = [];
  try {
    if (OUT) await mkdir(OUT, { recursive: true });
    for (const vp of VIEWPORTS) {
      const context = await browser.newContext({ viewport: { width: vp.width, height: vp.height }, deviceScaleFactor: 1, isMobile: false });
      // Records the colour the document has before the bundle runs (first paint).
      await context.addInitScript(() => {
        document.addEventListener('DOMContentLoaded', () => {
          window.__firstPaintBg = getComputedStyle(document.documentElement).backgroundColor;
        }, { once: true });
      });
      const page = await context.newPage();
      await signIn(page);
      const ids = await cameraIds(page);
      const routes = [...staticRoutes(), ...ids.flatMap((id) => [`/camera/${id}`, `/cameras/${id}`])];
      for (const [theme, density] of THEMES.flatMap((th) => DENSITIES.map((d) => [th, d]))) {
        await setSettings(page, { theme, density });
        await page.reload({ waitUntil: 'load' });
        for (const route of routes) {
          await page.goto(BASE + '/#' + route, { waitUntil: 'load' });
          await page.waitForTimeout(700);
          const m = await measure(page);
          const firstPaintBg = await page.evaluate(() => window.__firstPaintBg ?? null);
          results.push({ viewport: vp.name, theme, density, route, ...m, firstPaintBg });
          if (OUT) {
            const file = join(OUT, `${vp.name}_${theme}_${density}_${route.replace(/[^a-z0-9]+/gi, '_').replace(/^_|_$/g, '') || 'root'}.png`);
            await page.screenshot({ path: file, fullPage: true });
          }
        }
      }
      await context.close();
    }
  } finally {
    await browser.close();
  }
  const over = results.filter((r) => r.overflow);
  process.stdout.write(JSON.stringify({ cases: results.length, overflowing: over.length, results }, null, 2) + '\n');
  process.exit(over.length ? 1 : 0);
}

main().catch((err) => {
  console.error(err);
  process.exit(2);
});
