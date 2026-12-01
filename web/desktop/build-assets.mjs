import { createHash } from 'node:crypto';
import { createReadStream, createWriteStream } from 'node:fs';
import { cp, mkdir, readdir, rename, rm, stat, writeFile } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import path from 'node:path';
import { Readable } from 'node:stream';
import { pipeline } from 'node:stream/promises';
import { fileURLToPath } from 'node:url';

/**
 * T-035 安装载荷装配：把“内置瘦 Python + ffmpeg/ffprobe”落到 desktop/build/，
 * 由 electron-builder.yml 的 extraResources 复制到安装目录 resources/。
 * server/、pipeline/ 源码直接由 extraResources 打包，不在本脚本复制。
 */

const desktopDirectory = path.dirname(fileURLToPath(import.meta.url));
const outputDirectory = path.join(desktopDirectory, 'build');
const cacheDirectory = path.join(desktopDirectory, '.cache');

/** python-build-standalone 3.12.14 x64（install_only，自带 pip/venv/ensurepip、可重定位）。 */
const PYTHON_DISTRIBUTION = {
  version: '3.12.14',
  release: '20260929',
  asset: 'cpython-3.12.14+20260929-x86_64-pc-windows-msvc-install_only.tar.gz',
  bytes: 46_425_719,
};
const PYTHON_ARCHIVE_URL = `https://github.com/astral-sh/python-build-standalone/releases/download/${PYTHON_DISTRIBUTION.release}/${encodeURIComponent(PYTHON_DISTRIBUTION.asset)}`;

/**
 * 本机 ffmpeg 8.0.1 essentials 发行版的 bin 目录。构建机可以没有网络，
 * 但不能没有 ffmpeg——缺失即失败，不用 PATH 里的任意 ffmpeg 顶替，也不编造下载源。
 */
const FFMPEG_BIN_DIRECTORY = (process.env.STUDYHACK_FFMPEG_DIR?.trim() || 'D:\\ffmpeg-8.0.1-essentials_build\\bin');
const FFMPEG_BINARIES = ['ffmpeg.exe', 'ffprobe.exe'];

/**
 * 内置瘦 Python 的服务端依赖（T-035 冻结契约 3 增补 / 安装后自检 python_runtime）：
 * 安装后首次自检用内置 Python 跑（PYTHONNOUSERSITE=1），缺其中任何一个都判 FAIL，
 * 于是安装包一装完就进不了向导。这里在构建期把这些装进内置 Python 自己的
 * site-packages（不是 %APPDATA% 用户目录，也不是服务器 venv），随安装包一起分发。
 * 版本区间与 server/pyproject.toml 对齐；不含 torch/asr/tts 推理依赖。
 */
const SIDECAR_PYPI_INDEX = 'https://pypi.tuna.tsinghua.edu.cn/simple';
/**
 * 回退源：清华镜像对部分出口 IP 会返回 403/限流（同一时刻 curl 200 而 pip 403），
 * 主源解析不出包时 pip 会自动降级到这些 --extra-index-url。它们只参与“候选文件解析”，
 * 不改变任何版本 pin（依赖区间仍以本文件与 server/pyproject.toml 为准），也不改 fallback 之外的行为。
 */
const SIDECAR_PYPI_FALLBACK_INDEXES = [
  'https://mirrors.aliyun.com/pypi/simple/',
  'https://pypi.org/simple/',
];
const SIDECAR_DEPENDENCIES = [
  'fastapi>=0.115,<0.116',
  'uvicorn>=0.30,<0.31',
  'pydantic>=2,<3',
  'pyyaml>=6.0',
  'python-multipart>=0.0.9',
];
/** 既验证可导入（fastapi/uvicorn/pydantic/yaml/multipart），又打印一行版本摘要。 */
const SIDECAR_DEPENDENCY_PROBE = [
  'import fastapi, uvicorn, pydantic, yaml, multipart',
  'import importlib.metadata as md',
  'print(" ".join("%s==%s" % (d, md.version(d)) for d in '
    + '("fastapi", "uvicorn", "pydantic", "pyyaml", "python-multipart")))',
].join('\n');
/** 隔离用户 site 与 pip 的用户级行为：依赖必须落到这个解释器自己的 site-packages。 */
const SIDECAR_PYTHON_ENV = {
  PYTHONNOUSERSITE: '1',
  PIP_USER: '0',
  PIP_DISABLE_PIP_VERSION_CHECK: '1',
};
const SIDECAR_PIP_ARGS = [
  '-m', 'pip', 'install',
  '--disable-pip-version-check',
  '--no-input',
  '--no-warn-script-location',
  '--prefer-binary',
  '--progress-bar', 'off',
  '--index-url', SIDECAR_PYPI_INDEX,
  // 主源被限流/403 时 pip 自动改从回退源解析同一批候选文件；每条回退源一个 --extra-index-url。
  ...SIDECAR_PYPI_FALLBACK_INDEXES.flatMap((index) => ['--extra-index-url', index]),
  '--upgrade',
];

