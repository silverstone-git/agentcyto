// Browser service of the outdev MCP: one headless Chromium with named sessions, driven over a unix socket by server.py.
// Runs as the runner (uid 1500, scrubbed env), never as root. POST {op: run|inspect|close, session, ...} -> JSON.
import fs from 'node:fs';
import http from 'node:http';
import { chromium, devices } from 'playwright';

const SOCK = process.argv[2];
const IDLE_MS = 15 * 60_000, MAX_SESSIONS = 3, KEEP = 500, STEP_MS = 15_000;
try { fs.writeFileSync('/proc/self/oom_score_adj', '600'); } catch { /* the browser should die before the server */ }

const PRESETS = {
  desktop: { viewport: { width: 1280, height: 800 } },
  tablet: { viewport: { width: 820, height: 1180 }, deviceScaleFactor: 2, hasTouch: true },
  phone: { viewport: { width: 390, height: 844 }, deviceScaleFactor: 2, isMobile: true, hasTouch: true },
};
const NET = { offline: [true, 0, -1, -1], 'slow-3g': [false, 400, 50_000, 50_000], '3g': [false, 150, 200_000, 94_000],
  '4g': [false, 40, 1_200_000, 400_000], none: [false, 0, -1, -1] };
const sessions = new Map();
let browser = null;

async function getBrowser() {
  if (browser?.isConnected()) return browser;
  sessions.clear();
  browser = await chromium.launch({ chromiumSandbox: false, args: ['--disable-dev-shm-usage', '--enable-unsafe-swiftshader',
    '--host-resolver-rules=MAP 169.254.169.254 ~NOTFOUND,MAP metadata.google.internal ~NOTFOUND'] });
  return browser;
}

const push = (a, x) => { a.push(x); if (a.length > KEEP) a.shift(); };
const short = (s, n = 500) => (s = String(s ?? ''), s.length > n ? s.slice(0, n) + `... [${s.length - n} more]` : s);

function watch(s, page) {
  s.page = page;
  page.setDefaultTimeout(STEP_MS);
  page.on('console', (m) => { const l = m.location(); push(s.console, { n: ++s.seq, type: m.type(), text: short(m.text(), 2000),
    at: l?.url ? `${l.url}:${l.lineNumber}:${l.columnNumber}` : undefined }); });
  page.on('pageerror', (e) => push(s.console, { n: ++s.seq, type: 'pageerror', text: short(e.stack || e.message, 3000) }));
  page.on('crash', () => push(s.console, { n: ++s.seq, type: 'pageerror', text: 'the page crashed (often out of memory)' }));
  page.on('dialog', async (d) => { push(s.console, { n: ++s.seq, type: 'dialog', text: `${d.type()}: ${d.message()} (accepted)` });
    await d.accept().catch(() => {}); });
  page.on('request', (r) => { const e = { id: ++s.seq, t0: Date.now(), method: r.method(), url: r.url(), type: r.resourceType(), req: r };
    s.byReq.set(r, e); push(s.net, e); });
  page.on('response', (r) => { const e = s.byReq.get(r.request()); if (e) { e.status = r.status(); e.res = r; } });
  page.on('requestfinished', (r) => { const e = s.byReq.get(r); if (e) e.ms = Date.now() - e.t0; });
  page.on('requestfailed', (r) => { const e = s.byReq.get(r); if (e) { e.failed = r.failure()?.errorText || 'failed'; e.ms = Date.now() - e.t0; } });
  page.on('close', () => { if (s.page === page) s.page = s.ctx.pages().at(-1); });
}

