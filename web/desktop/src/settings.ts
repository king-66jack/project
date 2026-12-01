import { randomBytes } from 'node:crypto';
import { access, constants, mkdir, open, readFile, readdir, realpath, rename, rm } from 'node:fs/promises';
import path from 'node:path';
import type { SetupIssue } from './protocol';

export interface DesktopSettings {
  schema_version: 1;
  data_directory: string;
  /**
   * T-037：可选运行时根（venv 所在目录）。缺失 = 旧机器，按 runtime.ts 的 legacy 默认回退；
   * 存在但不是绝对路径 → settings_invalid（不静默重置、不静默忽略）。
   */
  runtime_directory?: string;
}

export interface SettingsWrite {
  dataDirectory: string;
  runtimeDirectory?: string | null;
}

function issue(code: string, message: string, recovery: string): SetupIssue {
  return { code, message, recovery };
}

export function samePath(left: string, right: string): boolean {
  const normalizedLeft = path.resolve(left);
  const normalizedRight = path.resolve(right);
  return process.platform === 'win32'
    ? normalizedLeft.toLowerCase() === normalizedRight.toLowerCase()
    : normalizedLeft === normalizedRight;
}

function isInside(parent: string, candidate: string): boolean {
  const relative = path.relative(path.resolve(parent), path.resolve(candidate));
  if (process.platform === 'win32') {
    const normalized = relative.toLowerCase();
    return normalized === '' || (!normalized.startsWith('..\\') && normalized !== '..' && !path.isAbsolute(normalized));
  }
  return relative === '' || (!relative.startsWith(`..${path.sep}`) && relative !== '..' && !path.isAbsolute(relative));
}

export async function readSettings(settingsPath: string): Promise<DesktopSettings | null> {
  let source: string;
  try {
    source = await readFile(settingsPath, 'utf8');
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null;
    throw issue('settings_read_failed', `无法读取桌面设置：${settingsPath}`, '确认当前用户有权访问该文件，然后重试。');
  }

  try {
    const parsed = JSON.parse(source) as Partial<DesktopSettings>;
    if (
      parsed.schema_version !== 1
      || typeof parsed.data_directory !== 'string'
      || parsed.data_directory.length === 0
      || !path.isAbsolute(parsed.data_directory)
    ) {
      throw new Error('invalid settings shape');
    }
    // T-037 §3：runtime_directory 可缺失（旧机器）；存在则必须是绝对路径字符串。
    if (
      parsed.runtime_directory !== undefined
      && (typeof parsed.runtime_directory !== 'string'
        || parsed.runtime_directory.trim().length === 0
        || !path.isAbsolute(parsed.runtime_directory))
    ) {
      throw new Error('invalid runtime_directory');
    }
    const settings: DesktopSettings = {
      schema_version: 1,
      data_directory: path.resolve(parsed.data_directory),
    };
    if (typeof parsed.runtime_directory === 'string') {
      settings.runtime_directory = path.resolve(parsed.runtime_directory);
    }
    return settings;
  } catch {
    throw issue(
      'settings_invalid',
      `桌面设置格式无效：${settingsPath}`,
      '请保留该文件并修正 schema_version、data_directory 与可选的 runtime_directory；应用不会自动重置或换库。',
    );
  }
}

/**
 * 原子写：`data_directory` 与可选的 `runtime_directory` 必须同时落盘（T-037 §3），
 * 任一字段的写入都不得覆盖另一个。`schema_version` 保持 1。
 */
export async function writeSettings(settingsPath: string, values: SettingsWrite): Promise<void> {
  const settingsDirectory = path.dirname(settingsPath);
  const temporaryPath = `${settingsPath}.${process.pid}.${randomBytes(6).toString('hex')}.tmp`;
  const payload: DesktopSettings = { schema_version: 1, data_directory: values.dataDirectory };
  if (typeof values.runtimeDirectory === 'string' && values.runtimeDirectory.trim().length > 0) {
    payload.runtime_directory = values.runtimeDirectory;
  }
  try {
    await mkdir(settingsDirectory, { recursive: true });
    const handle = await open(temporaryPath, 'wx', 0o600);
    try {
      await handle.writeFile(JSON.stringify(payload, null, 2), 'utf8');
      await handle.sync();
    } finally {
      await handle.close();
    }
    await rename(temporaryPath, settingsPath);
  } catch (error) {
    await rm(temporaryPath, { force: true }).catch(() => undefined);
    throw issue(
      'settings_write_failed',
      `无法保存桌面目录设置：${settingsPath}`,
      `确认目录可写后重试。${(error as Error).message}`,
    );
  }
}

