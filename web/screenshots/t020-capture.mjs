import { readFile, writeFile, mkdir } from 'node:fs/promises';
import path from 'node:path';

const port = Number(process.env.CHROME_CDP_PORT || 9222);
const round = process.argv[2] || 'round1';
const origin = process.env.STUDYHACK_ORIGIN || 'http://127.0.0.1:5173';
const reducedMotion = process.env.REDUCED_MOTION === '1';
const outDir = path.resolve('web/screenshots', `t020-${round}`);
await mkdir(outDir, { recursive: true });

const srt = await readFile(path.resolve('web/demo/public/bilingual.srt'), 'utf8');
const successId = '20261128143000-a1b2c3d4';
const jobs = [
  { id: successId, status: 'succeeded', stage: 'render', percent: 100, error: null, artifacts: [
    { kind: 'video', url: '/demo/sample.mp4' },
    { kind: 'bilingual_srt', url: '/demo/bilingual.srt' },
    { kind: 'zh_srt', url: '/demo/zh.srt' },
    { kind: 'wav', url: '/demo/sample.wav' },
  ] },
  { id: '20261128140500-51c8a201', status: 'running', stage: 'compress', percent: 82, error: null, artifacts: [] },
  { id: '20261128132000-19d761b9', status: 'failed', stage: 'tts', percent: 70, error: { code: 'tts_failed', message: '配音子进程异常退出，请重试该任务。' }, artifacts: [] },
  { id: '20261128115500-4d4111ae', status: 'cancelled', stage: 'stage1', percent: 54, error: null, artifacts: [] },
  { id: '20261128103000-a8888fd1', status: 'queued', stage: null, percent: 0, error: null, artifacts: [] },
  { id: '20261128095500-67b4a992', status: 'cancelling', stage: 'asr', percent: 18, error: null, artifacts: [] },
  { id: '20261128083000-913dbb42', status: 'succeeded', stage: 'render', percent: 100, error: null, artifacts: [
    { kind: 'video', url: '/demo/sample.mp4' },
    { kind: 'bilingual_srt', url: '/demo/bilingual.srt' },
    { kind: 'zh_srt', url: '/demo/zh.srt' },
    { kind: 'wav', url: '/demo/sample.wav' },
  ] },
];
const longId = '20261128070000-5000cues';
jobs.push({ ...jobs[0], id: longId });

function srtSeconds(totalSeconds) {
  const seconds = Math.floor(totalSeconds);
  const milliseconds = Math.round((totalSeconds - seconds) * 1000);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return `${String(hours).padStart(2, '0')}:${String(minutes).padStart(2, '0')}:${String(seconds % 60).padStart(2, '0')},${String(milliseconds).padStart(3, '0')}`;
}

function bilingualFor(id) {
  if (id !== longId) return srt;
  return Array.from({ length: 5000 }, (_, index) => {
    const start = srtSeconds(index);
    const end = srtSeconds(index + 0.8);
    return `${index + 1}\n${start} --> ${end}\nLong subtitle cue ${index + 1} preserves the complete bilingual reading flow.\n长字幕第 ${index + 1} 条，用于验证限高滚动与完整双语阅读。`;
  }).join('\n\n');
}

const voices = {
  default_voice_id: 'voice_odette',
  voices: [
    { id: 'voice_odette', name: 'Odette', default: true, kind: 'builtin' },
    { id: 'voice_lecturer', name: '课程讲师 · 平稳清晰', default: false, kind: 'uploaded' },
  ],
};

function jsonResponse(body, status = 200) {
  return { responseCode: status, responseHeaders: [{ name: 'Content-Type', value: 'application/json; charset=utf-8' }], body: Buffer.from(JSON.stringify(body)).toString('base64') };
}

