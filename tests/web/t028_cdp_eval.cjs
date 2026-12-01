/**
 * Evaluate an arbitrary JS expression in the Electron page via CDP.
 * Usage: node t028_cdp_eval.cjs <httpCDPBase> <expression|base64:...>
 * Prints the returnByValue result as JSON. Read-only helper; writes nothing.
 */
const [base, rawExpression] = process.argv.slice(2);
if (!base || !rawExpression) {
  console.error('usage: node t028_cdp_eval.cjs <httpCDPBase> <expression|base64:...>');
  process.exit(2);
}
const expression = rawExpression.startsWith('base64:')
  ? Buffer.from(rawExpression.slice(7), 'base64').toString('utf8')
  : rawExpression;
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
async function main() {
  const version = await (await fetch(base.replace(/\/$/, '') + '/json/version')).json();
  ws = new WebSocket(version.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener('open', resolve, { once: true });
    ws.addEventListener('error', reject, { once: true });
  });
  ws.addEventListener('message', (ev) => {
    const msg = JSON.parse(String(ev.data));
    if (msg.id && pending.has(msg.id)) {
      const p = pending.get(msg.id); pending.delete(msg.id);
      msg.error ? p.reject(new Error(JSON.stringify(msg.error))) : p.resolve(msg.result);
    }
  });
  const { targetInfos } = await send('Target.getTargets');
  const page = targetInfos.find((t) => t.type === 'page');
  if (!page) throw new Error('no page target');
  const { sessionId } = await send('Target.attachToTarget', { targetId: page.targetId, flatten: true });
  await send('Runtime.enable', {}, sessionId);
  const r = await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true, userGesture: true }, sessionId);
  if (r.exceptionDetails) throw new Error('eval failed: ' + JSON.stringify(r.exceptionDetails));
  console.log(typeof r.result.value === 'string' ? r.result.value : JSON.stringify(r.result.value));
  ws.close();
}
main().catch((e) => { console.error('CDP_EVAL_ERROR=' + e.message); process.exit(3); });
