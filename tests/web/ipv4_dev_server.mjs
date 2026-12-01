import path from 'node:path';
import { createServer, loadConfigFromFile } from '../../web/node_modules/vite/dist/node/index.js';

const [configFile, root, cacheDir] = process.argv.slice(2);
if (!configFile || !root || !cacheDir) {
  throw new Error('usage: node ipv4_dev_server.mjs <config> <root> <cacheDir>');
}

// Load an exact test-local copy so Vite's transient bundled-config file stays in tests/.
// No CLI --host is supplied: server.host/port must come from web/vite.config.ts.
const loaded = await loadConfigFromFile(
  { command: 'serve', mode: 'development' },
  configFile,
  path.dirname(configFile),
);
const server = await createServer({
  ...loaded.config,
  configFile: false,
  root,
  cacheDir,
  logLevel: 'error',
});
let result;
try {
  await server.listen();
  const address = server.httpServer.address();
  const response = await fetch('http://127.0.0.1:5173/');
  const body = await response.text();
  result = {
    address: address.address,
    port: address.port,
    status: response.status,
    rootHtml: body.includes('<div id="root"></div>'),
  };
} finally {
  await server.close();
}
console.log(JSON.stringify({ ...result, stopped: true }));
// Vite/esbuild may retain service handles after close(); never leave the probe running.
process.exit(0);
