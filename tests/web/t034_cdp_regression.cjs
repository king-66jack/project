/**
 * T-034/T-035 regression: navigate an Electron page via CDP, record console
 * errors and every network request, then dump DOM summary as JSON.
 * Usage: node t034_cdp_regression.cjs <httpCDPBase> <url> <outDir> <label>
 * Writes only under outDir (tests/.tmp/...).  Read-only helper.
 */
const fs = require('node:fs');
const path = require('node:path');

const [base, url, outDir, label] = process.argv.slice(2);
if (!base || !url || !outDir || !label) {
  console.error('usage: node t034_cdp_regression.cjs <httpCDPBase> <url> <outDir> <label>');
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
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function main() {
  const version = await (await fetch(base.replace(/\/$/, '') + '/json/version')).json();
  ws = new WebSocket(version.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener('open', resolve, { once: true });
    ws.addEventListener('error', reject, { once: true });
  });
  const consoleErrors = [];
  const requests = [];
  const failures = [];
  const responses = [];
  let collecting = false;
  ws.addEventListener('message', (ev) => {
    const msg = JSON.parse(String(ev.data));
    if (msg.id && pending.has(msg.id)) {
      const p = pending.get(msg.id);
      pending.delete(msg.id);
      msg.error ? p.reject(new Error(JSON.stringify(msg.error))) : p.resolve(msg.result);
      return;
    }
    if (!collecting) return;
    if (msg.method === 'Runtime.consoleAPICalled' && msg.params && msg.params.type === 'error') {
      consoleErrors.push((msg.params.args || []).map((a) => a.value ?? a.description ?? '').join(' '));
    }
    if (msg.method === 'Log.entryAdded' && msg.params && msg.params.entry && msg.params.entry.level === 'error') {
      consoleErrors.push(msg.params.entry.text);
    }
    if (msg.method === 'Network.requestWillBeSent' && msg.params) {
      requests.push(msg.params.request.url);
    }
    if (msg.method === 'Network.responseReceived' && msg.params && msg.params.response) {
      responses.push({ url: msg.params.response.url, status: msg.params.response.status });
    }
    if (msg.method === 'Network.loadingFailed' && msg.params) {
      failures.push(msg.params.errorText || 'loadingFailed');
    }
  });
  const { targetInfos } = await send('Target.getTargets');
  const page = targetInfos.find((t) => t.type === 'page');
  if (!page) throw new Error('no page target');
  const { sessionId } = await send('Target.attachToTarget', { targetId: page.targetId, flatten: true });
  await send('Runtime.enable', {}, sessionId);
  await send('Log.enable', {}, sessionId);
  await send('Network.enable', {}, sessionId);
  await send('Page.enable', {}, sessionId);
  await send('Page.navigate', { url }, sessionId);
  collecting = true;
  await sleep(2500);
  const evalResult = await send('Runtime.evaluate', {
    expression: 'JSON.stringify({title:document.title,url:location.href,root:document.getElementById("root")?document.getElementById("root").childElementCount:-1,text:(document.body?document.body.innerText:"").slice(0,1200),hasBridge:typeof window.studyHackDesktop!=="undefined"})',
    returnByValue: true,
  }, sessionId);
  if (evalResult.exceptionDetails) throw new Error('evaluate failed: ' + JSON.stringify(evalResult.exceptionDetails));
  const dom = JSON.parse(evalResult.result.value);
  const evidence = {
    label, url, dom, consoleErrors,
    requests, apiRequests: requests.filter((u) => /\/api\b/i.test(u)),
    responses, failedResponses: responses.filter((r) => r.status >= 400),
    failures,
  };
  const outPath = path.join(outDir, label + '-regression.json');
  fs.writeFileSync(outPath, JSON.stringify(evidence, null, 2));
  const summary = {
    file: outPath, title: dom.title, loadedUrl: dom.url, rootChildren: dom.root,
    consoleErrors, apiRequests: evidence.apiRequests, failedResponses: evidence.failedResponses,
    requestCount: requests.length,
  };
  console.log(JSON.stringify(summary).replace(/[\u007f-\uffff]/g, (c) => '\\u' + c.charCodeAt(0).toString(16).padStart(4, '0')));
  ws.close();
}
main().catch((e) => { console.error('CDP_REGRESSION_ERROR=' + e.message); process.exit(3); });