async function session(name, o = {}) {
  let s = sessions.get(name);
  const fresh = ['device', 'dark', 'locale', 'timezone'].some((k) => o[k] !== undefined && o[k] !== s?.opts[k]);
  if (s && !fresh) { s.used = Date.now(); if (!s.page) watch(s, await s.ctx.newPage()); return s; }
  const opts = { ...(s?.opts || {}), ...Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined)) };
  const dev = opts.device || 'desktop', preset = PRESETS[dev] || devices[dev];
  if (!preset) throw new Error(`unknown device '${dev}': desktop, tablet, phone or a Playwright name such as 'Pixel 7'`);
  const b = await getBrowser();
  s = sessions.get(name);
  if (!s && sessions.size >= MAX_SESSIONS) throw new Error(`${MAX_SESSIONS} sessions open (${[...sessions.keys()]}): browser_close one`);
  const { defaultBrowserType, ...dv } = preset;
  const ctx = await b.newContext({ ...dv, colorScheme: opts.dark ? 'dark' : 'light', locale: opts.locale || 'en-IN',
    timezoneId: opts.timezone || 'Asia/Kolkata', ignoreHTTPSErrors: false, storageState: s ? await s.ctx.storageState() : undefined });
  if (s) await s.ctx.close().catch(() => {});
  s = { ctx, opts, console: [], net: [], byReq: new WeakMap(), seq: 0, seen: 0, used: Date.now(), page: null };
  sessions.set(name, s);
  const page = await ctx.newPage();
  watch(s, page);
  ctx.on('page', (p) => { if (p !== page) watch(s, p); });
  return s;
}

function checkUrl(u) {
  const x = new URL(u);
  if (!['http:', 'https:', 'about:', 'data:'].includes(x.protocol)) throw new Error('only http(s), about: and data: URLs');
  return u;
}

const fnSource = (js) => `(async () => { ${/\breturn\b|;|\n/.test(js) ? js : `return (${js})`} })()`;
const ACTIONS = {
  goto: (s, a) => s.page.goto(checkUrl(a.url), { waitUntil: a.wait_until || 'load', timeout: a.timeout_ms || 45_000 })
    .then((r) => `HTTP ${r?.status() ?? '-'} ${s.page.url()}`),
  back: (s) => s.page.goBack().then(() => s.page.url()),
  reload: (s) => s.page.reload().then(() => s.page.url()),
  click: (s, a) => L(s, a).click({ button: a.button, clickCount: a.count, force: a.force }),
  hover: (s, a) => L(s, a).hover(),
  fill: (s, a) => L(s, a).fill(String(a.value ?? '')),
  type: (s, a) => L(s, a).pressSequentially(String(a.value ?? ''), { delay: 20 }),
  press: (s, a) => (a.selector ? L(s, a).press(a.value) : s.page.keyboard.press(a.value)),
  select: (s, a) => L(s, a).selectOption(a.value),
  check: (s, a) => L(s, a).setChecked(a.value !== false),
  upload: (s, a) => L(s, a).setInputFiles(a.files),
  scroll: (s, a) => (a.selector ? L(s, a).scrollIntoViewIfNeeded() : s.page.mouse.wheel(0, Number(a.value ?? 600))),
  wait: (s, a) => (a.selector ? L(s, a).waitFor({ state: a.state || 'visible', timeout: a.timeout_ms })
    : a.url ? s.page.waitForURL(a.url, { timeout: a.timeout_ms })
      : a.value === 'networkidle' ? s.page.waitForLoadState('networkidle', { timeout: a.timeout_ms })
        : s.page.waitForTimeout(Math.min(Number(a.value) || 500, 30_000))),
  text: (s, a) => L(s, a).innerText().then((t) => short(t, 5000)),
  count: (s, a) => L(s, a).count(),
  eval: (s, a) => s.page.evaluate(fnSource(String(a.value))).then((v) => short(JSON.stringify(v, null, 1), 10_000)),
  tab: (s, a) => { const p = s.ctx.pages()[Number(a.value)]; if (!p) throw new Error('no such tab'); s.page = p; return p.url(); },
  network: async (s, a) => { const n = NET[a.value]; if (!n) throw new Error(`network: ${Object.keys(NET)}`);
    await s.throttle?.detach().catch(() => {}); // a new session would not lift the old one's limits
    const c = await s.ctx.newCDPSession(s.page); await c.send('Network.enable');
    await c.send('Network.emulateNetworkConditions', { offline: n[0], latency: n[1], downloadThroughput: n[2], uploadThroughput: n[3] }); s.throttle = c; },
  mock: async (s, a) => { await s.ctx.route(a.url, (r) => (a.abort ? r.abort() : r.fulfill({ status: a.status || 200,
    contentType: a.content_type || 'application/json', body: typeof a.value === 'string' ? a.value : JSON.stringify(a.value ?? {}) }))); },
  unmock: (s, a) => (a.url ? s.ctx.unroute(a.url) : s.ctx.unrouteAll()),
  headers: (s, a) => s.ctx.setExtraHTTPHeaders(a.value || {}),
  cdp: async (s, a) => { const c = await s.ctx.newCDPSession(s.page);
    return short(JSON.stringify(await c.send(a.method, a.params || {}), null, 1), 20_000); },
};
const L = (s, a) => { if (!a.selector) throw new Error(`${a.action} needs a selector`); const l = s.page.locator(a.selector);
  return a.nth === undefined ? l : l.nth(a.nth); };

