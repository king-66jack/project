/**
 * T-068 详情页四个界面缺陷的定向测试（DESIGN §7.8 / §7.10 / §8.1）。
 * 覆盖：①详情页轮询触发口径 ②409-queued 按状态提示 ③推进后旧失败反馈失效
 * ④全量重译说明（不编造单元数）。组件用 react-dom/server 静态标记断言
 * （vitest 环境为 node，不引入 jsdom），判定逻辑按纯函数逐条断言。
 */
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';
import type { JobPayload, JobStatus } from '../contract.ts';
import { ClientError } from '../contract.ts';
import {
  FULL_RETRANSLATION_NOTE,
  QUEUED_RETRY_NOTE,
  isFullRetranslationInFlight,
  isQueuedRetryConflict,
  keepsFailureFeedback,
  rerunIntentOf,
} from './jobFeedback.ts';
import type { RerunIntent, StatusNote } from './jobFeedback.ts';
import {
  HISTORY_REFRESH_INTERVAL_MS,
  shouldPollDetail,
  shouldPollHistory,
} from './historyRefresh.ts';
import { JobHistory } from '../components/JobHistory.tsx';
import { TaskDetailView } from '../components/TaskDetailView.tsx';

const JOB_ID = '20261205120000-detail01';

function jobPayload(status: JobStatus, overrides: Partial<JobPayload> = {}): JobPayload {
  return {
    id: JOB_ID,
    status,
    stage: null,
    percent: 0,
    error: null,
    artifacts: [],
    ...overrides,
  };
}

interface DetailOptions {
  retryNotice?: StatusNote | null;
  rerun?: RerunIntent | null;
  onRefresh?: () => void;
  refreshError?: string | null;
  deleting?: boolean;
}

function renderDetail(job: JobPayload, options: DetailOptions = {}) {
  return renderToStaticMarkup(
    createElement(TaskDetailView, {
      job,
      loading: false,
      error: null,
      demoMode: false,
      backLabel: '返回任务库',
      displayPercent: job.percent,
      cues: null,
      srtLoading: false,
      srtError: null,
      sseError: null,
      cancelRequesting: false,
      cancelError: null,
      deleting: options.deleting ?? false,
      deleteError: null,
      onRetry: () => undefined,
      retrying: false,
      onLoadFailures: () => Promise.reject(new Error('not used')),
      retryNotice: options.retryNotice ?? null,
      rerun: options.rerun ?? null,
      onRefresh: options.onRefresh,
      refreshError: options.refreshError ?? null,
      onBack: () => undefined,
      onRestart: () => undefined,
      onRetryDetail: () => undefined,
      onRetrySrt: () => undefined,
      onConfirmCancel: () => undefined,
      onReconnect: () => undefined,
      onDelete: () => undefined,
      resolveUrl: () => '',
    }),
  );
}

function renderHistory(options: { retryNotice?: StatusNote | null; deleteError?: { title: string; code: string | null; message: string } | null } = {}) {
  return renderToStaticMarkup(
    createElement(JobHistory, {
      jobs: [jobPayload('failed', { stage: 'stage1', percent: 100 })],
      loading: false,
      error: null,
      activeJobId: null,
      deletingId: null,
      retryingId: null,
      deleteError: options.deleteError ?? null,
      retryNotice: options.retryNotice ?? null,
      onRefresh: () => undefined,
      onOpen: () => undefined,
      onDelete: () => undefined,
      onRetry: () => undefined,
    }),
  );
}

