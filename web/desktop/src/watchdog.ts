import { spawn } from 'node:child_process';
import { rm } from 'node:fs/promises';

const [parentArgument, sidecarArgument, temporaryDirectory] = process.argv.slice(2);

function validPid(value: string | undefined): value is string {
  return !!value && /^\d+$/.test(value) && Number(value) > 0;
}

function isAlive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch (error) {
    return (error as NodeJS.ErrnoException).code === 'EPERM';
  }
}

function terminateTree(pid: number): Promise<void> {
  return new Promise((resolve, reject) => {
    const killer = spawn('taskkill', ['/PID', String(pid), '/T', '/F'], {
      windowsHide: true,
      stdio: 'ignore',
    });
    const timeout = setTimeout(() => {
      killer.kill();
      reject(new Error('watchdog taskkill timed out'));
    }, 10_000);
    killer.once('error', (error) => {
      clearTimeout(timeout);
      reject(error);
    });
    killer.once('close', (code) => {
      clearTimeout(timeout);
      if (code === 0 || code === 128) resolve();
      else reject(new Error(`watchdog taskkill exited with ${code}`));
    });
  });
}

if (!validPid(parentArgument) || !validPid(sidecarArgument)) process.exit(1);

const parentPid = Number(parentArgument);
const sidecarPid = Number(sidecarArgument);
let finishing = false;

process.on('SIGTERM', () => process.exit(0));
process.on('SIGINT', () => process.exit(0));

const monitor = setInterval(() => {
  if (finishing || isAlive(parentPid)) return;
  finishing = true;
  clearInterval(monitor);
  void terminateTree(sidecarPid)
    .catch(() => undefined)
    .finally(async () => {
      if (temporaryDirectory) await rm(temporaryDirectory, { recursive: true, force: true }).catch(() => undefined);
      process.exit(0);
    });
}, 300);
