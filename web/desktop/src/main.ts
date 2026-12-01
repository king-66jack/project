import { app, BrowserWindow, Menu, dialog, ipcMain, shell } from 'electron';
import { spawn, type ChildProcess } from 'node:child_process';
import { createHash, randomBytes } from 'node:crypto';
import { access, constants, mkdir, open, readFile, readdir, rename, rm, stat, statfs } from 'node:fs/promises';
import path from 'node:path';
import { DESKTOP_CHANNELS, REQUIRED_CHECK_IDS } from './protocol';
import type {
  CheckStatus,
  SetupCheckItem,
  SetupCheckReport,
  SetupChecksGate,
  SetupConsent,
  SetupDiskVolume,
  SetupInstallResult,
  SetupInstallState,
  SetupInstallStepState,
  SetupIssue,
  SetupPhase,
  SetupPlan,
  SetupProgress,
  SetupSnapshot,
  SetupStep,
  SetupWizardState,
  WizardStepId,
} from './protocol';
import {
  findDirectoryContainingData,
  readSettings,
  samePath,
  validateDataDirectory,
  writeSettings,
} from './settings';
import { SidecarError, SidecarManager } from './sidecar';
import {
  bundledPythonPath,
  defaultPaths,
  defaultRuntimeRoot,
  resolvePaths,
  resolveProjectRoot,
  runtimeEnvironmentPythonPath,
} from './runtime';
import type { PathsResolution, ProjectRootResolution, ResolvedPaths, ResolvePathsOptions } from './runtime';

interface ProjectAdapter {
  root: string;
  serverDirectory: string;
  mode: 'bundled' | 'override';
  resolution: ProjectRootResolution;
}

/* --------------------------------------------------------------- T-041 品牌 */

/** 用户可见品牌名，与 electron-builder.yml 的 productName 一致；目录名与窗口标题共用。 */
const PRODUCT_NAME = 'DubStudio';
/** 安装标识，与 electron-builder.yml 的 appId 一致；`studyhack:*` 通道等内部标识不随之改名。 */
const APP_ID = 'com.dubstudio.desktop';

/* --------------------------------------------------------------- T-034 常量 */

const CHECK_TIMEOUT_MS = 60_000;
const PLAN_TIMEOUT_MS = 30_000;
const INSTALL_LOG_TAIL = 14;
const ONBOARDING_FILE = 'onboarding.json';

/**
 * T-037 §1：可安装类自检项（第③步勾选同意后可修复）。其余一律非安装类，
 * 其 FAIL/UNKNOWN 阻断②→③。脚本报告缺 `installable` 字段时按本常量回退。
 */
const INSTALLABLE_CHECK_IDS = ['python_runtime', 'model_asr', 'model_tts'] as const;

const CHECK_GATE_LABELS = {
  install: '下一步 · 安装所需组件',
  plan: '下一步 · 安装计划',
  blocked: '按各项“处理”提示修复后重新检测；不提供跳过',
} as const;

const CHECK_LABELS: Record<string, string> = {
  python_runtime: 'Python 运行时与依赖',
  ffmpeg: 'FFmpeg 可执行文件',
  ffprobe: 'FFprobe 可执行文件',
  gpu: 'NVIDIA 显卡与驱动',
  vram: '显存容量',
  model_asr: 'ASR 与强制对齐模型',
  model_tts: 'TTS 模型与默认音色',
  ollama: 'Ollama 外部服务',
  disk: '数据目录磁盘空间',
};

interface OnboardingRecord {
  schema_version: 1;
  completed: boolean;
  completed_at: string;
  checks_digest: string;
}

interface SetupCliOutcome {
  code: number | null;
  stdout: string;
  stderr: string;
  timedOut: boolean;
}

interface InstallSession {
  runId: string;
  child: ChildProcess;
  stdoutBuffer: string;
  result: SetupInstallResult | null;
  cancelledByUser: boolean;
}

app.setName(PRODUCT_NAME);

/**
 * T-037 收尾修复 1：`app.getPath()` 在部分异常环境里会**同步抛错**，顶层裸调会让主进程
 * 直接崩出错误框。这里统一包一层：异常时回退 `<home>\.dubstudio` 作为 appData 根，
 * 保证 settingsPath / onboardingPath / appDataDirectory 等下游常量仍可用；错误只记录日志，
 * 并在 app ready 之后以 dialog 提示（不阻塞启动、不影响正常路径）。
 */
let startupPathIssue: string | null = null;

function fallbackHomeDirectory(): string {
  try {
    return app.getPath('home');
  } catch {
    return process.env.USERPROFILE || process.env.HOME || process.cwd();
  }
}

function safePath(name: 'appData' | 'home', fallback: () => string): string {
  try {
    return app.getPath(name);
  } catch (error) {
    const message = error instanceof Error ? error.message : String(error);
    startupPathIssue = startupPathIssue ? `${startupPathIssue}；${name}: ${message}` : `${name}: ${message}`;
    console.error(`DubStudio 无法解析 ${name} 路径，已回退：`, message);
    return fallback();
  }
}

const appDataDirectory = safePath('appData', () => path.join(fallbackHomeDirectory(), '.dubstudio'));

/**
 * T-041：userData 随品牌固定为 `<appData>\DubStudio`（Windows 即 %APPDATA%\DubStudio）；
 * 改名后旧版 `<appData>\studyHack` 下的 settings.json / onboarding.json 不再读取，属预期行为，
 * 不做迁移。设置失败也不让顶层抛错。
 */
const userDataDirectory = path.join(appDataDirectory, PRODUCT_NAME);
try {
  app.setPath('userData', userDataDirectory);
  console.log(`userData=${userDataDirectory}`);
} catch (error) {
  const message = error instanceof Error ? error.message : String(error);
  startupPathIssue = startupPathIssue ? `${startupPathIssue}；userData: ${message}` : `userData: ${message}`;
  console.error(`${PRODUCT_NAME} 无法设置 userData 目录：`, message);
}

app.setAppUserModelId(APP_ID);
Menu.setApplicationMenu(null);

if (!app.requestSingleInstanceLock()) app.exit(0);

const settingsPath = path.join(userDataDirectory, 'settings.json');
const onboardingPath = path.join(userDataDirectory, ONBOARDING_FILE);
const setupPath = path.join(__dirname, 'setup', 'index.html');
const watchdogPath = (() => {
  const filePath = path.join(__dirname, 'watchdog.js');
  const asarMarker = `${path.sep}app.asar${path.sep}`;
  return filePath.includes(asarMarker)
    ? filePath.replace(asarMarker, `${path.sep}app.asar.unpacked${path.sep}`)
    : filePath;
})();
const iconPath = path.join(__dirname, 'assets', 'icon.ico');
const installRoot = path.dirname(process.resourcesPath);
/** 默认数据目录 `<home>\DubStudio`（T-041 品牌统一；用户仍可在 ① 改到任意位置）。 */
const defaultDataDirectory = path.join(safePath('home', fallbackHomeDirectory), PRODUCT_NAME);

/** app ready 之后的延迟提示：只在 getPath 确实异常时出现，正常路径静默。 */
async function reportStartupPathIssue(): Promise<void> {
  if (!startupPathIssue) return;
  try {
    await dialog.showMessageBox({
      type: 'warning',
      title: 'DubStudio 目录回退',
      message: '无法读取系统目录位置，已回退到替代位置。',
      detail: `${startupPathIssue}\n\n当前用户数据目录：${userDataDirectory}`,
      buttons: ['知道了'],
      noLink: true,
    });
  } catch {
    // 提示失败不影响启动。
  }
}

let mainWindow: BrowserWindow | null = null;
let phase: SetupPhase = 'checking';
let dataDirectory = defaultDataDirectory;
let previousDataDirectory: string | null = null;
let legacyDataDirectory: string | null = null;
/** T-040：本次会话里被切走的数据目录（旧数据只读提示的候选之一）。 */
let abandonedDataDirectory: string | null = null;
/**
 * T-040：settings.json 里遗留的 `runtime_directory` 原值。任何模式都不消费它（解析只走
 * runtime.resolvePaths），只在写回 settings 时原样保留，避免“顺手删字段”造成用户设置变化。
 */
let preservedRuntimeDirectory: string | null = null;
let dataValidated = false;
let projectAdapter: ProjectAdapter | null = null;
let projectIssue: SetupIssue | null = null;
let startupIssue: SetupIssue | null = null;
let acknowledgementRequired = false;
let initializationPromise: Promise<void> | null = null;
let reopenPromise: Promise<void> | null = null;
let shutdownPromise: Promise<void> | null = null;
let quitting = false;
let exitCode = 0;

// 首次引导状态：main 是唯一事实来源，renderer 只按快照渲染。
let wizardStep: WizardStepId = 'data';
let onboardingRecord: OnboardingRecord | null = null;
let checkReport: SetupCheckReport | null = null;
let checkState: SetupWizardState['checks']['state'] = 'idle';
let checkError: SetupIssue | null = null;
let checkPromise: Promise<SetupCheckReport | null> | null = null;
let installPlan: SetupPlan | null = null;
let planState: SetupWizardState['plan']['state'] = 'idle';
let planError: SetupIssue | null = null;
let planDisk: SetupDiskVolume[] | null = null;
let planPromise: Promise<SetupPlan> | null = null;
let consent: SetupConsent | null = null;
let installSession: InstallSession | null = null;
let installState: SetupInstallState = {
  state: 'idle',
  runId: null,
  progress: null,
  steps: [],
  logTail: [],
  error: null,
  notice: null,
  result: null,
};
let publishTimer: NodeJS.Timeout | null = null;

/** ① 运行时目录行的“占用 / 所在盘剩余”缓存：异步刷新，快照只读缓存（不阻塞推送）。 */
let runtimeDiskInfo: { freeBytes: number; usedBytes: number | null } | null = null;

/** T-040：安装态“env 已忽略”只记一条日志，避免每次推送状态刷屏。 */
let ignoredRootEnvReported = false;