describe('缺陷 1：详情页轮询触发', () => {
  it('与列表同一个 30s 节奏', () => {
    expect(HISTORY_REFRESH_INTERVAL_MS).toBe(30_000);
  });

  it('详情页只要可见且已知任务就轮询，终态也不例外', () => {
    // 缺陷根因：任务失败（终态）后在列表被重跑，详情页必须靠轮询才能看到新状态。
    const failed = jobPayload('failed', { stage: 'render', percent: 100 });
    expect(shouldPollHistory(false, [failed])).toBe(false); // 列表口径：无未结束任务就不拉
    expect(shouldPollDetail(false, failed.id)).toBe(true); // 详情口径：终态也要拉
  });

  it('页面隐藏或任务 id 未知时不发请求', () => {
    expect(shouldPollDetail(true, JOB_ID)).toBe(false);
    expect(shouldPollDetail(false, null)).toBe(false);
  });

  it('提供手动刷新入口时渲染「刷新状态」按钮，并且按钮在非终态也可用', () => {
    const running = jobPayload('running', { stage: 'stage1', percent: 20 });
    expect(renderDetail(running, { onRefresh: () => undefined })).toContain('刷新状态');
    expect(renderDetail(running)).not.toContain('刷新状态');
  });

  it('刷新失败只占一行说明，不替换页面主体', () => {
    const markup = renderDetail(jobPayload('running', { stage: 'stage1', percent: 20 }), {
      onRefresh: () => undefined,
      refreshError: '刷新失败：无法连接后端服务。稍后会自动重试。',
    });
    expect(markup).toContain('刷新失败');
    expect(markup).toContain('处理进度'); // 进度区仍在，没有被 ErrorState 顶掉
  });
});

describe('缺陷 2：409 已在队列按正常状态提示', () => {
  it('服务端 queued 语义识别为状态提示，running 语义仍是报错', () => {
    expect(isQueuedRetryConflict(new ClientError(
      'job_not_retryable',
      `job ${JOB_ID} is queued, retry needs failed/cancelled/completed_partial`,
      409,
    ))).toBe(true);
    expect(isQueuedRetryConflict(new ClientError(
      'job_not_retryable',
      `job ${JOB_ID} is running, retry needs failed/cancelled/completed_partial`,
      409,
    ))).toBe(false);
    expect(isQueuedRetryConflict(new ClientError('job_not_retryable', 'succeeded', 409))).toBe(false);
    expect(isQueuedRetryConflict(new ClientError('job_not_found', 'job not found', 404))).toBe(false);
    expect(isQueuedRetryConflict(new Error('is queued'))).toBe(false);
  });

  it('提示文案面向普通用户：说清已排队与接下来会怎样，不带服务端原话与任务 id', () => {
    expect(QUEUED_RETRY_NOTE.title).toBe('已重新排队');
    expect(QUEUED_RETRY_NOTE.message).toContain('排在');
    expect(QUEUED_RETRY_NOTE.message).not.toContain('retry needs');
    expect(QUEUED_RETRY_NOTE.message).not.toContain(JOB_ID);
    expect(QUEUED_RETRY_NOTE.message).not.toMatch(/[A-Za-z]:\\/);
  });

  it('列表与详情用成功色系说明行呈现，不弹错误条', () => {
    const history = renderHistory({ retryNotice: QUEUED_RETRY_NOTE });
    expect(history).toContain('已重新排队');
    expect(history).toContain('translation-notice');
    expect(history).not.toContain('任务当前不可重新运行');

    const detail = renderDetail(jobPayload('queued', { stage: null, percent: 0 }), {
      retryNotice: QUEUED_RETRY_NOTE,
    });
    expect(detail).toContain('已重新排队');
    expect(detail).toContain('translation-notice');
    expect(detail).not.toContain('任务当前不可重新运行');
  });

  it('真 409（running）仍保留报错样式', () => {
    const markup = renderHistory({
      deleteError: {
        title: '任务当前不可重新运行（409）',
        code: 'job_not_retryable',
        message: '任务仅失败或已取消时可重新运行。',
      },
    });
    expect(markup).toContain('任务当前不可重新运行');
    expect(markup).not.toContain('已重新排队');
  });
});