function apiResponse(url) {
  const parsed = new URL(url, origin);
  const pathname = parsed.pathname;
  if (pathname === '/api/voices') return jsonResponse(voices);
  if (pathname === '/api/jobs') return jsonResponse({ jobs });
  const jobMatch = pathname.match(/^\/api\/jobs\/([^/]+)$/);
  if (jobMatch) {
    const job = jobs.find((item) => item.id === decodeURIComponent(jobMatch[1]));
    return job ? jsonResponse(job) : jsonResponse({ code: 'not_found', message: '任务不存在。' }, 404);
  }
  const srtMatch = pathname.match(/^\/api\/jobs\/([^/]+)\/artifacts\/bilingual_srt$/);
  if (srtMatch && jobs.some((item) => item.id === decodeURIComponent(srtMatch[1]))) {
    return { responseCode: 200, responseHeaders: [{ name: 'Content-Type', value: 'text/plain; charset=utf-8' }], body: Buffer.from(bilingualFor(decodeURIComponent(srtMatch[1]))).toString('base64') };
  }
  return jsonResponse({ code: 'not_found', message: '截图夹具未提供该接口。' }, 404);
}

const version = await fetch(`http://127.0.0.1:${port}/json/version`).then((response) => response.json());
const browserSocket = new WebSocket(version.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  browserSocket.addEventListener('open', resolve, { once: true });
  browserSocket.addEventListener('error', reject, { once: true });
});
let nextId = 1;
const pending = new Map();
const listeners = new Map();
function send(method, params = {}, sessionId) {
  const id = nextId++;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject });
    browserSocket.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
  });
}
browserSocket.addEventListener('message', (event) => {
  const message = JSON.parse(event.data);
  if (message.id) {
    const entry = pending.get(message.id);
    if (!entry) return;
    pending.delete(message.id);
    if (message.error) entry.reject(new Error(`${message.error.message} (${message.error.code})`));
    else entry.resolve(message.result);
    return;
  }
  if (message.sessionId) {
    for (const listener of listeners.get(message.sessionId) || []) listener(message);
  }
});
const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
const events = [];
listeners.set(sessionId, []);
const onEvent = (listener) => {
  listeners.get(sessionId).push(listener);
  return () => {
    const current = listeners.get(sessionId);
    current.splice(current.indexOf(listener), 1);
  };
};
const removeFetch = onEvent((message) => {
  if (message.method === 'Fetch.requestPaused') {
    const { requestId, request } = message.params;
    if (!new URL(request.url).pathname.startsWith('/api/')) {
      void send('Fetch.continueRequest', { requestId }, sessionId).catch(() => undefined);
      return;
    }
    void send('Fetch.fulfillRequest', { requestId, ...apiResponse(request.url) }, sessionId).catch(() => undefined);
  }
});
const requests = [];
const removeNetwork = onEvent((message) => {
  if (message.method === 'Network.requestWillBeSent') requests.push(message.params.request.url);
});
const exceptions = [];
const removeRuntime = onEvent((message) => {
  if (message.method === 'Runtime.exceptionThrown') exceptions.push(message.params.exceptionDetails.text);
});

async function evaluate(expression, awaitPromise = false) {
  const result = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise, userGesture: true }, sessionId);
  if (result.exceptionDetails) throw new Error(`${result.exceptionDetails.exception?.description || result.exceptionDetails.text}\nExpression: ${expression}`);
  return result.result.value;
}

async function waitFor(expression, timeout = 12000) {
  const started = Date.now();
  const selectorLike = expression.startsWith('.') || expression.startsWith('#') || expression.startsWith('[') || expression.includes(', ');
  const predicate = selectorLike ? `document.querySelector(${JSON.stringify(expression)})` : expression;
  while (Date.now() - started < timeout) {
    if (await evaluate(`Boolean(${predicate})`)) return;
    await new Promise((resolve) => setTimeout(resolve, 80));
  }
  throw new Error(`Timed out waiting for ${expression}`);
}

async function settle() {
  await evaluate('document.fonts ? document.fonts.ready.then(() => true) : true', true);
  await evaluate('new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))', true);
}

