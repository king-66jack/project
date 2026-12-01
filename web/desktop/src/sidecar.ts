import { spawn, spawnSync, type ChildProcess } from 'node:child_process';
import { randomBytes } from 'node:crypto';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import http from 'node:http';
import os from 'node:os';
import path from 'node:path';
import { session } from 'electron';
import type { SetupIssue } from './protocol';
import { MODELS_DIR_ENV, RUNTIME_ROOT_ENV, resolveServerInterpreter } from './runtime';
import type { ProjectRootResolution, ResolvedPaths } from './runtime';

const COOKIE_NAME = 'studyhack_desktop_token';
const READY_TIMEOUT_MS = 60_000;
const SHUTDOWN_TIMEOUT_MS = 12_000;
const GRACEFUL_EXIT_MS = 6_000;
const FORCED_EXIT_MS = 6_000;
/** 模型与依赖一律走镜像；显式设置的 HF_ENDPOINT 优先（T-035 冻结契约 6）。 */
const DEFAULT_HF_ENDPOINT = 'https://hf-mirror.com';

interface ReadyFile {
  port: number;
}

export interface SidecarStartOptions {
  projectRoot: ProjectRootResolution;
  dataDirectory: string;
  watchdogPath: string;
  resourcesPath: string;
  env: NodeJS.ProcessEnv;
  /** T-040：主进程给出的唯一解析结果，sidecar 不再自行推导 runtime/models 根。 */
  paths: ResolvedPaths;
}

export class SidecarError extends Error {
  readonly issue: SetupIssue;

  constructor(code: string, message: string, recovery: string) {
    super(message);
    this.name = 'SidecarError';
    this.issue = { code, message, recovery };
  }
}

function delay(milliseconds: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, milliseconds));
}

function waitForSpawn(child: ChildProcess): Promise<void> {
  return new Promise((resolve, reject) => {
    const onSpawn = () => {
      cleanup();
      resolve();
    };
    const onError = (error: Error) => {
      cleanup();
      reject(error);
    };
    const cleanup = () => {
      child.off('spawn', onSpawn);
      child.off('error', onError);
    };
    child.once('spawn', onSpawn);
    child.once('error', onError);
  });
}

function waitForExit(child: ChildProcess, timeout: number): Promise<boolean> {
  if (child.exitCode !== null || child.signalCode !== null) return Promise.resolve(true);
  return new Promise((resolve) => {
    const onExit = () => {
      clearTimeout(timer);
      resolve(true);
    };
    const timer = setTimeout(() => {
      child.off('exit', onExit);
      resolve(false);
    }, timeout);
    child.once('exit', onExit);
  });
}

function forceTerminate(pid: number): Promise<void> {
  return new Promise((resolve, reject) => {
    const killer = spawn('taskkill', ['/PID', String(pid), '/T', '/F'], {
      windowsHide: true,
      stdio: 'ignore',
    });
    const timeout = setTimeout(() => {
      killer.kill();
      reject(new Error('taskkill timed out'));
    }, 10_000);
    killer.once('error', (error) => {
      clearTimeout(timeout);
      reject(error);
    });
    killer.once('close', (code) => {
      clearTimeout(timeout);
      if (code === 0 || code === 128) resolve();
      else reject(new Error(`taskkill exited with ${code}`));
    });
  });
}

function parseReadyFile(source: string): ReadyFile {
  const parsed = JSON.parse(source) as Partial<ReadyFile>;
  if (
    parsed === null
    || typeof parsed !== 'object'
    || Object.keys(parsed).length !== 1
    || !Number.isInteger(parsed.port)
    || (parsed.port as number) < 1
    || (parsed.port as number) > 65_535
  ) {
    throw new Error('invalid ready file');
  }
  return { port: parsed.port as number };
}

export class SidecarManager {
  private token = '';
  private origin: string | null = null;
  private temporaryDirectory: string | null = null;
  private child: ChildProcess | null = null;
  private watchdog: ChildProcess | null = null;
  private stderrTail = '';
  private stopping = false;
  private started = false;
  private shutdownPromise: Promise<void> | null = null;
  private readonly onUnexpectedExit: (detail: string) => void;

  constructor(onUnexpectedExit: (detail: string) => void) {
    this.onUnexpectedExit = onUnexpectedExit;
  }

  get isRunning(): boolean {
    return this.child !== null && this.child.exitCode === null && this.child.signalCode === null;
  }

  get baseOrigin(): string | null {
    return this.origin;
  }

  get diagnostics(): string {
    return this.stderrTail.trim();
  }