describe('缺陷 3：任务推进后旧失败反馈失效', () => {
  it('只有失败/部分完成两个终态保留失败反馈', () => {
    const cases: Array<[JobStatus, boolean]> = [
      ['failed', true],
      ['completed_partial', true],
      ['queued', false],
      ['running', false],
      ['cancelling', false],
      ['succeeded', false],
      ['cancelled', false],
    ];
    for (const [status, expected] of cases) {
      expect(keepsFailureFeedback({ status })).toBe(expected);
    }
    expect(keepsFailureFeedback(null)).toBe(false);
  });

  it('同一任务状态推进后，失败横幅与失败单元入口一起消失', () => {
    const partial = jobPayload('completed_partial', {
      stage: null,
      percent: 100,
      failed_unit_count: 2,
    });
    const before = renderDetail(partial);
    expect(before).toContain('部分完成');
    expect(before).toContain('查看失败单元');

    const rerunning = renderDetail({ ...partial, status: 'running', stage: 'stage1', percent: 12, failed_unit_count: 0 });
    expect(rerunning).not.toContain('部分完成');
    expect(rerunning).not.toContain('查看失败单元');
  });
});

describe('缺陷 4：翻译缓存作废要说明清楚', () => {
  it('重跑意图按上一轮快照推断（服务端重跑会清空 failed_unit_count）', () => {
    expect(rerunIntentOf({ status: 'completed_partial', failed_unit_count: 3 })).toBe('partial');
    expect(rerunIntentOf({ status: 'completed_partial', failed_unit_count: 0 })).toBe('full');
    expect(rerunIntentOf({ status: 'failed', failed_unit_count: 0 })).toBe('full');
    expect(rerunIntentOf({ status: 'cancelled', failed_unit_count: 0 })).toBe('full');
  });

  it('只在整片重跑且当前处在翻译阶段时给全量重译说明', () => {
    const stage1 = jobPayload('running', { stage: 'stage1', percent: 22 });
    expect(isFullRetranslationInFlight(stage1, 'full')).toBe(true);
    expect(isFullRetranslationInFlight(stage1, 'partial')).toBe(false);
    expect(isFullRetranslationInFlight(stage1, null)).toBe(false);
    expect(isFullRetranslationInFlight(jobPayload('running', { stage: 'tts' }), 'full')).toBe(false);
    expect(isFullRetranslationInFlight(jobPayload('queued', { stage: null }), 'full')).toBe(false);
    expect(isFullRetranslationInFlight(jobPayload('failed', { stage: 'stage1' }), 'full')).toBe(false);
    expect(isFullRetranslationInFlight(null, 'full')).toBe(false);
  });

  it('说明行明说缓存已作废与大致耗时，但不编造单元数', () => {
    const markup = renderDetail(jobPayload('running', { stage: 'stage1', percent: 22 }), { rerun: 'full' });
    expect(markup).toContain('翻译缓存已作废');
    expect(markup).toContain('全量重译');
    expect(markup).toContain('一小时');
    expect(FULL_RETRANSLATION_NOTE.message).not.toMatch(/\d+\s*个单元/);
    expect(FULL_RETRANSLATION_NOTE.message).not.toMatch(/[A-Za-z]:\\/);
  });

  it('首次运行与局部补译都不出现该说明行', () => {
    const firstRun = renderDetail(jobPayload('running', { stage: 'stage1', percent: 22 }), { rerun: null });
    expect(firstRun).not.toContain('翻译缓存已作废');
    const partialRerun = renderDetail(jobPayload('running', { stage: 'stage1', percent: 22 }), { rerun: 'partial' });
    expect(partialRerun).not.toContain('翻译缓存已作废');
  });

  it('重跑确认文案不再只说「沿用缓存」', () => {
    const failed = jobPayload('failed', { stage: 'stage1', percent: 100, error: { code: 'translation_failed', message: '翻译失败' } });
    const markup = renderDetail(failed);
    expect(markup).toContain('全量重译');
  });
});