function megabytes(bytes) {
  return `${(bytes / 1_048_576).toFixed(1)}MB`;
}

async function fileSize(target) {
  try {
    return (await stat(target)).size;
  } catch {
    return null;
  }
}

function run(command, args, options = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, {
      stdio: options.stdio ?? 'inherit',
      windowsHide: true,
      env: options.env ? { ...process.env, ...options.env } : process.env,
    });
    child.once('error', reject);
    child.once('close', (code) => {
      if (code === 0) resolve();
      else reject(new Error(`${path.basename(command)} ${args.join(' ')} 退出码 ${code}`));
    });
  });
}

/** 吞掉输出、只回报退出码的探测（依赖是否已就绪）。 */
function succeeds(command, args, options = {}) {
  return new Promise((resolve) => {
    const child = spawn(command, args, {
      stdio: 'ignore',
      windowsHide: true,
      env: options.env ? { ...process.env, ...options.env } : process.env,
    });
    child.once('error', () => resolve(false));
    child.once('close', (code) => resolve(code === 0));
  });
}

/** 收齐 stdout/stderr 的调用：pip 输出要能进日志，失败时还要截一段进错误。 */
function capture(command, args, options = {}) {
  return new Promise((resolve, reject) => {
    const child = spawn(command, args, {
      stdio: ['ignore', 'pipe', 'pipe'],
      windowsHide: true,
      env: options.env ? { ...process.env, ...options.env } : process.env,
    });
    let stdout = '';
    let stderr = '';
    child.stdout.on('data', (chunk) => { stdout += chunk; });
    child.stderr.on('data', (chunk) => { stderr += chunk; });
    child.once('error', reject);
    child.once('close', (code) => resolve({ code, stdout, stderr }));
  });
}

function tail(text, limit) {
  return text.length > limit ? `…${text.slice(-limit)}` : text;
}

async function countFiles(directory) {
  let total = 0;
  for (const entry of await readdir(directory, { withFileTypes: true })) {
    const child = path.join(directory, entry.name);
    total += entry.isDirectory() ? await countFiles(child) : 1;
  }
  return total;
}

async function tarBinary() {
  const systemTar = path.join(process.env.SystemRoot ?? 'C:\\Windows', 'System32', 'tar.exe');
  return (await fileSize(systemTar)) === null ? 'tar' : systemTar;
}

async function sha256Of(target) {
  const hash = createHash('sha256');
  for await (const chunk of createReadStream(target)) hash.update(chunk);
  return hash.digest('hex');
}

async function downloadPythonArchive(destination) {
  const partial = `${destination}.part`;
  await rm(partial, { force: true });
  let response;
  try {
    response = await fetch(PYTHON_ARCHIVE_URL, { redirect: 'follow' });
  } catch (error) {
    throw new Error(
      `下载瘦 Python 失败：${(error).message}\nURL: ${PYTHON_ARCHIVE_URL}\n`
      + '请检查网络或代理设置；离线构建可用 STUDYHACK_PYTHON_ARCHIVE 指定本地 tar.gz 文件。',
    );
  }
  if (!response.ok || !response.body) {
    throw new Error(
      `下载瘦 Python 失败：HTTP ${response.status}\nURL: ${PYTHON_ARCHIVE_URL}\n`
      + '请检查网络或代理设置；离线构建可用 STUDYHACK_PYTHON_ARCHIVE 指定本地 tar.gz 文件。',
    );
  }
  await pipeline(Readable.fromWeb(response.body), createWriteStream(partial));
  const written = await fileSize(partial);
  if (written !== PYTHON_DISTRIBUTION.bytes) {
    await rm(partial, { force: true });
    throw new Error(
      `瘦 Python 下载体积不符：期望 ${PYTHON_DISTRIBUTION.bytes} 字节，实际 ${written ?? 0} 字节。\nURL: ${PYTHON_ARCHIVE_URL}`,
    );
  }
  await rename(partial, destination);
}