async function waitForScrollEnd(selector, timeout = 6000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    const stable = await evaluate(`(() => {
      const owner = document.querySelector(${JSON.stringify(selector)});
      if (!owner) return false;
      return new Promise((resolve) => {
        let previous = owner.scrollTop;
        let frames = 0;
        const tick = () => {
          if (Math.abs(owner.scrollTop - previous) < 0.5) frames += 1;
          else frames = 0;
          previous = owner.scrollTop;
          if (frames >= 12) resolve(true);
          else requestAnimationFrame(tick);
        };
        requestAnimationFrame(tick);
      });
    })()`, true);
    if (stable) return;
    await new Promise((resolve) => setTimeout(resolve, 80));
  }
  throw new Error(`Timed out waiting for scroll end: ${selector}`);
}

async function seekEvidence({ ownerSelector, subtitleSelector, cueSelector, name, requireHiddenBefore }) {
  await evaluate(`(() => {
    const video = document.querySelector('video');
    if (video) video.currentTime = 0;
    return true;
  })()`);
  await waitFor('document.querySelector("video")?.currentTime < 0.1');
  await evaluate(`(() => {
    const owner = document.querySelector(${JSON.stringify(ownerSelector)});
    const subtitles = document.querySelector(${JSON.stringify(subtitleSelector)});
    if (!owner || !subtitles) return false;
    const top = owner.scrollTop + subtitles.getBoundingClientRect().top - owner.getBoundingClientRect().top - 20;
    owner.scrollTo({ top, behavior: 'auto' });
    return true;
  })()`);
  await waitForScrollEnd(ownerSelector);
  await settle();
  const before = await evaluate(`(() => {
    const video = document.querySelector('video');
    const owner = document.querySelector(${JSON.stringify(ownerSelector)});
    const rect = video?.getBoundingClientRect();
    const ownerRect = owner?.getBoundingClientRect();
    const visibleTop = Math.max(0, ownerRect?.top ?? 0);
    const visibleBottom = Math.min(innerHeight, ownerRect?.bottom ?? innerHeight);
    return {
      mediaRect: rect ? { top: Math.round(rect.top), bottom: Math.round(rect.bottom), width: Math.round(rect.width), height: Math.round(rect.height) } : null,
      mediaVisible: !!rect && rect.bottom > visibleTop && rect.top < visibleBottom && rect.right > 0 && rect.left < innerWidth,
      mediaFullyVisible: !!rect && !!ownerRect && rect.top >= visibleTop && rect.bottom <= visibleBottom,
      currentTime: video?.currentTime ?? null,
      ownerScrollTop: owner?.scrollTop ?? null,
    };
  })()`);
  const beforeScreenshot = await screenshot(`${name}-before`);
  await evaluate(`document.querySelector(${JSON.stringify(cueSelector)})?.click()`);
  await waitFor('document.querySelector("video")?.currentTime > 10');
  await waitForScrollEnd(ownerSelector);
  await settle();
  const after = await evaluate(`(() => {
    const video = document.querySelector('video');
    const owner = document.querySelector(${JSON.stringify(ownerSelector)});
    const rect = video?.getBoundingClientRect();
    const ownerRect = owner?.getBoundingClientRect();
    const visibleTop = Math.max(0, ownerRect?.top ?? 0);
    const visibleBottom = Math.min(innerHeight, ownerRect?.bottom ?? innerHeight);
    return {
      mediaRect: rect ? { top: Math.round(rect.top), bottom: Math.round(rect.bottom), width: Math.round(rect.width), height: Math.round(rect.height) } : null,
      mediaVisible: !!rect && rect.bottom > visibleTop && rect.top < visibleBottom && rect.right > 0 && rect.left < innerWidth,
      mediaFullyVisible: !!rect && !!ownerRect && rect.top >= visibleTop && rect.bottom <= visibleBottom,
      currentTime: video?.currentTime ?? null,
      ownerScrollTop: owner?.scrollTop ?? null,
      status: document.querySelector('.subtitle-status, .demo-subtitle-status')?.textContent,
    };
  })()`);
  const file = await screenshot(name);
  const preconditionMet = !requireHiddenBefore || !before.mediaVisible;
  return { preconditionMet, passed: preconditionMet && after.mediaFullyVisible, before, after, beforeScreenshot, screenshot: file };
}

