import { spawn } from 'node:child_process';
import { access, constants } from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import type { SetupIssue } from './protocol';

/**
 * 运行时布局（T-039 安装布局 + T-040 单一解析真源）：
 *
 *   安装态：`<安装目录>\runtime`、`<安装目录>\models`（来源 `packaged`，忽略 env）
 *   开发态：`STUDYHACK_RUNTIME_ROOT` / `STUDYHACK_MODELS_DIR` → 否则
 *           `%APPDATA%\studyHack\runtime` / `<项目根>\models`
 *   `<数据目录>\jobs|voices` 用户数据；settings 只留 data_directory（legacy 字段只写回保留）
 *
 * 两处根路径只在 `resolvePaths` 拼一次：sidecar env、自检/计划/安装 argv、向导①展示、
 * ③磁盘分卷共用它，别处不得再拼。`settings.runtime_directory` 已不再是来源（T-040）。
 * 解释器解析顺序只在本文件实现一次：显式覆盖（仅开发）→ runtime\server venv → 内置 python
 * 兜底并明确报“环境未安装”。内置 python 没有 server 依赖，绝不被静默拿来跑 sidecar。
 */

const APP_DIRECTORY_NAME = 'studyHack';
const RUNTIME_DIRECTORY_NAME = 'runtime';
const MODELS_DIRECTORY_NAME = 'models';
const SERVER_ENVIRONMENT_NAME = 'server';

/** 运行时根环境变量：与 server/runner/context.py 的 RUNTIME_ROOT_ENV 同名同义（T-036 冻结契约 1）。 */
export const RUNTIME_ROOT_ENV = 'STUDYHACK_RUNTIME_ROOT';

/** 模型根环境变量：与 server/api/deps.py、server/runner/context.py 的 MODELS_DIR_ENV 同名同义。 */
export const MODELS_DIR_ENV = 'STUDYHACK_MODELS_DIR';

/** 探针脚本：四类依赖都可导入才算 runtime\server 就绪（python-multipart 有两个发行名）。 */
const MODULE_PROBE_SCRIPT = [
  'import importlib',
  "for name in ('fastapi', 'uvicorn', 'yaml'):",
  '    importlib.import_module(name)',
  'try:',
  "    importlib.import_module('multipart')",
  'except ImportError:',
  "    importlib.import_module('python_multipart')",
].join('\n');

const PROBE_TIMEOUT_MS = 20_000;

export type InterpreterSource = 'override' | 'runtime';

export type ProjectRootResolution =
  | { mode: 'bundled'; root: string; serverDirectory: string }
  | { mode: 'override'; root: string; serverDirectory: string; pythonPath: string };

export interface InterpreterResolution {
  pythonPath: string;
  source: InterpreterSource;
}

export type Resolution<Value> =
  | { ok: true; value: Value }
  | { ok: false; issue: SetupIssue };

export interface ProjectRootOptions {
  env: NodeJS.ProcessEnv;
  isPackaged: boolean;
  resourcesPath: string;
}

export interface InterpreterOptions {
  env: NodeJS.ProcessEnv;
  projectRoot: ProjectRootResolution;
  resourcesPath: string;
  /** T-040：唯一解析结果（runtime venv 根从这里取，不再自行解析第二份）。 */
  paths: ResolvedPaths;
}

function fail(code: string, message: string, recovery: string): Resolution<never> {
  return { ok: false, issue: { code, message, recovery } };
}

async function isReadable(target: string): Promise<boolean> {
  try {
    await access(target, constants.R_OK);
    return true;
  } catch {
    return false;
  }
}