  async start(options: SidecarStartOptions, onProgress: (detail: string) => void): Promise<void> {
    if (this.isRunning) throw new SidecarError('sidecar_already_running', '本地服务已经在运行。', '请重启应用后重试。');

    // 解释器解析是单点的：runtime\server 的 venv → 内置 python 兜底（明确报“环境未安装”）。
    const interpreter = await resolveServerInterpreter({
      env: options.env,
      projectRoot: options.projectRoot,
      resourcesPath: options.resourcesPath,
      paths: options.paths,
    });
    if (!interpreter.ok) {
      throw new SidecarError(interpreter.issue.code, interpreter.issue.message, interpreter.issue.recovery);
    }

    this.stopping = false;
    this.started = false;
    this.stderrTail = '';
    this.token = randomBytes(32).toString('base64url');
    const projectRoot = options.projectRoot.root;
    const serverDirectory = options.projectRoot.serverDirectory;
    const pythonPath = interpreter.value.pythonPath;
    const readyPath = path.join(await mkdtemp(path.join(os.tmpdir(), 'studyhack-desktop-')), 'ready.json');
    this.temporaryDirectory = path.dirname(readyPath);
    this.origin = null;

    const environment: NodeJS.ProcessEnv = {
      ...options.env,
      PYTHONDONTWRITEBYTECODE: '1',
      PYTHONNOUSERSITE: '1',
      PYTHONUNBUFFERED: '1',
      HF_ENDPOINT: options.env.HF_ENDPOINT?.trim() || DEFAULT_HF_ENDPOINT,
      STUDYHACK_PROJECT_ROOT: projectRoot,
      STUDYHACK_JOBS_ROOT: path.join(options.dataDirectory, 'jobs'),
      STUDYHACK_VOICES_ROOT: path.join(options.dataDirectory, 'voices'),
      // T-040 冻结契约 2：两键始终显式注入，值唯一来自 resolvePaths（安装态即固定根）。
      [RUNTIME_ROOT_ENV]: options.paths.runtimeRoot,
      [MODELS_DIR_ENV]: options.paths.modelsRoot,
      STUDYHACK_DESKTOP_TOKEN: this.token,
    };

    const child = spawn(pythonPath, ['-m', 'desktop', '--port', '0', '--ready-file', readyPath], {
      cwd: serverDirectory,
      env: environment,
      windowsHide: true,
      stdio: ['ignore', 'ignore', 'pipe'],
    });
    this.child = child;
    child.stderr?.on('data', (chunk: Buffer) => {
      this.stderrTail = `${this.stderrTail}${chunk.toString('utf8')}`.slice(-12_000);
    });

    try {
      await waitForSpawn(child);
    } catch (error) {
      throw new SidecarError(
        'sidecar_spawn_failed',
        `无法启动 Python 本地服务：${(error as Error).message}`,
        '确认安装目录完整（resources\\server 与 resources\\python），并在首次引导第 ③ 步装好运行时环境后重试。',
      );
    }

    child.once('exit', (code, signal) => {
      if (!this.stopping && this.started) {
        this.onUnexpectedExit(`本地服务意外退出（code=${code ?? 'null'}, signal=${signal ?? 'null'}）。`);
      }
    });

    try {
      await this.startWatchdog(options.watchdogPath);
    } catch (error) {
      await forceTerminate(child.pid as number).catch(() => undefined);
      throw new SidecarError(
        'watchdog_spawn_failed',
        `无法启动进程清理监护器：${(error as Error).message}`,
        '本地服务已尝试终止。请重启应用；若问题持续，请检查安全软件对 Electron 子进程的限制。',
      );
    }

    onProgress('正在等待本地服务绑定随机端口');
    const deadline = Date.now() + READY_TIMEOUT_MS;
    let ready: ReadyFile | null = null;
    while (Date.now() < deadline) {
      if (child.exitCode !== null || child.signalCode !== null) {
        throw new SidecarError(
          'sidecar_exited',
          '本地服务在就绪前退出。',
          this.redact(this.stderrTail.trim()) || '请检查 Python 环境与 server/app.py 的桌面模式接线。',
        );
      }
      try {
        ready = parseReadyFile(await readFile(readyPath, 'utf8'));
        break;
      } catch {
        await delay(100);
      }
    }
    if (!ready) {
      throw new SidecarError(
        'sidecar_ready_timeout',
        '等待本地服务就绪超时。',
        this.redact(this.stderrTail.trim()) || '请确认后端支持 --port 0 与 --ready-file，然后重试。',
      );
    }

    this.origin = `http://127.0.0.1:${ready.port}`;
    await this.installCookie();
    onProgress('正在检查本地服务健康状态');
    await this.checkHealth();
    this.started = true;
  }

  async installCookie(): Promise<void> {
    if (!this.origin || !this.token) throw new SidecarError('sidecar_not_ready', '本地服务尚未就绪。', '请重试启动。');
    try {
      await session.defaultSession.cookies.set({
        url: this.origin,
        name: COOKIE_NAME,
        value: this.token,
        httpOnly: true,
        secure: false,
        sameSite: 'strict',
        path: '/',
      });
    } catch (error) {
      throw new SidecarError(
        'cookie_set_failed',
        `无法设置桌面会话：${(error as Error).message}`,
        '请重启应用；不要将令牌手动放入地址栏。',
      );
    }
  }

  async shutdown(): Promise<void> {
    if (this.shutdownPromise) return this.shutdownPromise;
    this.shutdownPromise = this.performShutdown();
    return this.shutdownPromise;
  }

