/**
 * 任务动作反馈口径（T-068 界面缺陷修复，DESIGN §7.8 / §8.1）。
 * 三条判断只用 payload 与服务端错误体的既有字段，不新增契约、不改服务端：
 * 1. 重跑的 409 有两种语义——「已在队列」（正常排队）与「确实在跑/已完成」（真错误）；
 * 2. 任务一推进，上一轮失败留下的通知与失败单元就不再代表当前状态；
 * 3. 翻译缓存整片作废时给出「全量重译」说明——payload 没有总单元数，不编造数字。
 */
import type { JobPayload } from '../contract.ts';
import { ClientError, failedUnitCount, isTerminal } from '../contract.ts';

/** 状态提示（成功色系）：与 ErrorState 的报错形状分开，说明「事情其实在正常推进」。 */
export interface StatusNote {
  title: string;
  message: string;
}

/**
 * `POST /api/jobs/{id}/retry` 的 409（DESIGN §7.8 错误体 `{code,message}`）。
 * 服务端对已在队列的任务回 `job <id> is queued, retry needs failed/cancelled/completed_partial`：
 * 这是「已经排上了」的正常状态，不该当报错弹；running/succeeded 才是真冲突。
 */
export function isQueuedRetryConflict(error: unknown): boolean {
  if (!(error instanceof ClientError)) return false;
  if (error.code !== 'job_not_retryable' && error.httpStatus !== 409) return false;
  return /\bqueued\b/i.test(error.message);
}

/** 已在队列的提示文案：不重复服务端英文消息，也不出现任务 id 与任何路径。 */
export const QUEUED_RETRY_NOTE: StatusNote = {
  title: '已重新排队',
  message: '任务已在队列中，排在正在运行的任务后面；前一个任务结束后会自动开始，不需要再点一次重跑。',
};

/** 反馈是否仍代表当前任务：只有失败/部分完成这两个终态有资格保留失败反馈。 */
export function keepsFailureFeedback(job: Pick<JobPayload, 'status'> | null): boolean {
  if (!job) return false;
  return job.status === 'failed' || job.status === 'completed_partial';
}

/**
 * 本次运行是否为「重跑」：只由前端观测到的「终态 → 运行中」翻转判定，不猜服务端缓存状态。
 * partial=上一轮只差失败单元（重跑只补译这些单元）；full=其余重跑（翻译可能整片重来）。
 */
export type RerunIntent = 'full' | 'partial';

/** 从被重跑的任务推断重译范围（服务端重跑后会把 failed_unit_count 清零，故只信翻转前的快照）。 */
export function rerunIntentOf(target: Pick<JobPayload, 'status' | 'failed_unit_count'>): RerunIntent {
  return target.status === 'completed_partial' && failedUnitCount(target) > 0 ? 'partial' : 'full';
}

/**
 * 是否正在全量重译（详情页顶部说明行的唯一判定）：
 * 任务未结束、当前 stage 是 stage1（语义切分与翻译同属该 stage）、且这一轮是整片重跑。
 * 首次运行没有「旧译文」可谈，部分完成的重跑只补译失败单元，两者都不出说明行。
 */
export function isFullRetranslationInFlight(
  job: JobPayload | null,
  rerun: RerunIntent | null,
): boolean {
  if (!job || rerun !== 'full') return false;
  if (isTerminal(job.status)) return false;
  return job.stage === 'stage1';
}

/** 全量重译说明：不给单元数（payload 无总数），只说明原因、范围与大致耗时。 */
export const FULL_RETRANSLATION_NOTE: StatusNote = {
  title: '翻译缓存已作废，本次全量重译',
  message:
    '先前译好的单元无法继续沿用（通常是程序更新后翻译规则变化），整片会从第一个单元重新翻译，大约需要一小时；期间进度会持续推进，不需要重新创建任务。',
};