async function isExecutable(target: string): Promise<boolean> {
  try {
    await access(target, constants.R_OK | constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

/** 旧默认运行时根（legacy 档）：`%APPDATA%\studyHack\runtime`，无 APPDATA 时回退 `~\studyHack\runtime`。 */
export function defaultRuntimeRoot(appDataDirectory: string): string {
  const base = appDataDirectory && appDataDirectory.trim().length > 0
    ? appDataDirectory
    : os.homedir();
  return path.join(base, APP_DIRECTORY_NAME, RUNTIME_DIRECTORY_NAME);
}

/**
 * 根来源档位（T-040 冻结契约 6）：安装态固定、开发态 env、开发态缺省。
 * 旧的 `settings` 档已删除——那个字段任何模式都不再消费。
 */
export type PathSource = 'packaged' | 'env' | 'legacy_default';

export interface ResolvePathsOptions {
  /** 只能由主进程读 `app.isPackaged` 后传入，渲染层不得判断。 */
  isPackaged: boolean;
  /** `path.dirname(app.getPath('exe'))`；安装态两目录直接挂在它下面。 */
  exeDir: string;
  env: NodeJS.ProcessEnv;
  /** `app.getPath('appData')`；开发态缺省运行时根的父目录。 */
  appDataDir: string;
  /** 开发态模型根缺省 `<repoRoot>\models`；安装态不使用。 */
  repoRoot?: string;
}

export interface ResolvedPaths {
  runtimeRoot: string;
  modelsRoot: string;
  runtimeSource: PathSource;
  modelsSource: PathSource;
  /**
   * 安装态被固定根忽略掉的 env 名（`STUDYHACK_RUNTIME_ROOT` / `STUDYHACK_MODELS_DIR`）。
   * 纯函数只负责报告，写日志由主进程做一次，保证“忽略”可见而不静默。
   */
  ignoredEnv: string[];
}

export type PathsResolution =
  | { ok: true; value: ResolvedPaths }
  | { ok: false; issue: SetupIssue };

function failPaths(code: string, message: string, recovery: string): PathsResolution {
  return { ok: false, issue: { code, message, recovery } };
}

function configuredPath(env: NodeJS.ProcessEnv, name: string): string {
  return (env[name] ?? '').trim();
}

/**
 * 缺省根（不看 env）：安装态 `<exeDir>\{runtime,models}`；开发态
 * `%APPDATA%\studyHack\runtime` 与 `<repoRoot>\models`。
 * `resolvePaths` 以它为基底，`main` 在 env 非法时也用它做只读展示兜底——两处共用，别再拼第三份。
 */
export function defaultPaths(options: Omit<ResolvePathsOptions, 'env'>): ResolvedPaths {
  if (options.isPackaged) {
    return {
      runtimeRoot: path.join(options.exeDir, RUNTIME_DIRECTORY_NAME),
      modelsRoot: path.join(options.exeDir, MODELS_DIRECTORY_NAME),
      runtimeSource: 'packaged',
      modelsSource: 'packaged',
      ignoredEnv: [],
    };
  }
  const repoRoot = (options.repoRoot ?? '').trim();
  return {
    runtimeRoot: defaultRuntimeRoot(options.appDataDir),
    modelsRoot: path.join(repoRoot.length > 0 ? path.resolve(repoRoot) : process.cwd(), MODELS_DIRECTORY_NAME),
    runtimeSource: 'legacy_default',
    modelsSource: 'legacy_default',
    ignoredEnv: [],
  };
}

/**
 * 运行时根 / 模型根的唯一解析真源（T-040 冻结契约 1）。纯函数，不做 IO、不读 settings：
 *
 *   安装态：`<exeDir>\runtime`、`<exeDir>\models`，source=`packaged`，env 一律忽略并上报；
 *   开发态：env 非空且绝对 → 用之（相对路径明确报错）；否则缺省根（source=`legacy_default`）。
 */
export function resolvePaths(options: ResolvePathsOptions): PathsResolution {
  const base = defaultPaths(options);

  if (options.isPackaged) {
    const ignoredEnv: string[] = [];
    if (configuredPath(options.env, RUNTIME_ROOT_ENV).length > 0) ignoredEnv.push(RUNTIME_ROOT_ENV);
    if (configuredPath(options.env, MODELS_DIR_ENV).length > 0) ignoredEnv.push(MODELS_DIR_ENV);
    return { ok: true, value: { ...base, ignoredEnv } };
  }

  const resolved: ResolvedPaths = { ...base };

  const configuredRuntime = configuredPath(options.env, RUNTIME_ROOT_ENV);
  if (configuredRuntime.length > 0) {
    if (!path.isAbsolute(configuredRuntime)) {
      return failPaths(
        'runtime_root_invalid',
        'STUDYHACK_RUNTIME_ROOT 必须是绝对路径。',
        '请填写运行时目录的完整路径后重新启动；安装版固定使用 <安装目录>\\runtime，不需要该变量。',
      );
    }
    resolved.runtimeRoot = path.resolve(configuredRuntime);
    resolved.runtimeSource = 'env';
  }

  const configuredModels = configuredPath(options.env, MODELS_DIR_ENV);
  if (configuredModels.length > 0) {
    if (!path.isAbsolute(configuredModels)) {
      return failPaths(
        'models_dir_invalid',
        'STUDYHACK_MODELS_DIR 必须是绝对路径。',
        '请填写模型目录的完整路径后重新启动；安装版固定使用 <安装目录>\\models，不需要该变量。',
      );
    }
    resolved.modelsRoot = path.resolve(configuredModels);
    resolved.modelsSource = 'env';
  }

  return { ok: true, value: resolved };
}

/** `<runtime 根>\<名称>\Scripts\python.exe`（Windows venv 布局）。 */
function environmentPythonPath(runtimeRoot: string, name: string): string {
  return path.join(runtimeRoot, name, 'Scripts', 'python.exe');
}

/**
 * 已解析运行时根下的服务端 venv 解释器：`<runtime 根>\server\Scripts\python.exe`。
 * 自检/安装链路用它，使 `STUDYHACK_RUNTIME_ROOT` 覆盖时与 sidecar 注入的根保持一致；
 * 不再另设“固定默认根”的入口，避免二次真源。
 */
export function runtimeEnvironmentPythonPath(runtimeRoot: string): string {
  return environmentPythonPath(runtimeRoot, SERVER_ENVIRONMENT_NAME);
}

/** runtime 根下的三个独立 venv（T-035 §1）；同时决定“旧目录是否已装环境”的判定。 */
const RUNTIME_ENVIRONMENT_NAMES = [SERVER_ENVIRONMENT_NAME, 'asr', 'tts'] as const;

/**
 * 旧运行时根下是否已装环境：任一 `<root>\{server,asr,tts}\Scripts\python.exe` 存在即算
 * （T-037 §7）。改目录时据此决定是否需要“将视为未安装”二次确认。
 */
export async function runtimeHasInstalledEnvironment(runtimeRoot: string): Promise<boolean> {
  for (const name of RUNTIME_ENVIRONMENT_NAMES) {
    if (await isExecutable(environmentPythonPath(runtimeRoot, name))) return true;
  }
  return false;
}

/** 安装目录内置瘦 Python：`<resources>\python\python.exe`。 */
export function bundledPythonPath(resourcesPath: string): string {
  return path.join(resourcesPath, 'python', 'python.exe');
}

/** 安装目录内置 ffmpeg：`<resources>\ffmpeg\bin\ffmpeg.exe`。 */
export function bundledFfmpegPath(resourcesPath: string): string {
  return path.join(resourcesPath, 'ffmpeg', 'bin', 'ffmpeg.exe');
}

/**
 * 项目根：安装版默认取安装目录的打包源码（`resources\server\app.py`），
 * `STUDYHACK_PROJECT_ROOT` 只作开发者覆盖；源码树运行时仍以该变量为唯一来源。
 */
export async function resolveProjectRoot(options: ProjectRootOptions): Promise<Resolution<ProjectRootResolution>> {
  const configured = options.env.STUDYHACK_PROJECT_ROOT?.trim() ?? '';
  if (configured.length > 0) {
    if (!path.isAbsolute(configured)) {
      return fail(
        'project_root_invalid',
        'STUDYHACK_PROJECT_ROOT 必须是绝对路径。',
        '请使用完整的项目根目录路径后重新启动；安装版不需要该变量。',
      );
    }
    const root = path.resolve(configured);
    const serverDirectory = path.join(root, 'server');
    const pythonPath = path.join(serverDirectory, '.venv', 'Scripts', 'python.exe');
    const appEntry = path.join(serverDirectory, 'app.py');
    if (!(await isReadable(appEntry)) || !(await isExecutable(pythonPath))) {
      return fail(
        'project_environment_missing',
        '找不到开发覆盖指定的后端源码或 Python venv。',
        `确认 ${appEntry} 与 ${pythonPath} 存在。应用不会创建、迁移或改写 venv；安装版无需设置 STUDYHACK_PROJECT_ROOT。`,
      );
    }
    return { ok: true, value: { mode: 'override', root, serverDirectory, pythonPath } };
  }

  if (!options.isPackaged) {
    return fail(
      'project_root_missing',
      '源码树运行未设置 STUDYHACK_PROJECT_ROOT。',
      '开发调试请设置该环境变量指向含 server/、pipeline/ 的项目根；安装版会直接使用包内源码。',
    );
  }

  const root = path.resolve(options.resourcesPath);
  const serverDirectory = path.join(root, 'server');
  if (!(await isReadable(path.join(serverDirectory, 'app.py')))) {
    return fail(
      'project_source_missing',
      '安装包内缺少后端源码（resources\\server\\app.py）。',
      '安装包不完整，请重新运行 DubStudio 安装程序。',
    );
  }
  return { ok: true, value: { mode: 'bundled', root, serverDirectory } };
}

/** 用发行版 Python 探测 venv 是否已装齐 sidecar 依赖；只读、不改环境。 */
export function probeServerModules(pythonPath: string): Promise<boolean> {
  return new Promise((resolve) => {
    let settled = false;
    const finish = (value: boolean): void => {
      if (settled) return;
      settled = true;
      resolve(value);
    };
    let child;
    try {
      child = spawn(pythonPath, ['-I', '-c', MODULE_PROBE_SCRIPT], {
        windowsHide: true,
        stdio: ['ignore', 'ignore', 'ignore'],
      });
    } catch {
      finish(false);
      return;
    }
    const timer = setTimeout(() => {
      child.kill();
      finish(false);
    }, PROBE_TIMEOUT_MS);
    child.once('error', () => {
      clearTimeout(timer);
      finish(false);
    });
    child.once('close', (code) => {
      clearTimeout(timer);
      finish(code === 0);
    });
  });
}

/**
 * 解释器解析（单点）：
 *   1. 显式覆盖（仅开发）：`STUDYHACK_PYTHON` 优先，否则用开发覆盖根的 `server\.venv`；
 *   2. `<runtimeRoot>\server\Scripts\python.exe`（runtimeRoot 来自 resolvePaths）且四项依赖可导入；
 *   3. 内置 python 存在则以 `runtime_not_installed` 明确失败，引导回向导第 ③ 步。
 */
export async function resolveServerInterpreter(
  options: InterpreterOptions,
): Promise<Resolution<InterpreterResolution>> {
  const explicit = options.env.STUDYHACK_PYTHON?.trim() ?? '';
  if (explicit.length > 0) {
    if (!path.isAbsolute(explicit)) {
      return fail(
        'python_override_invalid',
        'STUDYHACK_PYTHON 必须是绝对路径。',
        '请填写解释器的完整路径后重新启动；安装版不需要该变量。',
      );
    }
    const resolved = path.resolve(explicit);
    if (await isExecutable(resolved)) {
      return { ok: true, value: { pythonPath: resolved, source: 'override' } };
    }
    return fail(
      'python_override_invalid',
      `STUDYHACK_PYTHON 指向的解释器不存在：${resolved}`,
      '修正该环境变量或删除它后重新启动。',
    );
  }

  if (options.projectRoot.mode === 'override') {
    return { ok: true, value: { pythonPath: options.projectRoot.pythonPath, source: 'override' } };
  }

  const managed = environmentPythonPath(options.paths.runtimeRoot, SERVER_ENVIRONMENT_NAME);
  if (await isExecutable(managed)) {
    if (await probeServerModules(managed)) {
      return { ok: true, value: { pythonPath: managed, source: 'runtime' } };
    }
    return fail(
      'runtime_not_installed',
      '已找到运行时解释器，但缺少 fastapi、uvicorn、python-multipart 或 pyyaml。',
      '请回到首次引导第 ③ 步重新安装推理环境后再启动本地服务。',
    );
  }

  if (await isExecutable(bundledPythonPath(options.resourcesPath))) {
    return fail(
      'runtime_not_installed',
      `运行时环境未安装：${options.paths.runtimeRoot}\\server 不存在。`,
      '请回到首次引导第 ③ 步安装推理依赖。在此之前不会用内置 Python 启动本地服务，以免只得到难以理解的 ImportError。',
    );
  }

  return fail(
    'bundled_python_missing',
    '安装包内缺少内置 Python 运行时。',
    '安装包不完整，请重新运行 DubStudio 安装程序。',
  );
}
