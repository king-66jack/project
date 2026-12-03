/**
 * 任务库刷新口径（T-067）：页面可见才拉取；可见且还有未结束任务时轮询。
 * 纯判定函数，定时器与 visibilitychange 订阅留在 App。
 */
import { describe, expect, it } from 'vitest';
import type { JobPayload, JobStatus } from '../contract.ts';
import {
  HISTORY_REFRESH_INTERVAL_MS,
  hasUnfinishedJob,
  shouldPollHistory,
  shouldRefreshOnVisible,
} from './historyRefresh.ts';

function job(status: JobStatus, id = 'job-1'): JobPayload {
  return { id, status, stage: null, percent: 0, error: null, artifacts: [], failed_unit_count: 0 };
}

describe('HISTORY_REFRESH_INTERVAL_MS', () => {
  it('轮询间隔为 30s（T-067 冻结建议值）', () => {
    expect(HISTORY_REFRESH_INTERVAL_MS).toBe(30_000);
  });
});

describe('hasUnfinishedJob', () => {
  it('排队/生成/取消中都算未结束', () => {
    expect(hasUnfinishedJob([job('queued')])).toBe(true);
    expect(hasUnfinishedJob([job('running')])).toBe(true);
    expect(hasUnfinishedJob([job('cancelling')])).toBe(true);
  });

  it('全部终态（含部分完成）时无未结束任务', () => {
    expect(hasUnfinishedJob([job('succeeded'), job('failed', 'job-2'), job('cancelled', 'job-3')])).toBe(false);
    expect(hasUnfinishedJob([job('completed_partial')])).toBe(false);
  });

  it('列表未加载时按无任务处理', () => {
    expect(hasUnfinishedJob(null)).toBe(false);
    expect(hasUnfinishedJob([])).toBe(false);
  });
});

describe('shouldPollHistory', () => {
  it('页面可见且仍有未结束任务才轮询', () => {
    expect(shouldPollHistory(false, [job('running')])).toBe(true);
  });

  it('页面隐藏不发请求', () => {
    expect(shouldPollHistory(true, [job('running')])).toBe(false);
  });

  it('列表全是终态时跳过无意义轮询', () => {
    expect(shouldPollHistory(false, [job('succeeded')])).toBe(false);
  });
});

describe('shouldRefreshOnVisible', () => {
  it('重新可见即拉取一次；转入后台不拉取', () => {
    expect(shouldRefreshOnVisible(false)).toBe(true);
    expect(shouldRefreshOnVisible(true)).toBe(false);
  });
});