/** T-040 ①：旧数据只读提示（最多 3 条绝对路径）。 */
const LEGACY_NOTICE_LIMIT = 3;
const LEGACY_DATA_DIRECTORIES = ['models', 'jobs', 'voices'] as const;
let legacyDataPaths: string[] = [];

const sidecar = new SidecarManager((detail) => {
  if (quitting) return;
  exitCode = 1;
  void sidecar.shutdown()
    .catch((error: unknown) => {
      startupIssue = error instanceof SidecarError
        ? error.issue
        : { code: 'cleanup_failed', message: '本地服务崩溃后清理失败。', recovery: '请确认没有残留 sidecar 或 Runner 进程。' };
    })
    .finally(() => {
      phase = 'error';
      startupIssue = {
        code: 'sidecar_crashed',
        message: detail,
        recovery: '请重新启动应用。退出时会再次检查并清理进程树。',
      };
      publishState();
    });
});

function issue(code: string, message: string, recovery: string): SetupIssue {
  return { code, message, recovery };
}

function isSetupIssue(value: unknown): value is SetupIssue {
  if (!value || typeof value !== 'object') return false;
  const candidate = value as Partial<SetupIssue>;
  return typeof candidate.code === 'string'
    && typeof candidate.message === 'string'
    && typeof candidate.recovery === 'string';
}

/** Render an issue the way the setup page reads it: what happened, then what to do next. */
function issueText(value: SetupIssue): string {
  const message = value.message.trim();
  const recovery = value.recovery.trim();
  if (!message) return recovery;
  if (!recovery) return message;
  return /[。！？.!?]$/u.test(message) ? `${message}${recovery}` : `${message}。${recovery}`;
}

/**
 * ipcRenderer.invoke only forwards `error.message` across the process boundary, so a bare
 * SetupIssue object arrives as "[object Object]". Every rejection leaving ipcMain.handle is
 * normalized to an Error instance here; the machine-readable `code` stays off the user copy.
 */
function toIpcError(error: unknown): Error {
  if (error instanceof SidecarError) return Object.assign(new Error(issueText(error.issue)), { code: error.issue.code });
  if (isSetupIssue(error)) return Object.assign(new Error(issueText(error)), { code: error.code });
  if (error instanceof Error) return error;
  return Object.assign(new Error('操作未完成，请重试。'), { code: 'unknown_error' });
}

function handle<Args extends unknown[], Result>(
  channel: string,
  listener: (...args: Args) => Result,
): void {
  ipcMain.handle(channel, async (_event, ...args: unknown[]) => {
    try {
      return await listener(...(args as Args));
    } catch (error) {
      throw toIpcError(error);
    }
  });
}

/* ------------------------------------------------ 完成标记 onboarding.json */

function requiredChecksDigest(): string {
  return createHash('sha256').update([...REQUIRED_CHECK_IDS].sort().join('\n')).digest('hex');
}

async function readOnboarding(): Promise<OnboardingRecord | null> {
  try {
    const parsed = JSON.parse(await readFile(onboardingPath, 'utf8')) as Partial<OnboardingRecord>;
    if (
      parsed.schema_version !== 1
      || parsed.completed !== true
      || typeof parsed.completed_at !== 'string'
      || typeof parsed.checks_digest !== 'string'
    ) {
      return null;
    }
    return {
      schema_version: 1,
      completed: true,
      completed_at: parsed.completed_at,
      checks_digest: parsed.checks_digest,
    };
  } catch {
    // 缺失或损坏一律按未完成处理。
    return null;
  }
}

function onboardingSatisfied(): boolean {
  return onboardingRecord?.completed === true && onboardingRecord.checks_digest === requiredChecksDigest();
}

async function writeOnboarding(): Promise<OnboardingRecord> {
  const record: OnboardingRecord = {
    schema_version: 1,
    completed: true,
    completed_at: new Date().toISOString(),
    checks_digest: requiredChecksDigest(),
  };
  const temporaryPath = `${onboardingPath}.${process.pid}.${randomBytes(6).toString('hex')}.tmp`;
  try {
    await mkdir(path.dirname(onboardingPath), { recursive: true });
    const fileHandle = await open(temporaryPath, 'wx', 0o600);
    try {
      await fileHandle.writeFile(JSON.stringify(record, null, 2), 'utf8');
      await fileHandle.sync();
    } finally {
      await fileHandle.close();
    }
    await rename(temporaryPath, onboardingPath);
  } catch (error) {
    await rm(temporaryPath, { force: true }).catch(() => undefined);
    throw issue(
      'onboarding_write_failed',
      `无法写入首次引导完成标记：${onboardingPath}`,
      `确认当前用户对 %APPDATA%\\${PRODUCT_NAME} 有写权限后重试。${(error as Error).message}`,
    );
  }
  onboardingRecord = record;
  return record;
}

/* ---------------------------------------------------- 自检 / 计划 / 安装调用 */

/**
 * T-040：运行时/模型根的唯一解析真源在 `runtime.resolvePaths`。这里只负责把主进程才知道的
 * 事实（`app.isPackaged`、exe 所在目录、appData、开发态项目根）喂进去，不拼任何根路径。
 */
function executableDirectory(): string {
  try {
    return path.dirname(app.getPath('exe'));
  } catch {
    // 极端环境下 getPath 会抛错：退回 cwd，至少让安装态根仍指向某个绝对目录。
    return process.cwd();
  }
}

function pathOptions(): Omit<ResolvePathsOptions, 'env'> {
  return {
    isPackaged: app.isPackaged,
    exeDir: executableDirectory(),
    appDataDir: appDataDirectory,
    repoRoot: projectAdapter?.root ?? process.env.STUDYHACK_PROJECT_ROOT?.trim(),
  };
}

function pathsResolution(): PathsResolution {
  return resolvePaths({ ...pathOptions(), env: process.env });
}

/** 安装态忽略 env 必须可见（T-040 实现要点 2）：只记一次，且带最终两个根。 */
function reportIgnoredRootEnv(paths: ResolvedPaths): void {
  if (paths.ignoredEnv.length === 0 || ignoredRootEnvReported) return;
  ignoredRootEnvReported = true;
  console.log(
    `[runtime] 安装态固定运行时/模型根，已忽略 ${paths.ignoredEnv.join('、')}：`
    + `runtime=${paths.runtimeRoot} models=${paths.modelsRoot}`,
  );
}

/** 计划/安装/sidecar 链路：根配置非法（相对路径 env）时明确失败，不静默退回默认目录。 */
function requirePaths(): ResolvedPaths {
  const resolved = pathsResolution();
  if (!resolved.ok) throw issue(resolved.issue.code, resolved.issue.message, resolved.issue.recovery);
  reportIgnoredRootEnv(resolved.value);
  return resolved.value;
}

/** 快照只做展示：配置非法时退回 runtime.ts 的缺省根，避免推送状态时抛错（失败在计划环节报出）。 */
function displayPaths(): ResolvedPaths {
  const resolved = pathsResolution();
  if (resolved.ok) {
    reportIgnoredRootEnv(resolved.value);
    return resolved.value;
  }
  return defaultPaths(pathOptions());
}

function displayRuntimeRoot(): string {
  return displayPaths().runtimeRoot;
}

/** 目录占用（递归，超时/超量返回 null）：只用于 ① 展示，不参与任何判定。 */
async function measureDirectory(directory: string, budgetMs = 1_200, maxEntries = 20_000): Promise<number | null> {
  const deadline = Date.now() + budgetMs;
  let total = 0;
  let seen = 0;
  const walk = async (target: string): Promise<boolean> => {
    if (Date.now() > deadline || seen > maxEntries) return false;
    let entries;
    try {
      entries = await readdir(target, { withFileTypes: true });
    } catch {
      return true;
    }
    for (const entry of entries) {
      seen += 1;
      if (seen > maxEntries || Date.now() > deadline) return false;
      const child = path.join(target, entry.name);
      if (entry.isDirectory()) {
        if (!(await walk(child))) return false;
      } else {
        try {
          total += Number((await stat(child)).size);
        } catch {
          // Unreadable entries count as zero.
        }
      }
    }
    return true;
  };
  const complete = await walk(directory);
  return complete ? total : null;
}

async function refreshRuntimeDiskInfo(): Promise<void> {
  const root = displayRuntimeRoot();
  let freeBytes = -1;
  try {
    const drive = path.parse(path.resolve(root)).root || root;
    const stats = await statfs(drive);
    freeBytes = Number(stats.bavail) * Number(stats.bsize);
  } catch {
    freeBytes = -1;
  }
  const usedBytes = await measureDirectory(root).catch(() => null);
  runtimeDiskInfo = { freeBytes, usedBytes };
  publishState();
}

async function directoryExists(target: string): Promise<boolean> {
  try {
    return (await stat(target)).isDirectory();
  } catch {
    return false;
  }
}

/**
 * T-040 ① 旧数据只读提示：只探测固定候选目录是否存在，不算体积、不递归扫描。
 *   - 旧 `%APPDATA%\studyHack\runtime`（当前正在使用的根不算“旧数据”）；
 *   - 旧数据目录（T-041 前的默认 `<home>\studyHack`、以及本次会话切走前的旧目录）下的
 *     `models/`、`jobs/`、`voices/`。
 * 只读列出，最多 3 条；不删除、不迁移、不接管。
 */
