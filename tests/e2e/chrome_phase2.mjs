/** Real Chrome/CDP Phase 2 acceptance. All evidence stays under tests/. */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { spawn } from 'node:child_process';

const root = path.resolve(import.meta.dirname, '../..');
const evidence = path.join(root, 'tests/e2e/.tmp/phase2_chrome');
fs.rmSync(evidence, { recursive: true, force: true });
fs.mkdirSync(evidence, { recursive: true });
const chrome = 'C:/Program Files/Google/Chrome/Application/chrome.exe';
const port = 9333;
const base = process.env.PHASE2_BASE_URL || 'http://127.0.0.1:5173';
const profile = path.join(evidence, 'profile');
const browser = spawn(chrome, [
  '--headless=new', `--remote-debugging-port=${port}`, `--user-data-dir=${profile}`,
  '--no-first-run', '--no-default-browser-check', '--disable-gpu',
  '--autoplay-policy=no-user-gesture-required', '--window-size=1440,1000', 'about:blank',
], { stdio: 'ignore' });

async function waitFor(fn, timeout = 30000) {
  const deadline = Date.now() + timeout;
  let last;
  while (Date.now() < deadline) {
    try { const value = await fn(); if (value) return value; } catch (error) { last = error; }
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  throw last || new Error('condition timed out');
}

let version;
try {
  version = await waitFor(async () => {
    const response = await fetch(`http://127.0.0.1:${port}/json/version`);
    return response.ok ? response.json() : null;
  });
} catch (error) {
  browser.kill();
  throw error;
}
const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, { method: 'PUT' })).json();
const ws = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
let serial = 0;
const pending = new Map();
const handlers = new Map();
ws.onmessage = event => {
  const message = JSON.parse(event.data);
  if (message.id) {
    const item = pending.get(message.id);
    if (!item) return;
    pending.delete(message.id);
    if (message.error) item.reject(new Error(`${item.method} ${message.id}: ${JSON.stringify(message.error)}`));
    else item.resolve(message.result);
  } else {
    for (const handler of handlers.get(message.method) || []) handler(message.params);
  }
};
function send(method, params = {}) {
  const id = ++serial;
  return new Promise((resolve, reject) => {
    pending.set(id, { resolve, reject, method });
    ws.send(JSON.stringify({ id, method, params }));
  });
}
function on(method, handler) {
  const list = handlers.get(method) || [];
  list.push(handler);
  handlers.set(method, list);
}
async function evaluate(expression) {
  let result;
  try {
    result = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true });
  } catch (error) {
    throw new Error(`evaluate failed: ${expression.slice(0, 500)} :: ${error.message}`);
  }
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || JSON.stringify(result.exceptionDetails));
  return result.result.value;
}
async function waitJs(expression, timeout = 30000) {
  return waitFor(async () => (await evaluate(`Boolean(${expression})`)) ? true : null, timeout);
}
async function viewport(width, height, mobile = false) {
  await send('Emulation.setDeviceMetricsOverride', {
    width, height, deviceScaleFactor: 1, mobile, screenWidth: width, screenHeight: height,
  });
}
async function navigate(url) {
  await send('Page.navigate', { url });
  await waitFor(async () => (await evaluate('document.readyState')) === 'complete');
}
async function shot(name, fullPage = false) {
  const result = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: fullPage });
  const file = path.join(evidence, `${name}.png`);
  fs.writeFileSync(file, Buffer.from(result.data, 'base64'));
  report.screenshots.push(file);
}
async function key(key, code, keyCode) {
  await send('Input.dispatchKeyEvent', { type: 'rawKeyDown', key, code, windowsVirtualKeyCode: keyCode });
  await send('Input.dispatchKeyEvent', { type: 'keyUp', key, code, windowsVirtualKeyCode: keyCode });
}
async function setSearch(value) {
  await evaluate(`(() => {
    const input = document.querySelector('.subtitle-search-control input');
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    setter.call(input, ${JSON.stringify(value)});
    input.dispatchEvent(new Event('input', { bubbles: true }));
  })()`);
}
const requests = [];
const consoleErrors = [];
on('Network.requestWillBeSent', event => requests.push({ url: event.request.url, type: event.type, method: event.request.method }));
on('Runtime.exceptionThrown', event => consoleErrors.push(event.exceptionDetails.text));
await send('Page.enable');
await send('Runtime.enable');
await send('Network.enable');
await send('DOM.enable');
await send('Page.addScriptToEvaluateOnNewDocument', { source: `(() => {
  window.__phase2Sse = [];
  const NativeEventSource = window.EventSource;
  window.EventSource = class extends NativeEventSource {
    constructor(url) {
      super(url);
      const row = { url, events: [] };
      window.__phase2Sse.push(row);
      this.addEventListener('message', event => row.events.push({ id: event.lastEventId, payload: JSON.parse(event.data) }));
    }
  };
})()` });