async function ensurePythonArchive() {
  const local = process.env.STUDYHACK_PYTHON_ARCHIVE?.trim();
  if (local) {
    const size = await fileSize(local);
    if (size === null) {
      throw new Error(`STUDYHACK_PYTHON_ARCHIVE 指向的文件不存在：${local}`);
    }
    if (size !== PYTHON_DISTRIBUTION.bytes) {
      throw new Error(
        `STUDYHACK_PYTHON_ARCHIVE 体积不符：期望 ${PYTHON_DISTRIBUTION.bytes} 字节（${PYTHON_DISTRIBUTION.asset}），实际 ${size} 字节。`,
      );
    }
    return local;
  }
  const cacheDirectoryForPython = path.join(cacheDirectory, 'python');
  await mkdir(cacheDirectoryForPython, { recursive: true });
  const archive = path.join(cacheDirectoryForPython, PYTHON_DISTRIBUTION.asset);
  if ((await fileSize(archive)) === PYTHON_DISTRIBUTION.bytes) return archive;
  console.log(`[build-assets] 下载瘦 Python ${PYTHON_DISTRIBUTION.version}: ${PYTHON_ARCHIVE_URL}`);
  await downloadPythonArchive(archive);
  return archive;
}

async function stagePythonRuntime() {
  const target = path.join(outputDirectory, 'python');
  const executable = path.join(target, 'python.exe');
  if ((await fileSize(executable)) !== null) {
    console.log(`[build-assets] 复用已解压的内置 Python：${target}`);
  } else {
    const archive = await ensurePythonArchive();
    console.log(`[build-assets] 校验瘦 Python 归档 ${path.basename(archive)} sha256=${await sha256Of(archive)}`);

    const staging = path.join(outputDirectory, '.python-staging');
    await rm(staging, { recursive: true, force: true });
    await mkdir(staging, { recursive: true });
    try {
      await run(await tarBinary(), ['-xzf', archive, '-C', staging]);
      const extracted = path.join(staging, 'python');
      if ((await fileSize(path.join(extracted, 'python.exe'))) === null) {
        throw new Error(`瘦 Python 解压结果缺少 python\\python.exe：${extracted}`);
      }
      await rm(target, { recursive: true, force: true });
      await rename(extracted, target);
    } finally {
      await rm(staging, { recursive: true, force: true });
    }

    // 冻结契约 3：必须能 -m venv / -m pip，且就是 3.12。
    await run(path.join(target, 'python.exe'), [
      '-c',
      'import sys; assert sys.version_info[:2] == (3, 12), sys.version; import venv, ensurepip, pip',
    ]);
    const bytes = (await fileSize(path.join(target, 'python.exe'))) ?? 0;
    console.log(`[build-assets] 内置 Python ${PYTHON_DISTRIBUTION.version} 就绪：${await countFiles(target)} 个文件，python.exe ${megabytes(bytes)}`);
  }

  // 暂存 Python 之后立刻装服务端依赖：安装包内的自检直接用这个解释器跑，
  // 缺包会 FAIL，不能留到用户机器上再补。
  await installSidecarDependencies(executable);
}

/**
 * 用内置 Python 自己的 pip 把服务端依赖装进它自己的 site-packages。
 * 必须在构建期完成：安装后 `python_runtime` 自检（PYTHONNOUSERSITE=1）就是用这个
 * 解释器探测 fastapi/uvicorn/pydantic/yaml/multipart 的。失败即抛错让构建停下。
 */