async function refreshLegacyDataPaths(): Promise<void> {
  const found: string[] = [];
  const paths = pathsResolution();
  const legacyRuntime = defaultRuntimeRoot(appDataDirectory);
  const runtimeInUse = paths.ok && samePath(paths.value.runtimeRoot, legacyRuntime);
  if (!runtimeInUse && (await directoryExists(legacyRuntime))) found.push(legacyRuntime);

  const dataRoots = [
    path.join(safePath('home', fallbackHomeDirectory), 'studyHack'),
    previousDataDirectory,
    abandonedDataDirectory,
  ];
  for (const root of dataRoots) {
    if (!root || samePath(root, dataDirectory)) continue;
    for (const name of LEGACY_DATA_DIRECTORIES) {
      if (found.length >= LEGACY_NOTICE_LIMIT) break;
      const candidate = path.join(root, name);
      if (found.some((entry) => samePath(entry, candidate))) continue;
      if (await directoryExists(candidate)) found.push(candidate);
    }
  }
  legacyDataPaths = found.slice(0, LEGACY_NOTICE_LIMIT);
  publishState();
}

async function isExecutable(target: string): Promise<boolean> {
  try {
    await access(target, constants.R_OK | constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

interface SetupInterpreter {
  python: string;
  serverDirectory: string;
}

/**
 * 自检/计划/安装一律由内置 python（安装版）或开发者 venv（源码树覆盖）执行。
 * 找不到解释器时明确失败，不用别的解释器顶替。
 */
async function setupInterpreter(): Promise<SetupInterpreter> {
  if (!projectAdapter) {
    throw issue('project_missing', '尚未确定后端源码位置，无法运行环境自检。', '重新启动应用；若安装包不完整，请重新运行 DubStudio 安装程序。');
  }
  const { resolution, serverDirectory } = projectAdapter;
  if (resolution.mode === 'override') return { python: resolution.pythonPath, serverDirectory };
  const bundled = bundledPythonPath(process.resourcesPath);
  if (await isExecutable(bundled)) return { python: bundled, serverDirectory };
  const managed = runtimeEnvironmentPythonPath(requirePaths().runtimeRoot);
  if (await isExecutable(managed)) return { python: managed, serverDirectory };
  throw issue(
    'python_missing',
    '安装包内缺少内置 Python 运行时。',
    '安装包不完整，请重新运行 DubStudio 安装程序。',
  );
}

/**
 * 自检专用的解释器选择：`python_runtime` 检查的是“真正会跑 sidecar 的那个解释器”，
 * 即运行时环境里的 `<runtimeRoot>\server\Scripts\python.exe`（server/desktop_check.py
 * 用 sys.executable 探测依赖）。内置瘦 Python 只是安装器，不能代表运行时装了什么。
 * 安装计划/执行仍由 setupInterpreter() 决定，不受此处影响；dev override 保持原样。
 */
async function preferredCheckInterpreter(base: SetupInterpreter): Promise<SetupInterpreter> {
  if (!projectAdapter || projectAdapter.resolution.mode === 'override') return base;
  let managed: string;
  try {
    managed = runtimeEnvironmentPythonPath(requirePaths().runtimeRoot);
  } catch {
    return base;
  }
  if (managed === base.python) return base;
  if (await isExecutable(managed)) return { python: managed, serverDirectory: base.serverDirectory };
  return base;
}

function runSetupCli(interpreter: SetupInterpreter, args: string[], timeout: number): Promise<SetupCliOutcome> {
  return new Promise((resolve, reject) => {
    let child: ChildProcess;
    try {
      child = spawn(interpreter.python, args, {
        cwd: interpreter.serverDirectory,
        windowsHide: true,
        env: {
          ...process.env,
          PYTHONIOENCODING: 'utf-8',
          PYTHONDONTWRITEBYTECODE: '1',
          PYTHONNOUSERSITE: '1',
        },
        stdio: ['ignore', 'pipe', 'pipe'],
      });
    } catch (error) {
      reject(issue('setup_spawn_failed', `无法启动环境自检脚本：${(error as Error).message}`, '请确认安装目录完整后重试。'));
      return;
    }
    let stdout = '';
    let stderr = '';
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      child.kill();
      resolve({ code: null, stdout, stderr, timedOut: true });
    }, timeout);
    child.stdout?.on('data', (chunk: Buffer) => {
      stdout = `${stdout}${chunk.toString('utf8')}`.slice(-200_000);
    });
    child.stderr?.on('data', (chunk: Buffer) => {
      stderr = `${stderr}${chunk.toString('utf8')}`.slice(-20_000);
    });
    child.once('error', (error) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      reject(issue('setup_spawn_failed', `无法启动环境自检脚本：${error.message}`, '请确认安装目录完整后重试。'));
    });
    child.once('close', (code) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      resolve({ code, stdout, stderr, timedOut: false });
    });
  });
}

/**
 * T-040 冻结契约 2：自检/计划/安装 argv 始终显式传 `--runtime-root` 与 `--models-dir`。
 * 服务端 `-m desktop` 的 CLI 由后端维护（不在本卡写边界），尚未转发 `--models-dir` 时
 * argparse 会以 “unrecognized arguments” 退出 2：此时降级一次、记一条警告，其余参数与
 * 判定完全不变；后端补齐转发后无需改本文件。
 */
let modelsArgumentUnsupported = false;

function withoutModelsArgument(args: string[]): string[] {
  const filtered: string[] = [];
  for (let index = 0; index < args.length; index += 1) {
    if (args[index] === '--models-dir') {
      if (index + 1 < args.length) index += 1;
      continue;
    }
    filtered.push(args[index]);
  }
  return filtered;
}

/** 自检/计划/安装共用的唯一降级判据：argparse 明确拒绝 `--models-dir`。 */
function modelsArgumentRejection(code: number | null, stderr: string): boolean {
  return code === 2
    && /unrecognized arguments/i.test(stderr)
    && stderr.includes('--models-dir');
}

/** 降级只生效一次：此后 pathArguments 不再追加 `--models-dir`，warning 也只留一条。 */
function markModelsArgumentUnsupported(): void {
  if (modelsArgumentUnsupported) return;
  modelsArgumentUnsupported = true;
  console.warn('[runtime] 服务端 CLI 未转发 --models-dir，本次按服务端默认模型根执行；sidecar 仍按解析值注入 STUDYHACK_MODELS_DIR。');
}

async function runSetupCliCompat(
  interpreter: SetupInterpreter,
  args: string[],
  timeout: number,
): Promise<SetupCliOutcome> {
  const outcome = await runSetupCli(interpreter, args, timeout);
  if (modelsArgumentUnsupported || !modelsArgumentRejection(outcome.code, outcome.stderr)) return outcome;
  markModelsArgumentUnsupported();
  return runSetupCli(interpreter, withoutModelsArgument(args), timeout);
}

/** 计划/安装/自检共用的根参数：两个值都只来自 resolvePaths。 */
function pathArguments(paths: ResolvedPaths): string[] {
  if (modelsArgumentUnsupported) return ['--runtime-root', paths.runtimeRoot];
  return ['--runtime-root', paths.runtimeRoot, '--models-dir', paths.modelsRoot];
}

function parseJsonPayload(source: string): unknown {
  const trimmed = source.trim();
  if (!trimmed) return null;
  try {
    return JSON.parse(trimmed);
  } catch {
    // Fall through to the per-line scan: install progress and results are JSONL.
  }
  const lines = trimmed.split(/\r?\n/).filter((line) => line.trim().length > 0);
  for (let index = lines.length - 1; index >= 0; index -= 1) {
    try {
      return JSON.parse(lines[index]);
    } catch {
      // Keep scanning upwards.
    }
  }
  return null;
}

function textTail(value: string, limit = 300): string {
  const text = value.replace(/\s+/gu, ' ').trim();
  return text.length > limit ? `…${text.slice(-limit)}` : text;
}

const CHECK_STATUSES = new Set(['PASS', 'WARN', 'FAIL', 'UNKNOWN']);

function isCheckReport(value: unknown): value is SetupCheckReport {
  if (!value || typeof value !== 'object') return false;
  const candidate = value as Partial<SetupCheckReport>;
  return typeof candidate.ok === 'boolean'
    && Array.isArray(candidate.items)
    && candidate.items.every((item) => {
      const entry = item as Partial<SetupCheckItem>;
      return typeof entry?.id === 'string'
        && typeof entry?.status === 'string'
        && CHECK_STATUSES.has(entry.status);
    });
}

/** 自检脚本异常或超时按 UNKNOWN 呈现，绝不静默放行（T-034 冻结契约 10）。 */
function unknownReport(detail: string, recovery: string): SetupCheckReport {
  const items: SetupCheckItem[] = [
    ...REQUIRED_CHECK_IDS.map((id) => ({
      id: id as string,
      label: CHECK_LABELS[id] ?? id,
      status: 'UNKNOWN' as CheckStatus,
      required: true,
      detail,
      recovery,
    })),
    {
      id: 'ollama',
      label: CHECK_LABELS.ollama,
      status: 'UNKNOWN' as CheckStatus,
      required: false,
      detail,
      recovery,
    },
  ];
  return {
    schema_version: 1,
    generated_at: new Date().toISOString(),
    ok: false,
    items,
  };
}

/** 分类真源：脚本给了 `installable` 就用它，没给则回退常量（T-037 §1）。 */
function isInstallableItem(item: SetupCheckItem): boolean {
  if (typeof item.installable === 'boolean') return item.installable;
  return (INSTALLABLE_CHECK_IDS as readonly string[]).includes(item.id);
}

/**
 * ②→③ 放行判定（唯一一处）：可安装类 FAIL 不阻断，非安装类 FAIL 与任何 UNKNOWN 阻断，
 * WARN 永不阻断。`ok` 定义不变——本函数只决定“能否进第③步”，不把 FAIL 变成 PASS。
 */
function checksGate(
  report: SetupCheckReport | null,
  state: SetupWizardState['checks']['state'],
): SetupChecksGate {
  const items = report ? report.items : [];
  const failing = items.filter((item) => item.required && item.status === 'FAIL');
  const installableFail = failing.filter((item) => isInstallableItem(item)).map((item) => item.id);
  const nonInstallableFail = failing.filter((item) => !isInstallableItem(item)).map((item) => item.id);
  const unknown = items
    .filter((item) => item.required && item.status === 'UNKNOWN')
    .map((item) => item.id);
  const canAdvanceToInstall = !!report
    && state !== 'running'
    && nonInstallableFail.length === 0
    && unknown.length === 0;
  const nextLabel = !canAdvanceToInstall
    ? CHECK_GATE_LABELS.blocked
    : installableFail.length > 0
      ? CHECK_GATE_LABELS.install
      : CHECK_GATE_LABELS.plan;
  return { installableFail, nonInstallableFail, unknown, canAdvanceToInstall, nextLabel };
}