const row = (e) => ({ id: e.id, method: e.method, status: e.failed || e.status || 'pending', type: e.type, ms: e.ms, url: short(e.url, 300) });

async function run(q) {
  const s = await session(q.session, q.options);
  const steps = [...(q.url ? [{ action: 'goto', url: q.url }] : []), ...(q.steps || [])];
  const since = s.seq, done = [];
  let failed = null;
  for (const a of steps) {
    try {
      const f = Object.hasOwn(ACTIONS, a.action) ? ACTIONS[a.action] : null;
      if (!f) throw new Error(`unknown action '${a.action}': ${Object.keys(ACTIONS).join(', ')}`);
      const v = await f(s, a);
      done.push(`${done.length + 1}. ${a.action} ok` + (v === undefined || v === null || typeof v === 'object' ? '' : `: ${v}`));
    } catch (e) { failed = `${done.length + 1}. ${a.action} FAILED: ${short(e.message.replace(/\x1b\[[0-9;]*m/g, ''), 1200)}`; done.push(failed); break; }
  }
  const p = s.page, out = { steps: done, failed: !!failed };
  if (!p) return { ...out, note: 'the page is closed' };
  out.url = p.url(); out.title = await p.title().catch(() => ''); out.tabs = s.ctx.pages().length;
  out.console = s.console.filter((c) => c.n > since && ['error', 'warning', 'pageerror', 'dialog'].includes(c.type)).slice(-20);
  out.bad_requests = s.net.filter((e) => e.id > since && (e.failed || e.status >= 400)).slice(-20).map(row);
  if (q.snapshot) out.snapshot = short(await p.locator('body').ariaSnapshot().catch((e) => e.message), 20_000);
  if (q.screenshot !== false) {
    try {
      const opt = { type: 'png', scale: 'css', animations: 'disabled', timeout: STEP_MS };
      out.image = (await (q.selector ? p.locator(q.selector).first().screenshot(opt)
        : p.screenshot({ ...opt, fullPage: !!q.full_page }))).toString('base64');
    } catch (e) { out.screenshot_error = short(e.message); }
  }
  return out;
}

