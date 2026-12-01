/**
 * T-037 headless probe for the *compiled* Electron shell code.
 *
 * Loads freshly compiled CommonJS output (tests/.tmp/t037/js, produced by tsc
 * from web/desktop/src) and exercises the real functions without importing
 * Electron or opening any window.  Input is one JSON request on stdin, output
 * is one JSON object on stdout.  Actions: settings_*, paths (T-040
 * `resolvePaths` / `defaultPaths`), path_arguments (compiled `pathArguments`),
 * gate, appdata.
 */
'use strict';

const fs = require('node:fs');
const path = require('node:path');

function load(buildDir, name) {
  return require(path.join(buildDir, name));
}

function extractFunction(source, name) {
  const marker = 'function ' + name + '(';
  const start = source.indexOf(marker);
  if (start < 0) throw new Error('missing function: ' + name);
  const brace = source.indexOf('{', start);
  let depth = 0;
  for (let i = brace; i < source.length; i += 1) {
    if (source[i] === '{') depth += 1;
    if (source[i] === '}') {
      depth -= 1;
      if (depth === 0) return source.slice(start, i + 1);
    }
  }
  throw new Error('unbalanced function: ' + name);
}

function extractConst(source, name) {
  const marker = 'const ' + name + ' =';
  const start = source.indexOf(marker);
  if (start < 0) throw new Error('missing const: ' + name);
  let i = start + marker.length;
  let depth = 0;
  for (; i < source.length; i += 1) {
    const ch = source[i];
    if (ch === '(' || ch === '[' || ch === '{') depth += 1;
    if (ch === ')' || ch === ']' || ch === '}') depth -= 1;
    if (ch === ';' && depth === 0) return source.slice(start + marker.length, i).trim();
  }
  throw new Error('unterminated const: ' + name);
}

function errorOf(error) {
  if (error && typeof error === 'object' && typeof error.code === 'string') {
    return { code: error.code, message: String(error.message || '') };
  }
  return { code: 'unexpected', message: String(error && error.message ? error.message : error) };
}

async function settings(request, settings) {
  const file = request.file;
  if (request.action === 'settings_read') {
    try {
      return { ok: true, value: await settings.readSettings(file) };
    } catch (error) {
      return { ok: false, error: errorOf(error) };
    }
  }
  if (request.action === 'settings_write') {
    try {
      await settings.writeSettings(file, request.values);
      return { ok: true };
    } catch (error) {
      return { ok: false, error: errorOf(error) };
    }
  }
  if (request.action === 'validate_runtime') {
    try {
      return { ok: true, value: await settings.validateRuntimeDirectory(request.candidate, request.installRoot) };
    } catch (error) {
      return { ok: false, error: errorOf(error) };
    }
  }
  throw new Error('unknown settings action: ' + request.action);
}

function gate(request, buildDir) {
  const source = fs.readFileSync(path.join(buildDir, 'main.js'), 'utf8');
  const ids = eval('(' + extractConst(source, 'INSTALLABLE_CHECK_IDS') + ')');
  const labels = eval('(' + extractConst(source, 'CHECK_GATE_LABELS') + ')');
  const body = [
    extractFunction(source, 'isInstallableItem'),
    extractFunction(source, 'checksGate'),
    'return { checksGate, isInstallableItem };',
  ].join('\n');
  // The compiled functions close over exactly these two constants.
  const api = new Function('INSTALLABLE_CHECK_IDS', 'CHECK_GATE_LABELS', body)(ids, labels);
  return {
    ok: true,
    ids: ids,
    labels: labels,
    cases: request.cases.map((entry) => ({
      name: entry.name,
      gate: api.checksGate(entry.report, entry.state),
      ok: entry.report ? entry.report.ok : null,
    })),
  };
}

function appdata(request, buildDir) {
  const source = fs.readFileSync(path.join(buildDir, 'main.js'), 'utf8');
  const body = [
    'let startupPathIssue = null;',
    extractFunction(source, 'fallbackHomeDirectory'),
    extractFunction(source, 'safePath'),
    "const appData = safePath('appData', () => node_path_1.default.join(fallbackHomeDirectory(), '.dubstudio'));",
    'return { appData, startupPathIssue };',
  ].join('\n');
  const fakeApp = {
    getPath(name) {
      if (request.throwNames.includes(name)) throw new Error('getPath(' + name + ') failed');
      return request.paths[name];
    },
  };
  const factory = new Function('electron_1', 'node_path_1', 'process', 'console', body);
  return {
    ok: true,
    value: factory({ app: fakeApp }, { default: path }, { env: request.env || {} }, {
      error() { /* expected fallback logging */ },
    }),
  };
}

/**
 * T-040: the real compiled `resolvePaths` / `defaultPaths` from runtime.js.
 * The options object is passed through verbatim, so a caller can also smuggle
 * `settings.runtime_directory` in to prove it is not consumed.
 */
function paths(request, buildDir) {
  const runtime = load(buildDir, 'runtime.js');
  const fn = runtime[request.fn];
  if (typeof fn !== 'function') throw new Error('missing export: ' + request.fn);
  return {
    ok: true,
    fn: request.fn,
    value: fn(request.options),
    envNames: { runtime: runtime.RUNTIME_ROOT_ENV, models: runtime.MODELS_DIR_ENV },
  };
}

/**
 * T-040: the real compiled `pathArguments` (the only producer of the two CLI
 * flags).  `modelsArgumentUnsupported` is a module-scope flag, re-created here
 * as a closure variable so the normal (non-degraded) argv can be observed.
 */
function pathArguments(request, buildDir) {
  const source = fs.readFileSync(path.join(buildDir, 'main.js'), 'utf8');
  const api = new Function([
    'let modelsArgumentUnsupported = false;',
    extractFunction(source, 'pathArguments'),
    'return { pathArguments };',
  ].join('\n'))();
  return { ok: true, argv: api.pathArguments(request.paths) };
}

async function main() {
  const request = JSON.parse(fs.readFileSync(0, 'utf8'));
  const buildDir = request.buildDir;
  if (request.action.startsWith('settings_') || request.action === 'validate_runtime') {
    process.stdout.write(JSON.stringify(await settings(request, load(buildDir, 'settings.js'))));
    return;
  }
  if (request.action === 'paths') {
    process.stdout.write(JSON.stringify(paths(request, buildDir)));
    return;
  }
  if (request.action === 'path_arguments') {
    process.stdout.write(JSON.stringify(pathArguments(request, buildDir)));
    return;
  }
  if (request.action === 'gate') {
    process.stdout.write(JSON.stringify(gate(request, buildDir)));
    return;
  }
  if (request.action === 'appdata') {
    process.stdout.write(JSON.stringify(appdata(request, buildDir)));
    return;
  }
  throw new Error('unknown action: ' + request.action);
}

main().catch((error) => {
  process.stdout.write(JSON.stringify({ ok: false, error: errorOf(error) }));
  process.exitCode = 1;
});
