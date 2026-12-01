/**
 * T-028 display-layer evidence capture via Electron remote-debugging (CDP).
 * Run as: node tests/web/t028_cdp_evidence.cjs <wsUrl> <outDir> <label>
 *
 * Writes only under tests/.tmp/t028 (outDir).  Uses Node's built-in WebSocket
 * (Node >= 22).  No product code is touched.
 */
const fs = require('node:fs');
const path = require('node:path');

const [wsUrl, outDir, label] = process.argv.slice(2);
if (!wsUrl || !outDir || !label) {
  console.error('usage: node t028_cdp_evidence.cjs <wsUrl> <outDir> <label>');
  process.exit(2);
}
fs.mkdirSync(outDir, { recursive: true });

let nextId = 1;
const pending = new Map();
let ws;

function send(method, params = {}, sessionId) {
  return new Promise((resolve, reject) => {
    const id = nextId++;
    pending.set(id, { resolve, reject });
    ws.send(JSON.stringify({ id, method, params, ...(sessionId ? { sessionId } : {}) }));
  });
}

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

async function main() {
  // Accept either a ws:// URL or an http(s) CDP base (e.g. http://127.0.0.1:9333).
  let target = wsUrl;
  if (/^https?:\/\//i.test(target)) {
    const version = await (await fetch(target.replace(/\/$/, '') + '/json/version')).json();
    target = version.webSocketDebuggerUrl;
    if (!target) throw new Error('no webSocketDebuggerUrl from /json/version');
  }
  ws = new WebSocket(target);
  await new Promise((resolve, reject) => {
    ws.addEventListener('open', resolve, { once: true });
    ws.addEventListener('error', reject, { once: true });
  });
  const consoleMessages = [];
  const networkFailures = [];
  const responses = [];
  ws.addEventListener('message', (ev) => {
    const msg = JSON.parse(String(ev.data));
    if (msg.id && pending.has(msg.id)) {
      const { resolve, reject } = pending.get(msg.id);
      pending.delete(msg.id);
      if (msg.error) reject(new Error(JSON.stringify(msg.error)));
      else resolve(msg.result);
      return;
    }
    const m = msg.method || '';
    if (m === 'Runtime.consoleAPICalled' && msg.params) {
      const p = msg.params;
      consoleMessages.push({ type: p.type, text: (p.args || []).map((a) => a.value ?? a.description ?? '').join(' '), ts: p.timestamp });
    }
    if (m === 'Log.entryAdded' && msg.params && msg.params.entry) {
      const e = msg.params.entry;
      consoleMessages.push({ type: 'log:' + e.level, text: e.text, source: e.source, url: e.url });
    }
    if (m === 'Network.loadingFailed' && msg.params) networkFailures.push(msg.params);
    if (m === 'Network.responseReceived' && msg.params && msg.params.response) {
      const r = msg.params.response;
      responses.push({ status: r.status, url: r.url, mimeType: r.mimeType });
    }
  });

  // Target the Electron page (type=page), not the browser target.
  const { targetInfos } = await send('Target.getTargets');
  const page = targetInfos.find((t) => t.type === 'page');
  if (!page) throw new Error('no page target');
  const { sessionId } = await send('Target.attachToTarget', { targetId: page.targetId, flatten: true });
  await send('Runtime.enable', {}, sessionId);
  await send('Log.enable', {}, sessionId);
  await send('Network.enable', {}, sessionId);
  await send('Page.enable', {}, sessionId);

  // Give any in-flight initial loads a moment to be observed (short: setup page is transient).
  await sleep(300);

  const evalExpr = async (expression) => {
    const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: false }, sessionId);
    if (r.exceptionDetails) throw new Error('evaluate failed: ' + JSON.stringify(r.exceptionDetails));
    return r.result.value;
  };

  const dom = await evalExpr(`JSON.stringify({
    title: document.title,
    url: location.href,
    wordmark: (() => {
      const candidates = Array.from(document.querySelectorAll('.wordmark, .brand, .logo-text, [class*=brand], [class*=wordmark]'));
      return candidates.map(e => (e.textContent || '').trim()).filter(Boolean);
    })(),
    bodyText: (document.body ? document.body.innerText : '').slice(0, 4000),
    images: Array.from(document.images || []).map(i => ({ src: i.getAttribute('src'), complete: i.complete, w: i.naturalWidth, h: i.naturalHeight })),
    hasBridge: typeof window.studyHackDesktop !== 'undefined'
  })`);

  const shot = await send('Page.captureScreenshot', { format: 'png', captureBeyondViewport: false }, sessionId);
  const shotPath = path.join(outDir, label + '-screen.png');
  fs.writeFileSync(shotPath, Buffer.from(shot.data, 'base64'));

  const evidence = {
    label,
    capturedAt: new Date().toISOString(),
    targetTitle: page.title,
    targetUrl: page.url,
    dom: JSON.parse(dom),
    screenshot: shotPath,
    consoleMessages,
    networkFailures,
    responses,
    failedResponses: responses.filter((r) => r.status >= 400),
  };
  const outPath = path.join(outDir, label + '-cdp.json');
  // Snapshot once: keep only genuine failures (exclude benign net::ERR_ABORTED
  // from transient navigations) so file and console summary are consistent.
  const genuineFailures = networkFailures.filter((f) => !/ERR_ABORTED/i.test(f.errorText || ''));
  const consoleErrors = consoleMessages.filter((m) => m.type === 'error' || m.type === 'log:error');
  evidence.consoleErrors = consoleErrors;
  evidence.rawNetworkFailures = networkFailures;
  evidence.networkFailures = genuineFailures;
  evidence.failedResponses = responses.filter((r) => r.status >= 400);
  const rawJson = JSON.stringify(evidence);
  fs.writeFileSync(outPath, rawJson);
  // Emit an ASCII-escaped summary for PowerShell 5.1 consumers (GBK console safe).
  const summary = {
    evidenceFile: outPath, screenshot: shotPath, targetTitle: evidence.targetTitle,
    title: evidence.dom.title, url: evidence.dom.url,
    hasBridge: evidence.dom.hasBridge, images: evidence.dom.images, wordmark: evidence.dom.wordmark,
    failedResponses: evidence.failedResponses, networkFailures: genuineFailures.length,
    rawFailureReasons: networkFailures.map((f) => f.errorText || ''), consoleErrors,
  };
  // JSON.stringify escapes non-ASCII as-is (UTF-8); force \\uXXXX for console safety.
  const asciiJson = JSON.stringify(summary).replace(/[\u007f-\uffff]/g, (c) => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0'));
  console.log(asciiJson);
  ws.close();
}

main().catch((e) => { console.error('CDP_EVIDENCE_ERROR=' + e.message); process.exit(3); });
