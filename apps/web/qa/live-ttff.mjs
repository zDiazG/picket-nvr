// Read-only live startup probe. It starts a mock hub by default, or signs into --base-url.

import { spawn } from 'node:child_process';
import { createRequire } from 'node:module';
import { existsSync, readFileSync } from 'node:fs';
import { mkdir, writeFile } from 'node:fs/promises';
import { createServer } from 'node:net';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

const QA_DIR = dirname(fileURLToPath(import.meta.url));
const WEB = resolve(QA_DIR, '..');
const DEFAULT_OUT = join(WEB, 'qa-output');
const MOCK_ACCOUNT = { user_name: 'demo', password: 'demo-password-123' };

function options(args) {
  const out = { runs: 3, out: DEFAULT_OUT, baseUrl: null, help: false };
  for (let i = 0; i < args.length; i++) {
    const arg = args[i];
    const next = () => {
      const value = args[++i];
      if (!value) throw new Error(`${arg} needs a value`);
      return value;
    };
    if (arg === '--runs') out.runs = Number(next());
    else if (arg === '--out') out.out = resolve(next());
    else if (arg === '--base-url') out.baseUrl = next().replace(/\/$/, '');
    else if (arg === '--help' || arg === '-h') out.help = true;
    else throw new Error(`unknown option: ${arg}`);
  }
  if (!Number.isInteger(out.runs) || out.runs < 1 || out.runs > 20) throw new Error('--runs must be an integer from 1 to 20');
  return out;
}

function freePort() {
  return new Promise((ok, fail) => {
    const server = createServer();
    server.unref();
    server.on('error', fail);
    server.listen(0, '127.0.0.1', () => {
      const { port } = server.address();
      server.close(() => ok(port));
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
  child.stderr.on('data', (chunk) => (stderr += chunk));
  const base = `http://127.0.0.1:${port}`;
  const deadline = Date.now() + 90_000;
  for (;;) {
    if (child.exitCode !== null) throw new Error(`mock hub did not start: ${stderr.trim().slice(0, 400)}`);
    try {
      if ((await fetch(base, { signal: AbortSignal.timeout(2000) })).ok) break;
    } catch {
      // The development server is still starting.
    }
    if (Date.now() > deadline) throw new Error('mock hub did not answer within 90 s');
    await new Promise((r) => setTimeout(r, 400));
  }
  return { base, stop: () => { try { process.kill(-child.pid, 'SIGTERM'); } catch { /* already stopped */ } } };
}

async function loadPlaywright() {
  const spec = process.env.PLAYWRIGHT_MODULE;
  try {
    return spec ? await import(pathToFileURL(resolve(spec)).href) : await import('playwright');
  } catch (error) {
    throw new Error(`Playwright is unavailable. Install playwright@1.58.2 or set PLAYWRIGHT_MODULE: ${error.message.split('\n')[0]}`);
  }
}

function playwrightVersion(spec) {
  try {
    let dir = dirname(spec ? resolve(spec) : createRequire(import.meta.url).resolve('playwright'));
    for (let i = 0; i < 6; i++, dir = dirname(dir)) {
      const file = join(dir, 'package.json');
      if (existsSync(file)) {
        const pkg = JSON.parse(readFileSync(file, 'utf8'));
        if (pkg.name === 'playwright' || pkg.name === 'playwright-core') return pkg.version;
      }
    }
  } catch { /* version is informational */ }
  return 'unknown';
}

async function firstDecodedFrame(page) {
  await page.waitForFunction(() => document.querySelector('video') !== null, null, { timeout: 20_000 });
  return page.evaluate(() => new Promise((resolve, reject) => {
    const video = document.querySelector('video');
    if (!video) return reject(new Error('no video element'));
    if (typeof video.requestVideoFrameCallback !== 'function') return reject(new Error('requestVideoFrameCallback is unavailable'));
    const timer = setTimeout(() => reject(new Error('no decoded frame within 60 s')), 60_000);
    video.requestVideoFrameCallback(() => {
      clearTimeout(timer);
      resolve(performance.now());
    });
  }));
}

async function runScenario(page, base, name, route, records) {
  const before = records.length;
  const started = Date.now();
  if (name === 'reload') await page.reload({ waitUntil: 'load' });
  else await page.goto(`${base}/#${route}`, { waitUntil: 'load' });
  await firstDecodedFrame(page);
  await page.waitForTimeout(150);
  const elapsed = Date.now() - started;
  const own = records.slice(before);
  const post = own.filter((item) => item.kind === 'post');
  const media = own.filter((item) => item.kind === 'media');
  return {
    scenario: name,
    ttff_ms: elapsed,
    post_live_count: post.length,
    post_live_headers_ms: post.map((item) => item.headers_ms),
    live_mp4_headers_ms: media.map((item) => item.headers_ms),
  };
}

async function runIteration(browser, base, account, number) {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 } });
  const page = await context.newPage();
  const records = [];
  const pending = new Map();
  page.on('request', (request) => {
    const url = new URL(request.url());
    const method = request.method();
    const kind = method === 'POST' && /\/api\/v1\/cameras\/[^/]+\/live$/.test(url.pathname)
      ? 'post'
      : method === 'GET' && /\/api\/v1\/live-sessions\/[^/]+\/(?:sd\/)?live\.mp4$/.test(url.pathname)
        ? 'media'
        : null;
    if (kind) {
      const item = { kind, started: Date.now(), headers_ms: null, status: null };
      pending.set(request, item);
      records.push(item);
    }
    if (kind === 'post') {
      try {
        pending.get(request).session_id = request.postDataJSON().session_id;
      } catch { /* leave cleanup to the hub if the body cannot be read */ }
    }
  });
  page.on('response', (response) => {
    const item = pending.get(response.request());
    if (!item) return;
    item.headers_ms = Date.now() - item.started;
    item.status = response.status();
    pending.delete(response.request());
  });

  try {
    const signedIn = await context.request.post(`${base}/api/v1/session`, { data: account, headers: { Origin: base } });
    if (!signedIn.ok()) throw new Error(`sign-in refused: HTTP ${signedIn.status()}`);
    const results = [];
    results.push(await runScenario(page, base, 'camera-first-open', '/camera/cam01', records));
    await page.goto(`${base}/#/media`, { waitUntil: 'load' });
    await page.waitForFunction(() => !document.querySelector('video'));
    results.push(await runScenario(page, base, 'camera-warm-open', '/camera/cam01', records));
    results.push(await runScenario(page, base, 'reload', '', records));
    results.push(await runScenario(page, base, 'grid', '/', records));
    const sessionIds = [...new Set(records.filter((item) => item.kind === 'post').map((item) => item.session_id).filter(Boolean))];
    for (const sessionId of sessionIds) {
      await context.request.delete(`${base}/api/v1/live-sessions/${encodeURIComponent(sessionId)}`);
    }
    return { run: number, results };
  } finally {
    await context.close();
  }
}

function median(values) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  return sorted[Math.floor(sorted.length / 2)];
}