async function collectChecks(): Promise<SetupCheckReport | null> {
  if (checkPromise) return checkPromise;
  const run = (async (): Promise<SetupCheckReport | null> => {
    checkState = 'running';
    checkError = null;
    publishState();
    try {
      const base = await setupInterpreter();
      const paths = requirePaths();
      const checkArgs = [
        '-m', 'desktop', '--check-json', '--data-dir', dataDirectory, ...pathArguments(paths),
      ];
      const preferred = await preferredCheckInterpreter(base);
      let fallbackNote = '';
      let outcome: SetupCliOutcome;
      try {
        outcome = await runSetupCliCompat(preferred, checkArgs, CHECK_TIMEOUT_MS);
      } catch (error) {
        if (preferred.python === base.python) throw error;
        fallbackNote = '（运行时环境的 Python 无法启动，已回退内置 Python 自检）';
        outcome = await runSetupCliCompat(base, checkArgs, CHECK_TIMEOUT_MS);
      }
      let payload = parseJsonPayload(outcome.stdout);
      if (!isCheckReport(payload) && preferred.python !== base.python) {
        fallbackNote = '（运行时环境的 Python 未返回报告，已回退内置 Python 自检）';
        outcome = await runSetupCliCompat(base, checkArgs, CHECK_TIMEOUT_MS);
        payload = parseJsonPayload(outcome.stdout);
      }
      if (isCheckReport(payload)) {
        checkReport = payload;
        checkState = 'done';
        return checkReport;
      }
      const reason = outcome.timedOut
        ? '环境自检超过 60 秒未返回。'
        : `环境自检脚本未返回可读报告（退出码 ${outcome.code ?? 'null'}）。`;
      const detail = `${reason}${fallbackNote}${outcome.stderr.trim() ? ` 输出：${textTail(outcome.stderr)}` : ''}`;
      checkError = issue(
        'self_check_failed',
        detail,
        '点击“重新检测”；若持续失败，请重新运行 DubStudio 安装程序后重试。',
      );
      checkReport = unknownReport(detail, checkError.recovery);
      checkState = 'error';
      return checkReport;
    } catch (error) {
      const failure = isSetupIssue(error)
        ? error
        : issue('self_check_failed', `环境自检未能运行：${(error as Error).message}`, '点击“重新检测”；若持续失败，请重新安装 DubStudio。');
      checkError = failure;
      checkReport = unknownReport(failure.message, failure.recovery);
      checkState = 'error';
      return checkReport;
    } finally {
      publishState();
    }
  })();
  checkPromise = run;
  void run.finally(() => {
    if (checkPromise === run) checkPromise = null;
  });
  return run;
}

function isPlan(value: unknown): value is SetupPlan {
  if (!value || typeof value !== 'object') return false;
  const candidate = value as Partial<SetupPlan>;
  return typeof candidate.plan_id === 'string'
    && candidate.plan_id.length > 0
    && Array.isArray(candidate.steps);
}

/**
 * 计划体积按卷汇总，只用于展示“需要/可用”；脚本内预检仍是唯一判据。
 * T-040 冻结契约 4：按 `writes` 分卷——`runtime_root`/`models_root` 计入安装目录卷，
 * `data_directory` 单独统计；不再用数据目录代表模型卷。
 */
async function summarizeDisk(plan: SetupPlan): Promise<SetupDiskVolume[]> {
  const volumes = new Map<string, { roles: string[]; requiredBytes: number }>();
  const add = (root: string, role: string, bytes: number): void => {
    const drive = path.parse(path.resolve(root)).root || root;
    const key = process.platform === 'win32' ? drive.toLowerCase() : drive;
    const current = volumes.get(key);
    if (current) {
      if (!current.roles.includes(role)) current.roles.push(role);
      current.requiredBytes += bytes;
    } else {
      volumes.set(key, { roles: [role], requiredBytes: bytes });
    }
  };
  const installLabel = '安装目录（runtime/models）';
  for (const step of plan.steps) {
    const bytes = typeof step.estimated_bytes === 'number' ? step.estimated_bytes : 0;
    if (step.writes === 'runtime_root') add(plan.runtime_root, installLabel, bytes);
    else if (step.writes === 'models_root') add(plan.models_root ?? plan.data_directory, installLabel, bytes);
    else add(plan.data_directory, '数据目录', bytes);
  }
  const summary: SetupDiskVolume[] = [];
  for (const [drive, entry] of volumes) {
    let freeBytes = -1;
    try {
      const stats = await statfs(drive);
      freeBytes = Number(stats.bavail) * Number(stats.bsize);
    } catch {
      freeBytes = -1;
    }
    summary.push({
      label: `${entry.roles.join(' + ')}（${drive}）`,
      path: drive,
      requiredBytes: entry.requiredBytes,
      freeBytes,
      sufficient: freeBytes < 0 ? false : freeBytes >= entry.requiredBytes,
    });
  }
  return summary;
}

async function loadPlan(): Promise<SetupPlan> {
  if (planPromise) return planPromise;
  const run = (async (): Promise<SetupPlan> => {
    planState = 'loading';
    planError = null;
    consent = null;
    // ③“重试安装”：把上一次的安装结果清回 idle，让计划块重新接管本屏（安装中不动）。
    if (installState.state !== 'running') {
      installState = {
        state: 'idle',
        runId: null,
        progress: null,
        steps: [],
        logTail: [],
        error: null,
        notice: null,
        result: null,
      };
    }
    publishState();
    try {
      const interpreter = await setupInterpreter();
      const expectedPaths = requirePaths();
      const outcome = await runSetupCliCompat(
        interpreter,
        [
          '-m', 'desktop', '--plan-json', '--data-dir', dataDirectory,
          ...pathArguments(expectedPaths),
          '--python', interpreter.python,
        ],
        PLAN_TIMEOUT_MS,
      );
      const payload = parseJsonPayload(outcome.stdout);
      if (!isPlan(payload)) {
        throw issue(
          'plan_failed',
          `安装计划未能生成（退出码 ${outcome.code ?? 'null'}）。${outcome.stderr.trim() ? ` 输出：${textTail(outcome.stderr)}` : ''}`,
          '点击“重新读取计划”；若持续失败，请重新运行 DubStudio 安装程序。',
        );
      }
      // T-037 §8 / T-040 实现要点 4：计划的根必须等于唯一解析结果，否则拒绝该计划（避免根与 plan_id 错配）。
      if (typeof payload.runtime_root !== 'string' || !samePath(payload.runtime_root, expectedPaths.runtimeRoot)) {
        throw issue(
          'plan_runtime_mismatch',
          `安装计划的运行时目录与当前设置不一致：${typeof payload.runtime_root === 'string' ? payload.runtime_root : '未提供'}`,
          `当前解析结果为 ${expectedPaths.runtimeRoot}。点击“重新读取计划”；若仍不一致，请检查 STUDYHACK_RUNTIME_ROOT 是否被安装态固定根覆盖。`,
        );
      }
      /*
       * 模型根同样必须等于解析值。服务端尚未转发 `--models-dir` 时计划只能给出它自己的
       * 缺省模型根：那种情况下只记录、不阻断（③ 分卷按计划实际值统计），不谎称它等于
       * 安装目录的 models。
       */
      const planModels = typeof payload.models_root === 'string' ? payload.models_root : null;
      if (planModels !== null && !samePath(planModels, expectedPaths.modelsRoot)) {
        if (!modelsArgumentUnsupported) {
          throw issue(
            'plan_models_mismatch',
            `安装计划的模型目录与当前设置不一致：${planModels}`,
            `当前解析结果为 ${expectedPaths.modelsRoot}。点击“重新读取计划”；若仍不一致，请检查 STUDYHACK_MODELS_DIR 是否被安装态固定根覆盖。`,
          );
        }
        console.warn('[runtime] 服务端未转发 --models-dir，计划的 models_root 与解析值不同：', planModels);
      }
      installPlan = payload;
      planDisk = await summarizeDisk(payload);
      planState = 'ready';
      return payload;
    } catch (error) {
      const failure = isSetupIssue(error)
        ? error
        : issue('plan_failed', `安装计划未能生成：${(error as Error).message}`, '点击“重新读取计划”后重试。');
      planError = failure;
      planState = 'error';
      installPlan = null;
      planDisk = null;
      throw failure;
    } finally {
      publishState();
    }
  })();
  planPromise = run;
  void run.catch(() => undefined).finally(() => {
    if (planPromise === run) planPromise = null;
  });
  return run;
}

/* ------------------------------------------------------------- 安装执行流 */

function installRecovery(code: string, logPath?: string): string {
  const logHint = logPath ? `完整日志：${logPath}` : `安装日志在 ${path.join(displayRuntimeRoot(), 'logs')}。`;
  switch (code) {
    case 'disk_insufficient':
      return `释放磁盘空间或把数据目录切换到空间更大的盘，然后重新检测并重试。${logHint}`;
    case 'python_missing':
      return '安装包不完整：请重新运行 DubStudio 安装程序后再试。';
    case 'network_error':
    case 'download_failed':
    case 'hf_download_failed':
    case 'pip_failed':
      return `检查网络或代理设置后重试；已完成的步骤会自动跳过，不会重复下载。${logHint}`;
    default:
      return `按日志定位原因后重试；已完成的步骤会自动跳过。${logHint}`;
  }
}

function publishStateSoon(): void {
  if (publishTimer) return;
  publishTimer = setTimeout(() => {
    publishTimer = null;
    publishState();
  }, 150);
}