const INSPECT = {
  console: (s, q) => s.console.filter((c) => !q.filter || `${c.type} ${c.text}`.toLowerCase().includes(q.filter.toLowerCase())).slice(-(q.limit || 50)),
  network: (s, q) => s.net.filter((e) => !q.filter || `${e.method} ${e.status} ${e.type} ${e.failed || ''} ${e.url}`.toLowerCase().includes(q.filter.toLowerCase()))
    .slice(-(q.limit || 50)).map(row),
  request: async (s, q) => { const e = s.net.find((x) => x.id === Number(q.id)); if (!e) throw new Error('no such request id (see what=network)');
    const body = e.res ? await e.res.text().catch((x) => `(body gone: ${x.message.split('\n')[0]})`) : null;
    return { ...row(e), url: e.url, request_headers: await e.req.allHeaders().catch(() => e.req.headers()), post_data: short(e.req.postData(), 5000) || undefined,
      response_headers: e.res ? await e.res.allHeaders().catch(() => ({})) : undefined, timing: e.req.timing(), body: short(body, 20_000) }; },
  snapshot: (s, q) => s.page.locator(q.selector || 'body').first().ariaSnapshot(),
  html: (s, q) => s.page.locator(q.selector || 'html').first().evaluate((n) => n.outerHTML),
  element: (s, q) => s.page.locator(q.selector).first().evaluate((n) => { const c = getComputedStyle(n), r = n.getBoundingClientRect();
    const keys = ['display', 'position', 'color', 'backgroundColor', 'font', 'margin', 'padding', 'border', 'width', 'height', 'zIndex', 'opacity',
      'visibility', 'overflow', 'flex', 'gridTemplateColumns', 'gap', 'pointerEvents', 'transform'];
    const top = document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2);
    return { tag: n.tagName, attributes: Object.fromEntries([...n.attributes].map((a) => [a.name, a.value])), box: r.toJSON(),
      covered_by: top && top !== n && !n.contains(top) ? top.outerHTML.slice(0, 200) : null, style: Object.fromEntries(keys.map((k) => [k, c[k]])) }; }),
  storage: async (s) => ({ cookies: await s.ctx.cookies(), ...(await s.page.evaluate(() => ({ localStorage: { ...localStorage }, sessionStorage: { ...sessionStorage } }))) }),
  performance: (s) => s.page.evaluate(async () => { const g = (t) => new Promise((ok) => { const o = []; try { new PerformanceObserver((l) => o.push(...l.getEntries()))
    .observe({ type: t, buffered: true }); } catch { /* type not supported */ } setTimeout(() => ok(o), 100); });
    const n = performance.getEntriesByType('navigation')[0], r = performance.getEntriesByType('resource');
    const [lcp, cls, long] = await Promise.all([g('largest-contentful-paint'), g('layout-shift'), g('longtask')]);
    return { ttfb_ms: n?.responseStart, dom_content_loaded_ms: n?.domContentLoadedEventEnd, load_ms: n?.loadEventEnd,
      fcp_ms: performance.getEntriesByName('first-contentful-paint')[0]?.startTime, lcp_ms: lcp.at(-1)?.startTime,
      cls: cls.filter((e) => !e.hadRecentInput).reduce((a, e) => a + e.value, 0), long_tasks: long.length, long_task_ms: long.reduce((a, e) => a + e.duration, 0),
      dom_nodes: document.querySelectorAll('*').length, js_heap_mb: performance.memory ? performance.memory.usedJSHeapSize / 1048576 : null, requests: r.length,
      transfer_kb: r.reduce((a, e) => a + e.transferSize, 0) / 1024,
      slowest: r.sort((a, b) => b.duration - a.duration).slice(0, 8).map((e) => ({ ms: Math.round(e.duration), kb: Math.round(e.transferSize / 1024), url: e.name.slice(0, 200) })) }; }),
  tabs: (s) => s.ctx.pages().map((p, i) => ({ tab: i, url: p.url(), current: p === s.page })),
};

async function handle(q) {
  if (q.op === 'close') {
    for (const [n, s] of [...sessions]) if (!q.session || n === q.session) { sessions.delete(n); await s.ctx.close().catch(() => {}); }
    if (!sessions.size && browser) { const b = browser; browser = null; await b.close().catch(() => {}); }
    return { open_sessions: [...sessions.keys()] };
  }
  if (q.op === 'run') return run(q);
  const s = sessions.get(q.session);
  if (!s?.page) throw new Error(`no open page in session '${q.session}': call browser with a url first`);
  s.used = Date.now();
  if (!Object.hasOwn(INSPECT, q.what)) throw new Error(`what: ${Object.keys(INSPECT).join(', ')}`);
  if (q.what === 'element' && !q.selector) throw new Error('element needs a selector');
  return { result: await INSPECT[q.what](s, q) };
}

const queue = new Map(); // calls of one session run in order
http.createServer(async (req, res) => {
  let b = '';
  for await (const c of req) b += c;
  const send = (o) => { res.writeHead(200, { 'content-type': 'application/json' }); res.end(JSON.stringify(o)); };
  try {
    const q = JSON.parse(b), key = q.session || '';
    const p = (queue.get(key) || Promise.resolve()).then(() => handle(q));
    queue.set(key, p.catch(() => {}));
    send(await p);
  } catch (e) { send({ error: short(e.message.replace(/\x1b\[[0-9;]*m/g, ''), 1500) }); }
}).listen(SOCK);

setInterval(() => { for (const [n, s] of sessions) if (Date.now() - s.used > IDLE_MS) handle({ op: 'close', session: n }); }, 60_000);
process.on('unhandledRejection', (e) => console.error('unhandled', e?.message));