async function navigate(url) {
  requests.length = 0;
  exceptions.length = 0;
  await send('Page.navigate', { url }, sessionId);
  await waitFor('document.readyState === "complete" && document.querySelector("h1")');
  await settle();
}

async function screenshot(name) {
  const result = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }, sessionId);
  const file = path.join(outDir, `${name}.png`);
  await writeFile(file, Buffer.from(result.data, 'base64'));
  return file;
}

async function metrics() {
  return evaluate(`(() => {
    const scrollables = [...document.querySelectorAll('*')].filter((el) => {
      const style = getComputedStyle(el);
      return /(auto|scroll)/.test(style.overflowY) && el.scrollHeight > el.clientHeight + 4;
    }).map((el) => ({ className: el.className, clientHeight: el.clientHeight, scrollHeight: el.scrollHeight }));
    const rect = (selector) => {
      const el = document.querySelector(selector);
      if (!el) return null;
      const r = el.getBoundingClientRect();
      return { top: Math.round(r.top), bottom: Math.round(r.bottom), width: Math.round(r.width), height: Math.round(r.height) };
    };
    return {
      viewport: { width: innerWidth, height: innerHeight },
      document: { clientHeight: document.documentElement.clientHeight, scrollHeight: document.documentElement.scrollHeight },
      body: { clientHeight: document.body.clientHeight, scrollHeight: document.body.scrollHeight },
      scrollables,
      nav: rect('.app-rail'),
      host: rect('.view-host'),
      dropzone: rect('.dropzone'),
      video: rect('video'),
      cueList: rect('.cue-list, .demo-cue-list'),
      subtitles: rect('.subtitle-conversation, .demo-subtitle-conversation'),
      downloads: rect('.detail-downloads, .demo-artifacts'),
      progress: {
        summary: document.querySelector('.progress-summary')?.textContent?.trim() ?? null,
        visiblePercentCount: document.querySelectorAll('.progress-percent').length,
        visibleStageSummaryCount: document.querySelectorAll('.progress-stage').length,
        trackDividerCount: document.querySelectorAll('.tl-dividers span').length,
        stageBadgeCount: document.querySelectorAll('.stage-chip').length,
        stageLabelCount: document.querySelectorAll('.stage-name').length,
        trackHeight: rect('.tl-track')?.height ?? null,
      },
      horizontalOverflow: document.documentElement.scrollWidth > innerWidth + 1,
    };
  })()`);
}

await send('Page.enable', {}, sessionId);
await send('Runtime.enable', {}, sessionId);
await send('Network.enable', {}, sessionId);
await send('Fetch.enable', { patterns: [{ urlPattern: '*' }] }, sessionId);