function sendProgress(progress: SetupProgress): void {
  if (!mainWindow || mainWindow.isDestroyed() || mainWindow.webContents.isLoading()) return;
  mainWindow.webContents.send(DESKTOP_CHANNELS.progress, progress);
}

function appendInstallLog(line: string): void {
  const text = line.trim();
  if (!text) return;
  installState = { ...installState, logTail: [...installState.logTail, text].slice(-INSTALL_LOG_TAIL) };
}

function mergeInstallStep(steps: SetupInstallStepState[], progress: SetupProgress): SetupInstallStepState[] {
  const next = steps.slice();
  let matched = false;
  for (let index = 0; index < next.length; index += 1) {
    if (next[index].step_id !== progress.step_id) continue;
    matched = true;
    next[index] = {
      ...next[index],
      percent: progress.percent,
      phase: progress.phase,
      message: progress.message,
    };
  }
  if (!matched) {
    next.push({
      step_id: progress.step_id,
      title: progress.step_id,
      percent: progress.percent,
      phase: progress.phase,
      message: progress.message,
    });
  }
  return next;
}

function initialInstallSteps(plan: SetupPlan | null): SetupInstallStepState[] {
  if (!plan) return [];
  return plan.steps.map((step) => ({
    step_id: step.step_id,
    title: step.title,
    percent: 0,
    phase: 'pending' as const,
    message: '',
  }));
}

/**
 * 脚本自己的 run_id 不外泄：主进程统一改写为本次 run_id，payload 其余字段保持原样。
 */
function applyInstallProgress(session: InstallSession, incoming: Partial<SetupProgress>): void {
  const phaseValue = incoming.phase;
  const progress: SetupProgress = {
    run_id: session.runId,
    step_id: typeof incoming.step_id === 'string' ? incoming.step_id : 'unknown',
    step_index: Number.isFinite(Number(incoming.step_index)) ? Number(incoming.step_index) : 1,
    step_total: Number.isFinite(Number(incoming.step_total)) ? Number(incoming.step_total) : 1,
    phase: phaseValue === 'start' || phaseValue === 'done' || phaseValue === 'error' ? phaseValue : 'progress',
    percent: Number.isFinite(Number(incoming.percent)) ? Number(incoming.percent) : 0,
    message: typeof incoming.message === 'string' ? incoming.message : '',
  };
  installState = {
    ...installState,
    progress,
    steps: mergeInstallStep(installState.steps, progress),
  };
  appendInstallLog(`${progress.step_index}/${progress.step_total} ${progress.message || progress.step_id}`);
  sendProgress(progress);
  publishStateSoon();
}

function handleInstallLine(session: InstallSession, line: string): void {
  const trimmed = line.trim();
  if (!trimmed) return;
  const payload = parseJsonPayload(trimmed);
  const record = payload && typeof payload === 'object' ? (payload as Record<string, unknown>) : null;
  if (record && typeof record.event === 'string') {
    if (record.event === 'progress' && record.payload && typeof record.payload === 'object') {
      applyInstallProgress(session, record.payload as Partial<SetupProgress>);
      return;
    }
    if (record.event === 'log' && record.payload && typeof record.payload === 'object') {
      const detail = record.payload as Record<string, unknown>;
      const kind = typeof detail.kind === 'string' ? detail.kind : 'log';
      const stepId = typeof detail.step_id === 'string' ? detail.step_id : '';
      appendInstallLog(`${stepId ? `${stepId} · ` : ''}${kind}`);
      publishStateSoon();
      return;
    }
    if (record.event === 'result' && record.payload && typeof record.payload === 'object') {
      session.result = record.payload as SetupInstallResult;
      return;
    }
  }
  appendInstallLog(trimmed);
  publishStateSoon();
}

async function finishInstall(session: InstallSession, exitCodeValue: number | null): Promise<void> {
  if (installSession !== session) return;
  installSession = null;
  const fallback: SetupInstallResult = session.cancelledByUser
    ? { status: 'cancelled' }
    : {
      status: 'failed',
      code: 'install_no_result',
      message: `安装脚本未返回结果（退出码 ${exitCodeValue ?? 'null'}）。`,
      retryable: true,
    };
  const result = session.result ?? fallback;
  if (session.cancelledByUser || result.status === 'cancelled') {
    installState = {
      ...installState,
      state: 'cancelled',
      result,
      error: null,
      notice: '安装已取消，未写入完成标记。重新开始时已完成的步骤会自动跳过。',
    };
    publishState();
    return;
  }
  if (result.status !== 'succeeded') {
    const code = result.code ?? 'install_failed';
    installState = {
      ...installState,
      state: 'failed',
      result,
      notice: null,
      error: issue(code, result.message ?? '安装未完成。', installRecovery(code, result.log_path)),
    };
    publishState();
    return;
  }
  const report = await collectChecks();
  if (report && report.ok) {
    try {
      await writeOnboarding();
      wizardStep = 'complete';
      installState = { ...installState, state: 'succeeded', result, error: null, notice: null };
    } catch (error) {
      const failure = isSetupIssue(error)
        ? error
        : issue('onboarding_write_failed', `无法写入完成标记：${(error as Error).message}`, `确认 %APPDATA%\\${PRODUCT_NAME} 可写后重试。`);
      installState = { ...installState, state: 'failed', result, notice: null, error: failure };
    }
  } else {
    // T-037 §2：安装成功但仍有未通过项 → 留在第③步（不写完成标记、不启动 sidecar、无跳过入口）。
    wizardStep = 'install';
    // 收尾修复 3：剩余项一律取 checksGate 的分类结果（可安装 / 非安装 / UNKNOWN），
    // 报告缺失（null）时三组为空 → 回退通用文案，不再出现“未知项”。
    const gate = checksGate(report, 'done');
    const labelOf = (id: string): string => report?.items.find((item) => item.id === id)?.label
      ?? CHECK_LABELS[id]
      ?? id;
    const remaining = [...gate.installableFail, ...gate.nonInstallableFail, ...gate.unknown]
      .map(labelOf)
      .join('、');
    installState = {
      ...installState,
      state: 'succeeded',
      result,
      error: null,
      notice: `依赖与模型已安装，但仍有未通过项：${remaining || '请完成上方标红项'}。重新检测已在安装结束后自动执行；按下方主按钮处理后再次安装或返回第②步。`,
    };
  }
  void refreshRuntimeDiskInfo();
  publishState();
}

/** 安装子进程的 env 与自检一致；argv 中的路径只来自 pathArguments，不在此处拼接。 */
function spawnInstallChild(interpreter: SetupInterpreter, args: string[]): ChildProcess {
  try {
    return spawn(interpreter.python, args, {
      cwd: interpreter.serverDirectory,
      windowsHide: true,
      env: {
        ...process.env,
        PYTHONIOENCODING: 'utf-8',
        PYTHONDONTWRITEBYTECODE: '1',
        PYTHONNOUSERSITE: '1',
      },
      stdio: ['ignore', 'pipe', 'pipe'],
    });
  } catch (error) {
    throw issue('install_spawn_failed', `无法启动安装进程：${(error as Error).message}`, '请确认安装目录完整后重试。');
  }
}

/**
 * 流式安装使用与 runSetupCliCompat 相同的降级策略：首次一定带 `--models-dir`；
 * 只有在动手之前就被 argparse 拒绝（退出码 2、“unrecognized arguments”，且本次
 * 尝试没有输出任何安装事件）时才去掉该参数重试一次，并只留一条 warning。
 * 重试不会重复执行任何安装步骤，状态机、checksGate 与 ok 定义都不受影响。
 */
function attachInstallAttempt(
  session: InstallSession,
  interpreter: SetupInterpreter,
  args: string[],
  child: ChildProcess,
): void {
  let stderrTail = '';
  let emitted = false;
  child.stdout?.setEncoding('utf8');
  child.stdout?.on('data', (chunk: string) => {
    if (chunk.length > 0) emitted = true;
    session.stdoutBuffer += chunk;
    const lines = session.stdoutBuffer.split(/\r?\n/);
    session.stdoutBuffer = lines.pop() ?? '';
    for (const line of lines) handleInstallLine(session, line);
  });
  child.stderr?.on('data', (chunk: Buffer) => {
    const text = chunk.toString('utf8');
    stderrTail = `${stderrTail}${text}`.slice(-20_000);
    for (const line of text.split(/\r?\n/)) {
      if (line.trim()) appendInstallLog(line);
    }
    publishStateSoon();
  });
  child.once('error', (error) => {
    session.result = { status: 'failed', code: 'install_spawn_failed', message: `无法启动安装进程：${error.message}` };
    void finishInstall(session, null);
  });
  child.once('close', (code) => {
    const rejectedBeforeStart = installSession === session
      && !session.cancelledByUser
      && session.result === null
      && !emitted
      && !modelsArgumentUnsupported
      && modelsArgumentRejection(code, stderrTail);
    if (!rejectedBeforeStart) {
      void finishInstall(session, code);
      return;
    }
    markModelsArgumentUnsupported();
    appendInstallLog('服务端未识别 --models-dir，已按同一计划去掉该参数重试安装。');
    const retryArgs = withoutModelsArgument(args);
    let next: ChildProcess;
    try {
      next = spawnInstallChild(interpreter, retryArgs);
    } catch (error) {
      session.result = { status: 'failed', code: 'install_spawn_failed', message: `无法启动安装进程：${(error as Error).message}` };
      void finishInstall(session, null);
      return;
    }
    session.child = next;
    attachInstallAttempt(session, interpreter, retryArgs, next);
    publishStateSoon();
  });
}

