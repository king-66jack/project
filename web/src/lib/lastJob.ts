/**
 * 刷新恢复持久化（SPEC §5 / DESIGN §8.1）：localStorage 键 `studyhack.last_job_id`（冻结）。
 * 仅生产模式调用；demo 只读演示不读写该键（DESIGN §8.2）。
 * 存取包 try/catch：隐私模式/禁用 storage 时静默降级为“无恢复”，不影响主流程。
 */
import { LAST_JOB_ID_KEY } from '../contract.ts';

export function readLastJobId(): string | null {
  try {
    const value = window.localStorage.getItem(LAST_JOB_ID_KEY);
    return value && value.trim() !== '' ? value : null;
  } catch {
    return null;
  }
}

export function writeLastJobId(id: string): void {
  try {
    window.localStorage.setItem(LAST_JOB_ID_KEY, id);
  } catch {
    // storage 不可用时仅放弃刷新恢复，不阻断任务创建
  }
}

export function clearLastJobId(): void {
  try {
    window.localStorage.removeItem(LAST_JOB_ID_KEY);
  } catch {
    // 同上，静默降级
  }
}

/**
 * 历史时间展示：后端 payload 无 created_at 字段（T-015 实际实现），
 * 以 job id 的时间戳前缀（server new_job_id：YYYYMMDDHHMMSS-hex8，本机时区）推导。
 * 不匹配前缀时返回 null，由 UI 回落为仅展示 id。
 */
export function jobIdTimeLabel(id: string): string | null {
  const m = /^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})-/.exec(id);
  if (!m) return null;
  const [, y, mo, d, h, mi, s] = m;
  const date = new Date(Number(y), Number(mo) - 1, Number(d), Number(h), Number(mi), Number(s));
  if (Number.isNaN(date.getTime())) return null;
  return `${y}-${mo}-${d} ${h}:${mi}:${s}`;
}