const report = { round, origin, reducedMotion, viewports: {}, files: [], demoRequests: [], demoApiRequests: [], exceptions: [], interactions: {}, longSubtitle: {} };
for (const viewport of [{ width: 1440, height: 1000 }, { width: 390, height: 844 }]) {
  const key = `${viewport.width}x${viewport.height}`;
  report.viewports[key] = {};
  await send('Emulation.setDeviceMetricsOverride', { width: viewport.width, height: viewport.height, deviceScaleFactor: 1, mobile: viewport.width < 600 }, sessionId);
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: reducedMotion ? 'reduce' : 'no-preference' }] }, sessionId);

  await navigate(`${origin}/#/workbench`);
  await waitFor('.dropzone');
  report.viewports[key].workbench = await metrics();
  report.files.push(await screenshot(`${key}-workbench`));
  await evaluate(`(() => {
    const input = document.querySelector('.dropzone input[type="file"]');
    const transfer = new DataTransfer();
    transfer.items.add(new File([new Uint8Array(2048)], 'lecture-01-intro-to-networking.mp4', { type: 'video/mp4' }));
    input.files = transfer.files;
    input.dispatchEvent(new Event('change', { bubbles: true }));
    return true;
  })()`);
  await waitFor('.dropzone.has-file, .dropzone.selected');
  await settle();
  report.viewports[key].workbenchSelected = await metrics();
  report.files.push(await screenshot(`${key}-workbench-selected`));

  await navigate(`${origin}/#/jobs`);
  await waitFor('.history-list, .history-empty');
  report.viewports[key].library = await metrics();
  report.files.push(await screenshot(`${key}-library`));

  await navigate(`${origin}/#/jobs/${successId}`);
  await waitFor('document.querySelector("video") && document.querySelector(".cue-list")');
  await evaluate(`(() => { const video = document.querySelector("video"); if (video) { video.preload = "auto"; video.load(); } return true; })()`);
  await waitFor('document.querySelector("video")?.readyState >= 2');
  await settle();
  report.viewports[key].detail = await metrics();
  report.files.push(await screenshot(`${key}-detail`));

  await evaluate(`(() => {
    const input = document.querySelector('.subtitle-search input');
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    setter.call(input, 'server');
    input.dispatchEvent(new Event('input', { bubbles: true }));
    return true;
  })()`);
  await waitFor('.cue.is-match');
  await settle();
  report.files.push(await screenshot(`${key}-detail-search`));
  report.interactions[key] = await evaluate(`(() => ({
    matchCount: document.querySelectorAll('.cue.is-match').length,
    currentCount: document.querySelectorAll('.cue.is-current').length,
    dualHighlightCount: document.querySelectorAll('.cue.is-current.is-match').length,
    query: document.querySelector('.subtitle-search input')?.value,
  }))()`);

  if (viewport.width >= 1000) {
    await evaluate(`(() => { const video = document.querySelector("video"); if (video) { video.preload = "auto"; video.load(); } return true; })()`);
    await waitFor('document.querySelector("video")?.readyState >= 2');
    await evaluate(`document.querySelector('.cue[data-cue-index="2"]')?.click()`);
    await waitFor('document.querySelector("video")?.currentTime > 10');
    await settle();
    report.interactions[key].seek = await evaluate(`(() => {
      const video = document.querySelector('video');
      return { currentTime: video?.currentTime, status: document.querySelector('.subtitle-status')?.textContent };
    })()`);
    await evaluate(`(() => {
      const region = document.querySelector('.subtitle-conversation');
      region?.focus();
      region?.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', bubbles: true }));
      return true;
    })()`);
    await settle();
    await evaluate(`(() => {
      const region = document.querySelector('.subtitle-conversation');
      region?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      return true;
    })()`);
    await settle();
    report.interactions[key].keyboard = await evaluate(`(() => {
      const region = document.querySelector('.subtitle-conversation');
      const before = { current: document.querySelector('.cue.is-current')?.getAttribute('data-cue-index'), time: document.querySelector('video')?.currentTime };
      region?.dispatchEvent(new KeyboardEvent('keydown', { key: '/', bubbles: true }));
      const searchFocused = document.activeElement === document.querySelector('.subtitle-search input');
      region?.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
      const searchBlurred = document.activeElement !== document.querySelector('.subtitle-search input');
      const list = document.querySelector('.cue-list');
      if (list) { list.scrollTop = 80; list.dispatchEvent(new Event('scroll', { bubbles: true })); }
      return { before, searchFocused, searchBlurred };
    })()`);
    await settle();
    report.interactions[key].paused = await evaluate(`document.querySelector('.subtitle-status')?.textContent.includes('已暂停跟随')`);
    await evaluate(`document.querySelector('.subtitle-return')?.click()`);
    await settle();
    report.interactions[key].returned = await evaluate(`document.querySelector('.subtitle-status')?.textContent.includes('正在跟随当前字幕')`);
    await send('Page.reload', { ignoreCache: false }, sessionId);
    await waitFor('document.readyState === "complete" && document.querySelector(".cue-list")');
    await evaluate(`(() => { const video = document.querySelector("video"); if (video) { video.preload = "auto"; video.load(); } return true; })()`);
    await waitFor('document.querySelector("video")?.readyState >= 2');
    await settle();
    report.interactions[key].restored = await evaluate(`(() => ({
      query: document.querySelector('.subtitle-search input')?.value,
      current: document.querySelector('.cue.is-current')?.getAttribute('data-cue-index'),
      follow: document.querySelector('.subtitle-status')?.textContent.includes('正在跟随当前字幕'),
    }))()`);
    report.interactions[key].detailSeek = await seekEvidence({
      ownerSelector: '.view-host',
      subtitleSelector: '.detail-subtitles',
      cueSelector: '.cue[data-cue-index="2"]',
      name: `${key}-detail-seek-evidence`,
      requireHiddenBefore: false,
    });
  }

  if (viewport.width < 600) {
    report.interactions[key].detailSeek = await seekEvidence({
      ownerSelector: '.view-host',
      subtitleSelector: '.detail-subtitles',
      cueSelector: '.cue[data-cue-index="2"]',
      name: `${key}-detail-mobile-seek`,
      requireHiddenBefore: true,
    });
    report.viewports[key].detailAfterSeek = await metrics();
  }
  await evaluate(`document.querySelector(".detail-downloads")?.scrollIntoView({ block: "start" })`);
  await settle();
  report.viewports[key].detailDownloads = await metrics();
  report.files.push(await screenshot(`${key}-detail-downloads`));

  await navigate(`${origin}/demo/`);
  await waitFor('document.querySelector(".demo-cue-list") && document.querySelector("video")');
  await evaluate(`(() => { const video = document.querySelector("video"); if (video) { video.preload = "auto"; video.load(); } return true; })()`);
  await waitFor('document.querySelector("video")?.readyState >= 2');
  report.demoRequests.push(...requests.filter((url) => !url.startsWith(origin)));
  report.viewports[key].demo = await metrics();
  report.files.push(await screenshot(`${key}-demo`));
  report.interactions[key].demoSeek = await seekEvidence({
    ownerSelector: '.demo-main',
    subtitleSelector: '.demo-subtitles',
    cueSelector: '.demo-cue[data-cue-index="2"]',
    name: `${key}-demo-seek-evidence`,
    requireHiddenBefore: false,
  });
  if (viewport.width < 600) {
    report.interactions[key].demoSeek = await seekEvidence({
      ownerSelector: '.demo-main',
      subtitleSelector: '.demo-subtitles',
      cueSelector: '.demo-cue[data-cue-index="2"]',
      name: `${key}-demo-mobile-seek`,
      requireHiddenBefore: true,
    });
    report.viewports[key].demoAfterSeek = await metrics();
  }
  await evaluate(`document.querySelector(".demo-artifacts")?.scrollIntoView({ block: "start" })`);
  await settle();
  report.viewports[key].demoArtifacts = await metrics();
  report.files.push(await screenshot(`${key}-demo-artifacts`));
  report.demoApiRequests.push(...requests.filter((url) => /\/api\//.test(url)));
  report.exceptions.push(...exceptions);

  await navigate(`${origin}/#/jobs/${longId}`);
  await waitFor('document.querySelectorAll(".cue").length === 5000', 30000);
  await settle();
  report.longSubtitle[key] = await metrics();
  report.longSubtitle[key].cueCount = await evaluate('document.querySelectorAll(".cue").length');
  report.files.push(await screenshot(`${key}-detail-5000`));
}

await writeFile(path.join(outDir, 'metrics.json'), JSON.stringify(report, null, 2));
removeFetch();
removeNetwork();
removeRuntime();
await send('Target.closeTarget', { targetId });
browserSocket.close();
console.log(`Captured ${report.files.length} screenshots in ${outDir}`);
console.log(JSON.stringify({ demoApiRequests: report.demoApiRequests, exceptions: report.exceptions }, null, 2));