async function startInstall(planId: string): Promise<{ run_id: string }> {
  if (installSession) {
    throw issue('install_running', '安装正在进行中。', '等待当前安装结束，或先取消后再重试。');
  }
  if (!installPlan || installPlan.plan_id !== planId) {
    throw issue('plan_mismatch', '安装计划已变化，需要重新阅读后再同意。', '点击“重新读取计划”，确认后再次勾选同意。');
  }
  if (!consent || consent.planId !== planId) {
    throw issue('consent_required', '安装/下载需要先勾选同意。', '确认计划内容后勾选同意，再点击“开始安装”。');
  }
  const interpreter = await setupInterpreter();
  const paths = requirePaths();
  const runId = randomBytes(12).toString('hex');
  const args = [
    '-m', 'desktop', '--install', '--plan-id', planId, '--accepted',
    '--data-dir', dataDirectory,
    ...pathArguments(paths),
    '--python', interpreter.python,
  ];
  const child = spawnInstallChild(interpreter, args);
  const session: InstallSession = {
    runId,
    child,
    stdoutBuffer: '',
    result: null,
    cancelledByUser: false,
  };
  installSession = session;
  installState = {
    state: 'running',
    runId,
    progress: null,
    steps: initialInstallSteps(installPlan),
    logTail: ['已同意安装计划，正在启动安装进程…'],
    error: null,
    notice: null,
    result: null,
  };
  attachInstallAttempt(session, interpreter, args, child);
  publishState();
  return { run_id: runId };
}

async function cancelInstall(runId: string): Promise<{ cancelled: boolean }> {
  const session = installSession;
  if (!session || session.runId !== runId) return { cancelled: false };
  session.cancelledByUser = true;
  const pid = session.child.pid;
  if (pid) {
    await new Promise<void>((resolve) => {
      const killer = spawn('taskkill', ['/PID', String(pid), '/T', '/F'], { windowsHide: true, stdio: 'ignore' });
      const timer = setTimeout(() => {
        killer.kill();
        resolve();
      }, 10_000);
      killer.once('error', () => {
        clearTimeout(timer);
        resolve();
      });
      killer.once('close', () => {
        clearTimeout(timer);
        resolve();
      });
    });
  }
  appendInstallLog('已请求取消安装，正在终止安装进程树…');
  publishState();
  return { cancelled: true };
}

async function grantConsent(planId: string, accepted: boolean): Promise<SetupConsent> {
  if (!installPlan) {
    throw issue('plan_missing', '尚未读取安装计划。', '先读取计划，确认内容后再勾选同意。');
  }
  if (installPlan.plan_id !== planId) {
    throw issue('plan_mismatch', '安装计划已变化，需要重新阅读后再同意。', '点击“重新读取计划”，确认后再次勾选同意。');
  }
  if (installState.state === 'running') {
    throw issue('install_running', '安装正在进行中，不能再修改同意状态。', '等待安装结束或取消后再操作。');
  }
  if (!accepted) {
    consent = null;
    publishState();
    return { planId, acceptedAt: '' };
  }
  consent = { planId, acceptedAt: new Date().toISOString() };
  publishState();
  return consent;
}

/* --------------------------------------------------------------- 状态快照 */

function currentSteps(): SetupStep[] {
  const serviceError = startupIssue && [
    'sidecar_spawn_failed',
    'sidecar_exited',
    'sidecar_ready_timeout',
    'health_check_failed',
    'sidecar_crashed',
    'cleanup_failed',
    'runtime_not_installed',
    'bundled_python_missing',
    'python_override_invalid',
  ].includes(startupIssue.code);
  return [
    {
      id: 'data',
      label: '确认数据目录',
      detail: dataValidated ? '目录存在且可写' : '等待选择并验证',
      state: dataValidated ? 'done' : phase === 'starting' || phase === 'ready' ? 'error' : phase === 'checking' ? 'active' : 'pending',
    },
    {
      id: 'project',
      label: '准备内置运行时',
      detail: projectAdapter
        ? projectAdapter.mode === 'override'
          ? '开发者覆盖：源码与 venv 已就位'
          : '使用安装包内置源码与 Python'
        : projectIssue?.message ?? '等待检查',
      state: projectAdapter ? 'done' : projectIssue ? 'error' : phase === 'checking' ? 'active' : 'pending',
    },
    {
      id: 'service',
      label: '启动同源本地服务',
      detail: phase === 'ready' ? '随机端口已就绪' : phase === 'starting' ? '正在启动并校验' : serviceError ? '启动失败' : '尚未启动',
      state: phase === 'ready' ? 'done' : serviceError ? 'error' : phase === 'starting' ? 'active' : 'pending',
    },
  ];
}

function wizardSnapshot(): SetupWizardState {
  const indexes: Record<WizardStepId, number> = { data: 1, checks: 2, install: 3, complete: 4 };
  /**
   * T-040：运行时与模型根只来自 resolvePaths（安装态 `<安装目录>\{runtime,models}`），
   * ① 只读展示这两个值，不再有选择/编辑/恢复默认，也不再写 settings.runtime_directory。
   */
  const paths = displayPaths();
  return {
    step: wizardStep,
    index: indexes[wizardStep],
    devBypass: projectAdapter?.mode === 'override',
    modelsDirectory: paths.modelsRoot,
    runtimeDirectory: paths.runtimeRoot,
    runtimeDirectorySource: paths.runtimeSource,
    runtimeDirectoryReadOnly: true,
    ignoredRootEnv: paths.ignoredEnv,
    legacyDataPaths,
    runtimeDirectoryDefault: paths.runtimeRoot,
    runtimeDirectoryPrefilled: false,
    runtimeMigrationRequired: false,
    runtimeDirectoryFreeBytes: runtimeDiskInfo ? runtimeDiskInfo.freeBytes : -1,
    runtimeDirectoryUsedBytes: runtimeDiskInfo ? runtimeDiskInfo.usedBytes : null,
    onboardingCompleted: onboardingSatisfied(),
    onboardingCompletedAt: onboardingRecord?.completed ? onboardingRecord.completed_at : null,
    checks: { state: checkState, report: checkReport, error: checkError },
    checksGate: checksGate(checkReport, checkState),
    plan: { state: planState, value: installPlan, error: planError, disk: planDisk },
    consent,
    install: installState,
  };
}

function snapshot(): SetupSnapshot {
  const protectedDirectory = previousDataDirectory ?? legacyDataDirectory;
  acknowledgementRequired = !!protectedDirectory && !samePath(dataDirectory, protectedDirectory);
  const titles: Record<SetupPhase, string> = {
    choose: '准备本地工作区',
    checking: '正在检查桌面环境',
    starting: '正在启动本地服务',
    ready: '本地服务已就绪',
    error: '启动未完成',
  };
  const descriptions: Record<SetupPhase, string> = {
    choose: '先确认任务与音色的存放位置，再启动本地服务。运行时与模型固定在安装目录，只有这两个目录可写。',
    checking: '正在读取已保存的数据目录，并检查安装包内的后端源码、Python 与 ffmpeg 是否就位。',
    starting: '服务会绑定随机本地端口。令牌只存在于主进程与本地服务会话中。',
    ready: '正在打开 DubStudio 工作台。',
    error: startupIssue?.recovery ?? projectIssue?.recovery ?? '请检查下列步骤后重试。',
  };
  const visibleIssue = startupIssue ?? projectIssue;
  return {
    phase,
    title: titles[phase],
    description: descriptions[phase],
    defaultDataDirectory,
    dataDirectory,
    previousDataDirectory,
    legacyDataDirectory,
    projectRoot: projectAdapter?.root ?? null,
    acknowledgementRequired,
    canContinue: dataValidated && !!projectAdapter && !startupIssue && (phase === 'choose' || phase === 'checking'),
    issue: visibleIssue,
    steps: currentSteps(),
    wizard: wizardSnapshot(),
  };
}

function publishState(): void {
  if (!mainWindow || mainWindow.isDestroyed() || mainWindow.webContents.isLoading()) return;
  mainWindow.webContents.send(DESKTOP_CHANNELS.stateChanged, snapshot());
}

async function resolveProjectAdapter(): Promise<void> {
  projectIssue = null;
  projectAdapter = null;
  const resolved = await resolveProjectRoot({
    env: process.env,
    isPackaged: app.isPackaged,
    resourcesPath: process.resourcesPath,
  });
  if (!resolved.ok) {
    projectIssue = resolved.issue;
    return;
  }
  projectAdapter = {
    root: resolved.value.root,
    serverDirectory: resolved.value.serverDirectory,
    mode: resolved.value.mode,
    resolution: resolved.value,
  };
}

/**
 * 进入工作台前的自检门（T-034 冻结契约 4）：不通过就停在向导第②步，
 * 不启动 sidecar、不产生新作业，且不提供任何“跳过进入”开关。
 * 开发者覆盖（源码树）保留绕过：只影响 dev，安装版永远走自检。
 */
async function ensureEntryChecks(): Promise<boolean> {
  if (projectAdapter?.mode === 'override') return true;
  wizardStep = 'checks';
  const report = await collectChecks();
  if (report?.ok) return true;
  wizardStep = 'checks';
  phase = 'choose';
  startupIssue = null;
  publishState();
  return false;
}

/**
 * T-040：settings.json 里的 `runtime_directory` 已不再消费。严格读取仍会因该字段非法而整体
 * 失败（settings.ts 不在本卡写边界），所以这里补一条容错读：只要 `data_directory` 合法就继续，
 * 把原值原样记下供写回保留——不采用、不重置、不报错。
 */
async function readSettingsTolerant(): Promise<{ dataDirectory: string; runtimeDirectory: string | null } | null> {
  try {
    const settings = await readSettings(settingsPath);
    return settings
      ? { dataDirectory: settings.data_directory, runtimeDirectory: settings.runtime_directory ?? null }
      : null;
  } catch (error) {
    if (!isSetupIssue(error) || error.code !== 'settings_invalid') throw error;
    let parsed: { data_directory?: unknown; runtime_directory?: unknown };
    try {
      parsed = JSON.parse(await readFile(settingsPath, 'utf8')) as typeof parsed;
    } catch {
      throw error;
    }
    if (typeof parsed.data_directory !== 'string' || !path.isAbsolute(parsed.data_directory)) throw error;
    const runtime = typeof parsed.runtime_directory === 'string' ? parsed.runtime_directory : null;
    console.warn('[settings] runtime_directory 已不再消费（保留原值不做解析）：', runtime ?? '(缺失)');
    return { dataDirectory: path.resolve(parsed.data_directory), runtimeDirectory: runtime };
  }
}