  terminateNowSync(): void {
    if (!this.child?.pid || !this.isRunning) return;
    const result = spawnSync('taskkill', ['/PID', String(this.child.pid), '/T', '/F'], {
      windowsHide: true,
      stdio: 'ignore',
      timeout: 8_000,
    });
    if (result.error || (result.status !== null && result.status !== 0 && result.status !== 128)) {
      process.exitCode = 1;
    }
  }

  private async startWatchdog(watchdogPath: string): Promise<void> {
    const child = this.child as ChildProcess;
    const watchdog = spawn(process.execPath, [watchdogPath, String(process.pid), String(child.pid), this.temporaryDirectory as string], {
      env: {
        SystemRoot: process.env.SystemRoot,
        PATH: process.env.PATH,
        ELECTRON_RUN_AS_NODE: '1',
      },
      detached: true,
      windowsHide: true,
      stdio: 'ignore',
    });
    try {
      await waitForSpawn(watchdog);
    } catch (error) {
      watchdog.kill();
      throw error;
    }
    watchdog.unref();
    this.watchdog = watchdog;
  }

  private async checkHealth(): Promise<void> {
    if (!this.origin) return;
    for (let attempt = 0; attempt < 20; attempt += 1) {
      try {
        const body = await this.request('/api/health', 'GET', false, 3_000);
        const parsed = JSON.parse(body) as Record<string, unknown>;
        if (parsed.status === 'ok' && Object.keys(parsed).length === 1) return;
        throw new Error('unexpected health payload');
      } catch (error) {
        if (!this.isRunning) break;
        if (attempt === 19) {
          throw new SidecarError(
            'health_check_failed',
            `本地服务健康检查失败：${(error as Error).message}`,
            '请确认后端 /api/health 返回且仅返回 {"status":"ok"}。',
          );
        }
        await delay(150);
      }
    }
    throw new SidecarError('health_check_failed', '本地服务在健康检查期间退出。', '请检查后端启动日志后重试。');
  }

  private request(pathname: string, method: 'GET' | 'POST', authenticated: boolean, timeout: number): Promise<string> {
    return new Promise((resolve, reject) => {
      if (!this.origin) {
        reject(new Error('missing sidecar origin'));
        return;
      }
      const request = http.request(`${this.origin}${pathname}`, {
        method,
        headers: {
          Connection: 'close',
          ...(authenticated ? { Cookie: `${COOKIE_NAME}=${this.token}` } : {}),
        },
      }, (response) => {
        let body = '';
        response.setEncoding('utf8');
        response.on('data', (chunk: string) => {
          body += chunk;
          if (body.length > 65_536) request.destroy(new Error('response too large'));
        });
        response.on('end', () => {
          if (response.statusCode !== 200) reject(new Error(`HTTP ${response.statusCode ?? 'unknown'}`));
          else resolve(body);
        });
        response.on('error', reject);
      });
      request.setTimeout(timeout, () => request.destroy(new Error('request timed out')));
      request.on('error', reject);
      request.end();
    });
  }

  private async performShutdown(): Promise<void> {
    this.stopping = true;
    const child = this.child;
    try {
      if (child?.pid && this.isRunning) {
        if (this.origin) {
          try {
            await this.request('/api/shutdown', 'POST', true, SHUTDOWN_TIMEOUT_MS);
          } catch {
            // The forced process-tree path below is the required fallback.
          }
        }
        if (!(await waitForExit(child, GRACEFUL_EXIT_MS))) {
          try {
            await forceTerminate(child.pid);
          } catch (error) {
            if (!(await waitForExit(child, 1_000))) {
              throw new SidecarError(
                'cleanup_failed',
                `本地服务未退出，进程树兜底终止失败：${(error as Error).message}`,
                '请在任务管理器中检查 sidecar PID，并不要启动新实例直到进程树清空。',
              );
            }
          }
        }
        if (!(await waitForExit(child, FORCED_EXIT_MS))) {
          throw new SidecarError(
            'cleanup_failed',
            '本地服务进程树在强制终止后仍未退出。',
            '请在任务管理器中检查 sidecar、Runner、ASR/TTS 与 FFmpeg 进程。',
          );
        }
      }
    } finally {
      await this.stopWatchdog();
      if (this.temporaryDirectory) await rm(this.temporaryDirectory, { recursive: true, force: true });
      this.temporaryDirectory = null;
      if (this.origin) {
        await session.defaultSession.cookies.remove(this.origin, COOKIE_NAME).catch(() => undefined);
      }
      this.token = '';
      this.origin = null;
      this.child = null;
      this.watchdog = null;
      this.started = false;
      this.shutdownPromise = null;
    }
  }

  private async stopWatchdog(): Promise<void> {
    const watchdog = this.watchdog;
    if (!watchdog || watchdog.exitCode !== null || watchdog.signalCode !== null) return;
    watchdog.kill();
    if (!(await waitForExit(watchdog, 2_000))) {
      try {
        if (watchdog.pid) await forceTerminate(watchdog.pid);
      } catch {
        // The watchdog has no service children and exits with the main process.
      }
    }
  }

  private redact(value: string): string {
    return this.token ? value.split(this.token).join('[redacted]') : value;
  }
}