export async function validateDataDirectory(candidate: string, installRoot: string): Promise<string> {
  if (candidate.trim().length === 0) {
    throw issue('data_directory_empty', '数据目录不能为空。', '选择现有目录，或输入要创建的新目录。');
  }

  let directory: string;
  try {
    directory = path.resolve(candidate);
    await mkdir(directory, { recursive: true });
    directory = await realpath(directory);
    await access(directory, constants.R_OK | constants.W_OK | constants.X_OK);
  } catch (error) {
    throw issue(
      'data_directory_unwritable',
      `数据目录不存在、无法创建或不可写：${candidate}`,
      `选择当前用户拥有写权限的目录。${(error as Error).message}`,
    );
  }

  if (isInside(installRoot, directory)) {
    throw issue(
      'data_directory_in_install',
      '数据目录不能位于应用安装目录。',
      '请选择用户目录或其他独立磁盘位置；安装目录在运行时保持只读。',
    );
  }

  const probePath = path.join(directory, `.studyhack-write-${process.pid}-${randomBytes(8).toString('hex')}.tmp`);
  try {
    const handle = await open(probePath, 'wx', 0o600);
    try {
      await handle.write('studyHack desktop write check');
      await handle.sync();
    } finally {
      await handle.close();
    }
  } catch (error) {
    await rm(probePath, { force: true }).catch(() => undefined);
    throw issue(
      'data_directory_unwritable',
      `无法在数据目录中写入测试文件：${directory}`,
      `选择可写目录后重试。${(error as Error).message}`,
    );
  }
  await rm(probePath, { force: true });
  return directory;
}

/**
 * T-037 §6：运行时目录校验。绝对路径、可创建、可写探针，且不得位于安装目录内
 * （允许在数据目录内——默认就是 `<数据目录>\runtime`）。错误码固定，UI 直接展示 message。
 */
export async function validateRuntimeDirectory(candidate: string, installRoot: string): Promise<string> {
  const raw = candidate.trim();
  if (raw.length === 0) {
    throw issue('runtime_directory_empty', '运行时目录不能为空。', '选择现有目录，或输入要创建的新目录。');
  }
  if (!path.isAbsolute(raw)) {
    throw issue(
      'runtime_directory_invalid',
      `运行时目录必须是绝对路径：${candidate}`,
      '填写形如 D:\\studyHack\\runtime 的完整路径，或点击“选择目录…”。',
    );
  }

  let directory: string;
  try {
    directory = path.resolve(raw);
    await mkdir(directory, { recursive: true });
    directory = await realpath(directory);
  } catch (error) {
    throw issue(
      'runtime_directory_invalid',
      `运行时目录不存在且无法创建：${candidate}`,
      `选择当前用户可创建的目录。${(error as Error).message}`,
    );
  }

  try {
    await access(directory, constants.R_OK | constants.W_OK | constants.X_OK);
  } catch (error) {
    throw issue(
      'runtime_directory_unwritable',
      `运行时目录不可写：${directory}`,
      `选择当前用户拥有写权限的目录。${(error as Error).message}`,
    );
  }

  if (isInside(installRoot, directory)) {
    throw issue(
      'runtime_directory_in_install',
      '运行时目录不能位于应用安装目录。',
      '请选择用户目录或数据目录内的位置；安装目录在运行时保持只读。',
    );
  }

  const probePath = path.join(directory, `.studyhack-runtime-${process.pid}-${randomBytes(8).toString('hex')}.tmp`);
  try {
    const handle = await open(probePath, 'wx', 0o600);
    try {
      await handle.write('studyHack runtime write check');
      await handle.sync();
    } finally {
      await handle.close();
    }
  } catch (error) {
    await rm(probePath, { force: true }).catch(() => undefined);
    throw issue(
      'runtime_directory_unwritable',
      `无法在运行时目录中写入测试文件：${directory}`,
      `选择可写目录后重试。${(error as Error).message}`,
    );
  }
  await rm(probePath, { force: true });
  return directory;
}

export async function directoryHasData(directory: string | null): Promise<boolean> {
  if (!directory) return false;
  for (const name of ['jobs', 'voices']) {
    try {
      const entries = await readdir(path.join(directory, name));
      if (entries.length > 0) return true;
    } catch {
      // A missing data directory is empty for acknowledgement purposes.
    }
  }
  return false;
}

export async function findDirectoryContainingData(candidate: string): Promise<string | null> {
  for (const relative of ['resource', '.']) {
    const directory = path.join(candidate, relative);
    if (await directoryHasData(directory)) return directory;
  }
  return null;
}