async function main() {
  const opts = options(process.argv.slice(2));
  if (opts.help) {
    console.log('Usage: node qa/live-ttff.mjs [--runs N] [--base-url URL] [--out DIR]');
    console.log('Without --base-url the probe starts the mock hub. Real hubs need PICKET_QA_USER and PICKET_QA_PASSWORD.');
    return;
  }
  if (opts.baseUrl && (!process.env.PICKET_QA_USER || !process.env.PICKET_QA_PASSWORD)) {
    throw new Error('--base-url needs PICKET_QA_USER and PICKET_QA_PASSWORD in the environment');
  }
  const account = opts.baseUrl
    ? { user_name: process.env.PICKET_QA_USER, password: process.env.PICKET_QA_PASSWORD }
    : MOCK_ACCOUNT;
  const mock = opts.baseUrl ? null : await startMock();
  const base = opts.baseUrl ?? mock.base;
  const playwright = await loadPlaywright();
  const version = playwrightVersion(process.env.PLAYWRIGHT_MODULE);
  const browser = await playwright.chromium.launch({ executablePath: process.env.PICKET_CHROMIUM || undefined });
  const results = [];
  try {
    for (let run = 1; run <= opts.runs; run++) {
      results.push(await runIteration(browser, base, account, run));
      console.log(`Run ${run}/${opts.runs}: ${results.at(-1).results.map((r) => `${r.scenario} ${r.ttff_ms} ms (${r.post_live_count} POST)`).join(' | ')}`);
    }
  } finally {
    await browser.close();
    mock?.stop();
  }

  const scenarios = ['camera-first-open', 'camera-warm-open', 'reload', 'grid'];
  const summary = scenarios.map((scenario) => {
    const rows = results.flatMap((run) => run.results).filter((row) => row.scenario === scenario);
    return {
      scenario,
      runs: rows.length,
      ttff_median_ms: median(rows.map((row) => row.ttff_ms)),
      post_live_count: rows.reduce((sum, row) => sum + row.post_live_count, 0),
      post_headers_median_ms: median(rows.flatMap((row) => row.post_live_headers_ms)),
      live_mp4_headers_median_ms: median(rows.flatMap((row) => row.live_mp4_headers_ms)),
    };
  });
  await mkdir(opts.out, { recursive: true });
  const report = { generated: new Date().toISOString(), target: opts.baseUrl ?? 'mock hub (started by the probe)', playwright: version, runs: opts.runs, summary, results };
  await writeFile(join(opts.out, 'live-ttff.json'), JSON.stringify(report, null, 2));
  console.log('\nScenario             TTFF median   POST /live   POST headers   live.mp4 headers');
  for (const row of summary) {
    const ttff = row.ttff_median_ms === null ? 'n/a' : `${row.ttff_median_ms} ms`;
    const post = row.post_headers_median_ms === null ? 'n/a' : `${row.post_headers_median_ms} ms`;
    const media = row.live_mp4_headers_median_ms === null ? 'n/a' : `${row.live_mp4_headers_median_ms} ms`;
    console.log(`${row.scenario.padEnd(21)} ${ttff.padEnd(13)} ${String(row.post_live_count).padEnd(12)} ${post.padEnd(14)} ${media}`);
  }
  console.log(`\nJSON: ${join(opts.out, 'live-ttff.json')}`);
}

main().catch((error) => {
  console.error(error.message);
  process.exit(2);
});