async function installSidecarDependencies(python) {
  const options = { env: SIDECAR_PYTHON_ENV };
  if (await succeeds(python, ['-c', SIDECAR_DEPENDENCY_PROBE], options)) {
    const probe = await capture(python, ['-c', SIDECAR_DEPENDENCY_PROBE], options);
    console.log(`[build-assets] 内置 Python 服务端依赖已就绪：${probe.stdout.trim()}`);
    return;
  }

  console.log(`[build-assets] 内置 Python 安装服务端依赖（主源 ${SIDECAR_PYPI_INDEX}，回退 ${SIDECAR_PYPI_FALLBACK_INDEXES.join(' ')}）：${SIDECAR_DEPENDENCIES.join(' ')}`);
  const install = await capture(python, [...SIDECAR_PIP_ARGS, ...SIDECAR_DEPENDENCIES], options);
  for (const chunk of [install.stdout, install.stderr]) {
    const text = chunk.trim();
    if (text) console.log(text);
  }
  if (install.code !== 0) {
    throw new Error(
      `内置 Python 安装服务端依赖失败（退出码 ${install.code}）：${SIDECAR_DEPENDENCIES.join(' ')}\n`
      + `主源：${SIDECAR_PYPI_INDEX}（回退源 ${SIDECAR_PYPI_FALLBACK_INDEXES.join(' ')}）\n需装进该解释器自己的 site-packages：${python}\n`
      + `最后输出：\n${tail(`${install.stdout}\n${install.stderr}`, 1500)}`,
    );
  }

  const verify = await capture(python, ['-c', SIDECAR_DEPENDENCY_PROBE], options);
  if (verify.code !== 0) {
    throw new Error(
      `内置 Python 装完依赖后仍无法导入 fastapi/uvicorn/pydantic/yaml/multipart（退出码 ${verify.code}）：${python}\n`
      + '依赖没有落到这个解释器的 site-packages 里，安装包自检会 FAIL。\n'
      + `最后输出：\n${tail(`${verify.stdout}\n${verify.stderr}`, 1500)}`,
    );
  }
  console.log(`[build-assets] 内置 Python 服务端依赖就绪：${verify.stdout.trim()}`);
}

async function stageFfmpeg() {
  const sourceDirectory = FFMPEG_BIN_DIRECTORY.replace(/[\\/]+$/, '');
  const licenseSource = path.join(path.dirname(sourceDirectory), 'LICENSE');
  const missing = [];
  for (const name of FFMPEG_BINARIES) {
    const source = path.join(sourceDirectory, name);
    if ((await fileSize(source)) === null) missing.push(source);
  }
  if ((await fileSize(licenseSource)) === null) missing.push(licenseSource);
  if (missing.length > 0) {
    throw new Error(
      `打包所需的 ffmpeg 文件缺失：\n  ${missing.join('\n  ')}\n`
      + '请把 ffmpeg 8.0.1 essentials 发行版解压到 D:\\ffmpeg-8.0.1-essentials_build\\'
      + '（需要 bin\\ffmpeg.exe、bin\\ffprobe.exe 与发行版根目录的 LICENSE），'
      + '或用 STUDYHACK_FFMPEG_DIR 指向该发行版的 bin 目录。本脚本不内置下载源，也不会用 PATH 里的 ffmpeg 顶替。',
    );
  }

  const target = path.join(outputDirectory, 'ffmpeg');
  await rm(target, { recursive: true, force: true });
  await mkdir(path.join(target, 'bin'), { recursive: true });
  let total = 0;
  for (const name of FFMPEG_BINARIES) {
    const source = path.join(sourceDirectory, name);
    await cp(source, path.join(target, 'bin', name));
    total += (await fileSize(source)) ?? 0;
  }
  await cp(licenseSource, path.join(target, 'LICENSE'));
  console.log(`[build-assets] ffmpeg/ffprobe 就绪：${FFMPEG_BINARIES.join(', ')} 共 ${megabytes(total)} + LICENSE`);
}

if (process.argv.includes('--clean')) {
  await rm(outputDirectory, { recursive: true, force: true });
} else {
  await mkdir(outputDirectory, { recursive: true });
  await cp(path.join(desktopDirectory, 'setup'), path.join(outputDirectory, 'setup'), { recursive: true });
  await cp(path.join(desktopDirectory, 'assets'), path.join(outputDirectory, 'assets'), { recursive: true });
  // setup/index.html references assets/icon.ico relative to its own directory (build/setup/).
  const setupAssetsDirectory = path.join(outputDirectory, 'setup', 'assets');
  await mkdir(setupAssetsDirectory, { recursive: true });
  await cp(
    path.join(desktopDirectory, 'assets', 'icon.ico'),
    path.join(setupAssetsDirectory, 'icon.ico'),
  );
  await writeFile(path.join(outputDirectory, 'package.json'), JSON.stringify({ type: 'commonjs' }), 'utf8');
  await stagePythonRuntime();
  await stageFfmpeg();
}
