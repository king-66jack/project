/**
 * 失败单元清单的呈现口径（DESIGN §7.10 / §5.19）。
 * 服务端 `violations[]` 是审计结构 `{unit_id,check,reason,level,…}`，前端只做容错读取，
 * 不解释业务语义、不据此外推结论；读取不到明细时退回一句中性说明，不显示原始 JSON。
 */
import type { FailureUnit, JobFailures } from '../contract.ts';

/** 单条失败原因：`check` 是校验项代码（可空），`reason` 是给人看的一句话。 */
export interface FailureReason {
  check: string | null;
  reason: string;
}

const UNKNOWN_REASON = '未通过翻译校验（服务端未提供原因）';

function readString(record: Record<string, unknown>, key: string): string | null {
  const value = record[key];
  return typeof value === 'string' && value.trim() !== '' ? value.trim() : null;
}

/** 容错读取一条 violation：字符串、`{reason|message, check|code}` 对象都接受。 */
export function describeFailureReason(violation: unknown): FailureReason {
  if (typeof violation === 'string' && violation.trim() !== '') {
    return { check: null, reason: violation.trim() };
  }
  if (violation && typeof violation === 'object') {
    const record = violation as Record<string, unknown>;
    const check = readString(record, 'check') ?? readString(record, 'code');
    const reason = readString(record, 'reason') ?? readString(record, 'message');
    if (reason) return { check, reason };
    if (check) return { check, reason: UNKNOWN_REASON };
  }
  return { check: null, reason: UNKNOWN_REASON };
}

/** 单元的全部失败原因；空数组代表「没有可读明细」，由 UI 用中性说明兜底。 */
export function describeFailureReasons(unit: Pick<FailureUnit, 'violations'>): FailureReason[] {
  if (!Array.isArray(unit.violations)) return [];
  return unit.violations.map(describeFailureReason);
}

/** 占位文本用于列表行预览：压成一行并限长，完整内容由 `title` 提供。 */
export function previewFallbackText(text: string, limit = 120): string {
  const flat = text.replace(/\s+/g, ' ').trim();
  if (flat === '') return '（该单元原文为空）';
  return flat.length <= limit ? flat : `${flat.slice(0, limit)}…`;
}

/**
 * 清单的可用判定：`status:"none"` 或 `units` 为空都按「无失败单元」呈现（§7.10 兜底形状）。
 * 不把缺失数据当失败，避免把「读不到明细」误报成「有单元没翻译」。
 */
export function hasFailedUnits(failures: JobFailures | null): boolean {
  if (!failures) return false;
  return failures.status !== 'none' && failures.units.length > 0;
}

/** 清单里可读的失败单元数：优先 `units` 长度，退到 `failed_unit_count`。 */
export function failureListCount(failures: JobFailures | null): number {
  if (!failures) return 0;
  if (failures.units.length > 0) return failures.units.length;
  const count = failures.failed_unit_count;
  return typeof count === 'number' && Number.isFinite(count) && count > 0 ? Math.floor(count) : 0;
}
