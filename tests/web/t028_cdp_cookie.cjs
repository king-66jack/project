/**
 * Read the HttpOnly desktop token cookie from an Electron CDP session.
 * Usage: node t028_cdp_cookie.cjs <httpCDPBase> <origin>
 * Prints JSON: {"token":"...","cookies":[...]} to stdout.
 * Read-only against the app; writes nothing.
 */
const [base, origin] = process.argv.slice(2);
if (!base || !origin) {
  console.error('usage: node t028_cdp_cookie.cjs <httpCDPBase> <origin>');
  process.exit(2);
}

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
  const r = await send('Network.getCookies', { urls: [origin] }, sessionId);
  const cookies = (r.cookies || []).filter((c) => c.name === 'studyhack_desktop_token');
  console.log(JSON.stringify({ token: cookies.length ? cookies[0].value : null, cookieCount: cookies.length }));
  ws.close();
}
main().catch((e) => { console.error('CDP_COOKIE_ERROR=' + e.message); process.exit(3); });