async function loadInitialSettings(): Promise<void> {
  try {
    const settings = await readSettingsTolerant();
    previousDataDirectory = settings?.dataDirectory ?? null;
    // T-040：旧字段只在写回时原样保留，任何模式都不参与根解析。
    preservedRuntimeDirectory = settings?.runtimeDirectory ?? null;
    void refreshRuntimeDiskInfo();
    if (!settings) {
      wizardStep = 'data';
      phase = 'choose';
      return;
    }
    dataDirectory = settings.dataDirectory;
    await validateDataDirectory(dataDirectory, installRoot);
    dataValidated = true;
    if (projectAdapter?.mode === 'override') {
      await launchSidecar();
      return;
    }
    if (!projectAdapter) {
      phase = 'error';
      return;
    }
    // 完成标记缺失/损坏/必需项集合变化：按未完成处理，回到向导第①步（settings 只做预填，
    // 不代表用户已确认）；用户点“继续”后才进入第②步，不得直接跳到 checks。
    if (!onboardingSatisfied()) {
      wizardStep = 'data';
      phase = 'choose';
      publishState();
      return;
    }
    // 每次启动先跑同一份自检，通过才加载工作台。
    phase = 'checking';
    publishState();
    if (await ensureEntryChecks()) await launchSidecar(true);
  } catch (error) {
    dataValidated = false;
    phase = 'error';
    startupIssue = error instanceof SidecarError
      ? error.issue
      : error instanceof Error && 'code' in error
        ? error as unknown as SetupIssue
        : { code: 'settings_failed', message: (error as Error).message, recovery: '请检查桌面设置与数据目录后重试。' };
  }
}

async function launchSidecar(entryChecked = false): Promise<void> {
  if (!projectAdapter || !dataValidated) return;
  if (initializationPromise) return initializationPromise;
  initializationPromise = (async () => {
    try {
      if (!entryChecked && !(await ensureEntryChecks())) return;
      phase = 'starting';
      startupIssue = null;
      publishState();
      // T-040：sidecar 的 STUDYHACK_RUNTIME_ROOT / STUDYHACK_MODELS_DIR 就是唯一解析结果，
      // server/runner/context.py 与 server/api/deps.py 一行不改。
      const paths = requirePaths();
      try {
        await sidecar.start({
          projectRoot: projectAdapter.resolution,
          dataDirectory,
          watchdogPath,
          resourcesPath: process.resourcesPath,
          env: process.env,
          paths,
        }, (detail) => {
          if (phase !== 'starting') return;
          const serviceStep = currentSteps()[2];
          serviceStep.detail = detail;
          publishState();
        });
        phase = 'ready';
        publishState();
        await mainWindow?.loadURL(sidecar.baseOrigin as string);
      } catch (error) {
        exitCode = 1;
        const startupFailure = error instanceof SidecarError
          ? error.issue
          : { code: 'sidecar_start_failed', message: (error as Error).message, recovery: '请检查桌面启动配置后重试。' };
        try {
          await sidecar.shutdown();
        } catch (cleanupError) {
          startupFailure.recovery = cleanupError instanceof SidecarError
            ? cleanupError.issue.recovery
            : '启动失败后清理也未完成，请检查进程树。';
        }
        phase = 'error';
        startupIssue = startupFailure;
        publishState();
        await mainWindow?.loadFile(setupPath);
      }
    } finally {
      initializationPromise = null;
    }
  })();
  return initializationPromise;
}

/**
 * 目录选择对话框的起始位置：优先当前数据目录，目录不存在时退回当前用户目录，
 * 避免对话框每次都停在系统默认的无关位置。
 */
async function dialogStartPath(): Promise<string> {
  try {
    await access(dataDirectory, constants.F_OK);
    return dataDirectory;
  } catch {
    return app.getPath('home');
  }
}

/** 数据目录变化后，自检报告与安装计划全部作废（目标路径与体积都变了）。 */
function resetWizardRuntime(): void {
  checkState = 'idle';
  checkReport = null;
  checkError = null;
  installPlan = null;
  planState = 'idle';
  planError = null;
  planDisk = null;
  consent = null;
  installState = {
    state: 'idle',
    runId: null,
    progress: null,
    steps: [],
    logTail: [],
    error: null,
    notice: null,
    result: null,
  };
}

async function chooseDataDirectory(): Promise<string | null> {
  if (!mainWindow) return null;
  const result = await dialog.showOpenDialog(mainWindow, {
    title: '选择 DubStudio 数据目录',
    buttonLabel: '选择此目录',
    defaultPath: await dialogStartPath(),
    properties: ['openDirectory', 'showHiddenFiles', 'dontAddToRecent'],
  });
  if (result.canceled || result.filePaths.length === 0) return null;
  dataDirectory = result.filePaths[0];
  dataValidated = false;
  publishState();
  const validated = await validateDataDirectory(dataDirectory, installRoot);
  dataDirectory = validated;
  dataValidated = true;
  publishState();
  return validated;
}

async function chooseRuntimeDirectory(): Promise<string | null> {
  if (!mainWindow) return null;
  const current = displayRuntimeRoot();
  let defaultPath = current;
  try {
    await access(current, constants.F_OK);
  } catch {
    defaultPath = (await dialogStartPath()) || app.getPath('home');
  }
  const result = await dialog.showOpenDialog(mainWindow, {
    title: '选择 DubStudio 运行时目录',
    buttonLabel: '选择此目录',
    defaultPath,
    properties: ['openDirectory', 'showHiddenFiles', 'dontAddToRecent'],
  });
  if (result.canceled || result.filePaths.length === 0) return null;
  return result.filePaths[0];
}

/**
 * T-040 冻结契约 3：① 已不再提供运行时目录选择，运行时根在向导内不可切换。
 * 通道名保留（只增不改），调用即明确拒绝——不写 settings、不作废计划、不迁移旧目录。
 */
async function useRuntimeDirectory(_directory: string, _accepted: boolean): Promise<SetupSnapshot> {
  if (quitting) return snapshot();
  const paths = displayPaths();
  throw issue(
    'runtime_directory_fixed',
    app.isPackaged
      ? `安装版的运行时目录固定在安装目录（${paths.runtimeRoot}），向导内不能修改。`
      : `运行时目录由解析结果决定（${paths.runtimeRoot}），向导内不能修改。`,
    app.isPackaged
      ? '运行时与模型目录在安装目录下，仅它们可写；如需重装依赖请在第③步执行。'
      : '开发态请修改 STUDYHACK_RUNTIME_ROOT 环境变量后重启应用。',
  );
}

async function useDataDirectory(candidate: string, acknowledgeSwitch: boolean): Promise<void> {
  if (quitting) return;
  startupIssue = null;
  const protectedDirectory = previousDataDirectory ?? legacyDataDirectory;
  if (protectedDirectory && !samePath(candidate, protectedDirectory) && !acknowledgeSwitch) {
    throw issue(
      'data_switch_unconfirmed',
      '切换数据目录需要明确确认。',
      '勾选确认后再继续。应用不会自动迁移或删除原目录中的任务与音色。',
    );
  }
  const validated = await validateDataDirectory(candidate, installRoot);
  const changed = !previousDataDirectory || !samePath(previousDataDirectory, validated);
  if (changed && previousDataDirectory) abandonedDataDirectory = previousDataDirectory;
  dataDirectory = validated;
  dataValidated = true;
  if (changed) {
    // T-040：只写 data_directory；遗留的 runtime_directory 原值原样保留（不消费、不重置），
    // 该字段不再由向导生成，也不再影响运行时根。
    await writeSettings(settingsPath, { dataDirectory: validated, runtimeDirectory: preservedRuntimeDirectory });
    previousDataDirectory = validated;
    resetWizardRuntime();
    void refreshLegacyDataPaths();
  }
  publishState();
  if (!projectAdapter) {
    phase = 'error';
    publishState();
    return;
  }
  // 源码树开发者覆盖：保持“保存并启动”既有路径不变。
  if (projectAdapter.mode === 'override') {
    await launchSidecar();
    return;
  }
  // 安装版：只保存并验证数据目录，随后进入向导第②步（不启动 sidecar）。
  wizardStep = 'checks';
  phase = 'choose';
  publishState();
}

async function retryStartup(): Promise<void> {
  if (quitting) return;
  if (sidecar.isRunning && sidecar.baseOrigin) {
    if (!(await ensureEntryChecks())) return;
    await sidecar.installCookie();
    phase = 'ready';
    startupIssue = null;
    publishState();
    await mainWindow?.loadURL(sidecar.baseOrigin);
    return;
  }
  if (!dataValidated) {
    phase = previousDataDirectory ? 'checking' : 'choose';
    startupIssue = null;
    publishState();
    if (previousDataDirectory) await loadInitialSettings();
    return;
  }
  await launchSidecar();
}

/**
 * 退回数据目录设置页（studyhack:setup:reopen）。只停本地服务：不迁移、不删除数据目录，
 * 也不写 settings；用户重新“继续”时仍走 useDataDirectory。
 */