const report = { chrome: version['Browser'], product: version['Product'], checks: [], screenshots: [] };
function pass(name, details = {}) { report.checks.push({ name, status: 'PASS', ...details }); }

try {
  for (const [width, height, mobile] of [[1440, 1000, false], [390, 844, true]]) {
    const size = `${width}x${height}`;
    await viewport(width, height, mobile);
    await navigate(`${base}/#/workbench`);
    await waitJs(`document.querySelector('h1')?.textContent === '创建配音任务' && !document.querySelector('.voices-loading')`);
    const workbench = await evaluate(`(() => {
      const nav = [...document.querySelectorAll('.nav-item')].map(x => x.textContent.trim());
      const drop = document.querySelector('.dropzone');
      return { nav, navVisible: nav.length === 2 && [...document.querySelectorAll('.nav-item')].every(x => x.getBoundingClientRect().height > 0),
        demoEntry: document.body.textContent.includes('Demo 演示'), bodyHeight: document.scrollingElement.scrollHeight,
        viewportHeight: innerHeight, dropHeight: drop.getBoundingClientRect().height };
    })()`);
    assert.deepEqual(workbench.nav, ['工作台', '任务库']);
    assert(workbench.navVisible && !workbench.demoEntry);
    assert(workbench.bodyHeight <= workbench.viewportHeight + 1);
    const doc = await send('DOM.getDocument');
    const inputNode = await send('DOM.querySelector', { nodeId: doc.root.nodeId, selector: 'input[type="file"][accept*="mp4"]' });
    await send('DOM.setFileInputFiles', { nodeId: inputNode.nodeId, files: [path.join(root, 'web/demo/public/sample.mp4')] });
    await waitJs(`document.querySelector('.dropzone.has-file')`);
    const selectedHeight = await evaluate(`document.querySelector('.dropzone').getBoundingClientRect().height`);
    assert(selectedHeight < workbench.dropHeight);
    await shot(`${size}-workbench`);
    pass(`${size} workbench`, { ...workbench, selectedHeight });

    await evaluate(`[...document.querySelectorAll('.nav-item')].find(x => x.textContent.includes('任务库')).click()`);
    await waitJs(`document.querySelector('h1')?.textContent === '任务库' && document.querySelectorAll('.history-item').length === 3`);
    const library = await evaluate(`(() => ({ rows: document.querySelectorAll('.history-item').length,
      ids: [...document.querySelectorAll('.history-id')].map(x => x.textContent.trim()),
      stages: [...document.querySelectorAll('.history-stage')].map(x => x.textContent.trim()),
      statuses: [...document.querySelectorAll('.status-badge')].map(x => x.textContent.trim()),
      percents: [...document.querySelectorAll('.history-percent')].map(x => x.textContent.trim()),
      bodyHeight: document.scrollingElement.scrollHeight, viewportHeight: innerHeight }))()`);
    assert.equal(library.rows, 3);
    assert(library.ids.every(Boolean) && library.stages.every(Boolean) && library.statuses.every(Boolean) && library.percents.every(Boolean));
    assert(library.bodyHeight <= library.viewportHeight + 1);
    await shot(`${size}-library`);
    pass(`${size} library`, library);

    await navigate(`${base}/#/jobs/20261129120002-long`);
    await waitJs(`document.querySelectorAll('.cue').length === 5000`);
    await waitJs(`document.querySelector('video')?.readyState >= 1`);
    const detail = await evaluate(`(() => {
      const list = document.querySelector('.cue-list');
      const media = document.querySelector('.detail-media').getBoundingClientRect();
      const subtitles = document.querySelector('.detail-subtitles').getBoundingClientRect();
      return { cues: document.querySelectorAll('.cue').length, listHeight: list.getBoundingClientRect().height,
        listScrollHeight: list.scrollHeight, bodyHeight: document.scrollingElement.scrollHeight, viewportHeight: innerHeight,
        media: { top: media.top, left: media.left, width: media.width }, subtitles: { top: subtitles.top, left: subtitles.left, width: subtitles.width },
        progressNow: document.querySelector('[role=progressbar]').getAttribute('aria-valuenow'),
        artifacts: document.querySelectorAll('.download-item').length };
    })()`);
    assert.equal(detail.cues, 5000);
    assert(Math.abs(detail.listHeight - Math.min(560, Math.max(240, height * 0.48))) < 1);
    assert(detail.listScrollHeight > detail.listHeight);
    assert(detail.bodyHeight <= detail.viewportHeight + 1);
    assert.equal(detail.artifacts, 4);
    if (!mobile) assert(Math.abs(detail.media.top - detail.subtitles.top) < 2 && detail.subtitles.left > detail.media.left);
    await shot(`${size}-detail-long`);
    pass(`${size} 5000-cue detail layout`, detail);

    await setSearch('cue 2500');
    await waitJs(`document.querySelectorAll('.cue.is-match').length === 1`);
    await evaluate(`document.querySelector('button[aria-label="下一个搜索命中"]').click()`);
    await waitJs(`document.querySelector('.cue.is-current.is-match')`);
    const highlight = await evaluate(`(() => { const cue = document.querySelector('.cue.is-current.is-match'); return { index: cue.dataset.cueIndex, mark: cue.querySelector('mark')?.textContent }; })()`);
    assert.deepEqual(highlight, { index: '2500', mark: 'cue 2500' });
    await evaluate(`document.querySelector('.cue.is-current').click()`);
    await waitFor(async () => Math.abs((await evaluate(`document.querySelector('video').currentTime`)) - 7.497) < 0.08);
    if (mobile) {
      await waitFor(async () => (await evaluate(`(() => { const r = document.querySelector('.detail-media').getBoundingClientRect(); return r.top >= -1 && r.top < innerHeight; })()`)) === true);
    }
    pass(`${size} search dual-highlight and media seek`, { ...highlight, mobile });

    await evaluate(`(() => { const list = document.querySelector('.cue-list'); list.scrollTop = 1200; list.dispatchEvent(new Event('scroll')); })()`);
    await waitJs(`document.body.textContent.includes('已暂停跟随')`);
    await evaluate(`[...document.querySelectorAll('button')].find(x => x.textContent.trim() === '回当前').click()`);
    await waitJs(`document.body.textContent.includes('正在跟随当前字幕')`);
    await evaluate(`document.querySelector('.subtitle-conversation').focus()`);
    const before = await evaluate(`document.querySelector('.cue.is-current').dataset.cueIndex`);
    await key('ArrowDown', 'ArrowDown', 40);
    await waitFor(async () => (await evaluate(`document.querySelector('.cue.is-current').dataset.cueIndex`)) !== before);
    await key('Enter', 'Enter', 13);
    await waitJs(`document.body.textContent.includes('已定位到媒体')`);
    await key('/', 'Slash', 191);
    await waitJs(`document.activeElement === document.querySelector('.subtitle-search-control input')`);
    await key('Escape', 'Escape', 27);
    await waitJs(`document.activeElement !== document.querySelector('.subtitle-search-control input')`);
    pass(`${size} follow keyboard and return-current`);

    await setSearch('needle');
    await evaluate(`document.querySelector('.cue[data-cue-index="3210"]').click()`);
    await evaluate(`(() => { const list = document.querySelector('.cue-list'); list.scrollTop = 1500; list.dispatchEvent(new Event('scroll')); })()`);
    await waitJs(`document.body.textContent.includes('已暂停跟随')`);
    await navigate(`${base}/#/jobs/20261129120002-long`);
    await waitJs(`document.querySelectorAll('.cue').length === 5000`);
    const restored = await evaluate(`({ query: document.querySelector('.subtitle-search-control input').value,
      current: document.querySelector('.cue.is-current')?.dataset.cueIndex,
      follow: document.body.textContent.includes('已暂停跟随') })`);
    assert.deepEqual(restored, { query: 'needle', current: '3210', follow: true });
    pass(`${size} refresh query/cue/follow restore`, restored);

    await navigate(`${base}/#/jobs`);
    await waitJs(`document.querySelectorAll('.history-item').length === 3`);
    await evaluate(`document.querySelector('button[aria-label="打开任务 20261129120001-running"]').click()`);
    await waitJs(`location.hash === '#/jobs/20261129120001-running' && document.querySelector('[role=progressbar]')?.getAttribute('aria-valuenow') === '85'`);
    await send('Page.navigate', { url: 'about:blank' });
    await navigate(`${base}/#/jobs`);
    await waitJs(`document.querySelectorAll('.history-item').length === 3`);
    await navigate(`${base}/#/jobs/20261129120001-running`);
    await waitJs(`document.querySelector('[role=progressbar]')?.getAttribute('aria-valuenow') === '85'`);
    await evaluate(`history.back()`);
    await waitJs(`location.hash === '#/jobs'`);
    await evaluate(`history.forward()`);
    await waitJs(`location.hash === '#/jobs/20261129120001-running'`);
    await navigate(`${base}/#/jobs/20261129120001-running`);
    await waitJs(`document.querySelector('[role=progressbar]')?.getAttribute('aria-valuenow') === '85'`);
    await waitJs(`window.__phase2Sse?.some(row => row.url.includes('/api/jobs/20261129120001-running/events') && row.events.length >= 4)`);
    const sse = await evaluate(`window.__phase2Sse.find(row => row.url.includes('/api/jobs/20261129120001-running/events')).events.map(event => ({ id: event.id, percent: event.payload.percent, status: event.payload.status }))`);
    assert.deepEqual(sse.map(row => row.id), ['1', '2', '3', '4']);
    assert.deepEqual(sse.map(row => row.percent), [0, 10, 62, 85]);
    pass(`${size} deep-link history back/forward refresh and SSE replay`, { sse });

    if (mobile) {
      await navigate(`${base}/#/jobs/20261129120000-terminal`);
      await waitJs(`document.querySelector('h1')?.textContent === '任务详情' && document.body.textContent.includes('20261129120000-terminal')`);
      await evaluate(`localStorage.setItem('studyhack.last_job_id', '20261129120000-terminal')`);
      await evaluate(`[...document.querySelectorAll('button')].find(x => x.textContent.includes('删除任务')).click()`);
      await waitJs(`document.querySelector('[role="alertdialog"]')`);
      await evaluate(`[...document.querySelectorAll('[role="alertdialog"] button')].find(x => x.textContent.trim() === '确认删除').click()`);
      await waitJs(`location.hash === '#/jobs' && !document.body.textContent.includes('20261129120000-terminal')`);
      const deleted = await evaluate(`({ key: localStorage.getItem('studyhack.last_job_id'), hash: location.hash })`);
      assert.deepEqual(deleted, { key: null, hash: '#/jobs' });
      pass(`${size} current-detail delete clears key and returns library`, deleted);
    }
  }

  for (const [width, height, mobile] of [[1440, 1000, false], [390, 844, true]]) {
    const size = `${width}x${height}`;
    await viewport(width, height, mobile);
    const marker = requests.length;
    await navigate(`${base}/demo/`);
    await waitJs(`document.querySelector('h1')?.textContent === '静态演示任务'`);
    await waitFor(async () => (await evaluate(`document.querySelector('video')?.readyState`)) >= 1);
    const demo = await evaluate(`(() => { const video = document.querySelector('video');
      const list = document.querySelector('.demo-cue-list');
      return { duration: video.duration, videoWidth: video.videoWidth, videoHeight: video.videoHeight,
        cues: document.querySelectorAll('.demo-cue').length, listHeight: list.getBoundingClientRect().height,
        bodyHeight: document.scrollingElement.scrollHeight, viewportHeight: innerHeight,
        upload: !!document.querySelector('input[type="file"]') }; })()`);
    assert(demo.duration > 0 && demo.videoWidth > 0 && demo.cues > 0 && !demo.upload);
    assert(Math.abs(demo.listHeight - Math.min(560, Math.max(240, height * 0.48))) < 1);
    assert(demo.bodyHeight <= demo.viewportHeight + 1);
    const demoRequests = requests.slice(marker);
    assert(!demoRequests.some(item => item.url.includes('/api/')));
    assert(demoRequests.some(item => item.url.includes('/demo/sample.mp4')));
    await shot(`${size}-demo`);
    pass(`${size} independent demo visual and zero API`, { ...demo, apiRequests: 0 });
  }
  assert.equal(consoleErrors.length, 0, consoleErrors.join('\n'));
  report.status = 'PASS';
} catch (error) {
  report.status = 'FAIL';
  report.error = error.stack || String(error);
  try { await shot('failure'); } catch {}
  process.exitCode = 1;
} finally {
  fs.writeFileSync(path.join(evidence, 'report.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify({ status: report.status, checks: report.checks.length, error: report.error || null, evidence }, null, 2));
  ws.close();
  browser.kill();
}
