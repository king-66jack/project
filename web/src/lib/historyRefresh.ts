/**
 * 任务库列表的刷新口径（T-067，DESIGN §7.7 / §8.1）。
 * SSE 只服务于当前打开的任务；任务库本身靠轻量拉取：页面重新可见时立刻拉一次，
 * 可见且列表里仍有未结束任务时按固定间隔静默拉取。不新建第二条 SSE 通道、不加依赖。
 */
import type { JobPayload } from '../contract.ts';
import { isTerminal } from '../contract.ts';

/** 静默轮询间隔：30s（T-067 冻结建议值）。 */
export const HISTORY_REFRESH_INTERVAL_MS = 30_000;

/** 列表里是否还有未结束任务（排队/生成/取消中）。 */
export function hasUnfinishedJob(jobs: JobPayload[] | null | undefined): boolean {
  return Boolean(jobs?.some((job) => !isTerminal(job.status)));
}

/**
 * 定时轮询是否该拉取：页面隐藏时不发请求；列表全是终态时也没有新状态可等，
 * 同样跳过，避免无意义的重复拉取。
 */
export function shouldPollHistory(
  hidden: boolean,
  jobs: JobPayload[] | null | undefined,
): boolean {
  if (hidden) return false;
  return hasUnfinishedJob(jobs);
}

/** 页面从后台回到前台时是否立刻拉取一次（可见即拉取，不等下一个轮询周期）。 */
export function shouldRefreshOnVisible(hidden: boolean): boolean {
  return !hidden;
}

/**
 * 详情页轮询口径（T-068）：与列表共用同一间隔与「隐藏不发请求」两条约束，
 * 但**不复用** `shouldPollHistory` 的「还有未结束任务才拉」判定——
 * 列表里能看到未结束任务，详情页只有一个 id；被打开的任务可能刚在别处被重跑，
 * 详情页若因当前是终态就停轮询，就会永远定格在旧的失败状态（本次修的缺陷）。
 */
export function shouldPollDetail(hidden: boolean, jobId: string | null): boolean {
  if (hidden) return false;
  return jobId !== null;
}