async function reopenSetup(): Promise<void> {
  if (quitting) return;
  if (reopenPromise) return reopenPromise;
  // 启动中不接受退回：start 成功后会 loadURL 工作台，会覆盖 setup 页。
  if (initializationPromise) {
    throw issue('setup_busy', '本地服务正在启动，暂时不能切换数据目录。', '等待启动结束（成功或失败）后再试。');
  }
  if (installSession) {
    throw issue('install_running', '安装正在进行，暂时不能切换数据目录。', '等待安装结束或取消后再试。');
  }
  reopenPromise = (async () => {
    try {
      if (sidecar.isRunning || sidecar.baseOrigin) {
        try {
          await sidecar.shutdown();
        } catch (error) {
          const cleanupIssue = error instanceof SidecarError
            ? error.issue
            : issue('cleanup_failed', '停止本地服务失败。', '请确认没有残留的 sidecar、Runner 或 FFmpeg 进程后重试。');
          phase = 'error';
          startupIssue = cleanupIssue;
          publishState();
          await mainWindow?.loadFile(setupPath);
          throw cleanupIssue;
        }
      }
      startupIssue = null;
      wizardStep = 'data';
      phase = 'choose';
      publishState();
      if (mainWindow && !mainWindow.isDestroyed()) await mainWindow.loadFile(setupPath);
    } finally {
      reopenPromise = null;
    }
  })();
  return reopenPromise;
}

async function requestQuit(): Promise<void> {
  if (shutdownPromise) return shutdownPromise;
  shutdownPromise = (async () => {
    try {
      if (installSession?.child.pid) {
        await new Promise<void>((resolve) => {
          const killer = spawn('taskkill', ['/PID', String(installSession?.child.pid), '/T', '/F'], {
            windowsHide: true,
            stdio: 'ignore',
          });
          const timer = setTimeout(() => {
            killer.kill();
            resolve();
          }, 10_000);
          killer.once('error', () => {
            clearTimeout(timer);
            resolve();
          });
          killer.once('close', () => {
            clearTimeout(timer);
            resolve();
          });
        });
        installSession = null;
      }
      await sidecar.shutdown();
      quitting = true;
      if (mainWindow && !mainWindow.isDestroyed()) mainWindow.destroy();
      app.quit();
    } catch (error) {
      exitCode = 1;
      const cleanupIssue = error instanceof SidecarError
        ? error.issue
        : issue('cleanup_failed', '退出清理失败。', '请确认没有残留本地服务进程。');
      startupIssue = cleanupIssue;
      phase = 'error';
      publishState();
      dialog.showErrorBox('DubStudio 退出清理失败', `${cleanupIssue.message}\n\n${cleanupIssue.recovery}`);
      app.exit(1);
    }
  })();
  return shutdownPromise;
}

function createWindow(): void {
  mainWindow = new BrowserWindow({
    width: 1120,
    height: 760,
    minWidth: 720,
    minHeight: 560,
    show: false,
    title: `${PRODUCT_NAME} · 中文配音工作台`,
    backgroundColor: '#0e1a1f',
    icon: iconPath,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      preload: path.join(__dirname, 'preload.js'),
    },
  });
  mainWindow.once('ready-to-show', () => mainWindow?.show());
  // The workspace page sets its own <title>; keep the window title owned by the desktop shell.
  mainWindow.on('page-title-updated', (event) => event.preventDefault());
  mainWindow.on('query-session-end', (event) => {
    event.preventDefault();
    sidecar.terminateNowSync();
    void requestQuit();
  });
  mainWindow.on('close', (event) => {
    if (quitting) return;
    event.preventDefault();
    void requestQuit();
  });
  mainWindow.on('closed', () => {
    mainWindow = null;
  });
  const contents = mainWindow.webContents;
  contents.setWindowOpenHandler(() => ({ action: 'deny' }));
  contents.on('will-navigate', (event, url) => {
    const allowedOrigin = sidecar.baseOrigin;
    const isSetup = !allowedOrigin && url.startsWith('file:');
    if (!isSetup && (!allowedOrigin || new URL(url).origin !== allowedOrigin)) event.preventDefault();
  });
  contents.on('will-attach-webview', (event) => event.preventDefault());
  // 只放行 HTML 全屏：成片预览的“放大”按钮与原生控制栏全屏键都走 Fullscreen API，
  // 被这里拒绝时点击会静默无效（浏览器与 demo 站不经过本处理器，所以只有安装版表现为故障）。
  // 请求方只能是本机服务的同源工作台页面——will-navigate 已把导航锁在该源，窗口又从不开新窗口；
  // 全屏不提供任何数据通道。媒体采集、剪贴板、通知、地理位置、下载等其余权限仍然一律拒绝，
  // 以免页面内的第三方资源或注入脚本借权限提升触达本机能力。
  contents.session.setPermissionRequestHandler((_contents, permission, callback) =>
    callback(permission === 'fullscreen'));
  contents.session.setPermissionCheckHandler((_contents, permission) => permission === 'fullscreen');
  contents.on('did-finish-load', () => publishState());
  contents.on('did-fail-load', (_event, errorCode, errorDescription, validatedURL, isMainFrame) => {
    if (quitting || !isMainFrame || errorCode === -3) return;
    if (sidecar.baseOrigin && validatedURL === sidecar.baseOrigin) {
      startupIssue = issue('page_load_failed', `工作台加载失败：${errorDescription}`, '请重试；若服务已退出，应用会清理进程树。');
      phase = 'error';
      publishState();
      void mainWindow?.loadFile(setupPath);
    }
  });
  contents.on('render-process-gone', (_event, details) => {
    if (quitting) return;
    exitCode = 1;
    void sidecar.shutdown().finally(() => {
      dialog.showErrorBox('DubStudio 界面进程已退出', `原因：${details.reason}\n\n本地服务进程树已尝试清理。`);
      app.exit(1);
    });
  });
  void mainWindow.loadFile(setupPath);
}

function registerIpc(): void {
  // ① 每次取快照前重探一次旧数据目录：手动删除后提示立即消失（只读、只 stat，不扫内容）。
  handle(DESKTOP_CHANNELS.getState, async () => {
    await refreshLegacyDataPaths();
    return snapshot();
  });
  handle(DESKTOP_CHANNELS.chooseDirectory, () => chooseDataDirectory());
  handle(DESKTOP_CHANNELS.useDirectory, (directory: string, acknowledgeSwitch: boolean) =>
    useDataDirectory(directory, acknowledgeSwitch));
  handle(DESKTOP_CHANNELS.reopenSetup, () => reopenSetup());
  handle(DESKTOP_CHANNELS.retry, () => retryStartup());
  handle(DESKTOP_CHANNELS.openData, async (target?: string) => {
    // T-037：可选参数只扩展“打开哪个目录”，无参调用行为与既有契约完全一致。
    const requested = typeof target === 'string' ? target.trim() : '';
    const directory = requested === '' || requested === 'data'
      ? dataDirectory
      : requested === 'runtime'
        ? displayRuntimeRoot()
        : path.isAbsolute(requested)
          ? requested
          : dataDirectory;
    const error = await shell.openPath(directory);
    if (error) {
      throw issue('open_data_failed', `无法打开目录：${directory}`, `请在文件资源管理器中手动打开该目录。${error}`);
    }
  });
  handle(DESKTOP_CHANNELS.quit, () => requestQuit());
  // T-034 §7：六个新通道。自检/计划只读；安装必须带本次 plan_id 的显式同意。
  handle(DESKTOP_CHANNELS.check, () => collectChecks());
  handle(DESKTOP_CHANNELS.plan, () => loadPlan());
  handle(DESKTOP_CHANNELS.consent, (planId: string, accepted: boolean) => grantConsent(planId, accepted));
  handle(DESKTOP_CHANNELS.installStart, (planId: string) => startInstall(planId));
  handle(DESKTOP_CHANNELS.installCancel, (runId: string) => cancelInstall(runId));
  // T-037 §10：`{directory, accepted}` → SetupSnapshot；directory 为空表示“弹出选择对话框”。
  handle(DESKTOP_CHANNELS.runtimeDirectory, (payload: { directory?: string | null; accepted?: boolean }) => {
    const directory = payload && typeof payload.directory === 'string' ? payload.directory.trim() : '';
    if (directory.length === 0) return chooseRuntimeDirectory();
    return useRuntimeDirectory(directory, payload?.accepted === true);
  });
}

app.on('second-instance', () => {
  if (!mainWindow) return;
  if (mainWindow.isMinimized()) mainWindow.restore();
  mainWindow.focus();
});

app.on('activate', () => {
  if (!BrowserWindow.getAllWindows().length) createWindow();
});

app.on('before-quit', (event) => {
  if (quitting) return;
  event.preventDefault();
  void requestQuit();
});

app.on('window-all-closed', () => {
  // The explicit before-quit path owns sidecar cleanup.
});

app.on('browser-window-created', (_event, window) => {
  window.webContents.on('will-navigate', (event, url) => {
    const allowedOrigin = sidecar.baseOrigin;
    if (allowedOrigin && new URL(url).origin !== allowedOrigin) event.preventDefault();
  });
});

process.on('uncaughtException', (error) => {
  console.error('DubStudio main process failed:', error instanceof SidecarError ? error.issue.code : 'unexpected');
  exitCode = 1;
  sidecar.terminateNowSync();
  app.exit(1);
});

process.on('unhandledRejection', (error) => {
  console.error('DubStudio main process rejected:', error instanceof SidecarError ? error.issue.code : 'unexpected');
  exitCode = 1;
  sidecar.terminateNowSync();
  app.exit(1);
});

process.on('exit', () => {
  sidecar.terminateNowSync();
  if (exitCode !== 0) process.exitCode = exitCode;
});

void app.whenReady().then(async () => {
  registerIpc();
  createWindow();
  await resolveProjectAdapter();
  legacyDataDirectory = projectAdapter ? await findDirectoryContainingData(projectAdapter.root) : null;
  onboardingRecord = await readOnboarding();
  await loadInitialSettings();
  await refreshLegacyDataPaths();
  publishState();
  await reportStartupPathIssue();
}).catch(async (error: unknown) => {
  exitCode = 1;
  phase = 'error';
  startupIssue = error instanceof SidecarError
    ? error.issue
    : issue('desktop_init_failed', (error as Error).message, '请检查用户目录权限与桌面设置后重新启动。');
  publishState();
  await sidecar.shutdown().catch(() => undefined);
});
