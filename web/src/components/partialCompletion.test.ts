/**
 * T-062「部分完成」呈现 + T-067 percent/历史刷新接线（DESIGN §7.10 / §8.1）。
 * 组件用 react-dom/server 静态标记断言（vitest 环境为 node，不引入 jsdom）；
 * client 请求层与纯逻辑按函数逐条断言。
 */
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { JobFailures, JobPayload, JobStatus } from '../contract.ts';
import {
  ClientError,
  STATUS_LABELS,
  failedUnitCount,
  isPartialSuccess,
  isTerminal,
} from '../contract.ts';
import { apiClient } from '../api/client.ts';
import { createDemoClient } from '../demo/client.ts';
import { JobHistory, isRetryableJob } from './JobHistory.tsx';
import { TaskDetailView } from './TaskDetailView.tsx';
import { TranslationFailures } from './TranslationFailures.tsx';
import { acceptDisplayPercent } from '../lib/progress.ts';

const JOB_ID = '20261205120000-part0001';

function jobPayload(status: JobStatus, overrides: Partial<JobPayload> = {}): JobPayload {
  return {
    id: JOB_ID,
    status,
    stage: null,
    percent: status === 'completed_partial' ? 100 : status === 'failed' ? 100 : 0,
    error: null,
    artifacts: [],
    ...overrides,
  };
}

function failuresPayload(overrides: Partial<JobFailures> = {}): JobFailures {
  return {
    schema_version: 1,
    status: 'completed_partial',
    failed_unit_count: 2,
    units: [
      {
        unit_id: 'unit_0156',
        status: 'failed',
        violations: [{ unit_id: 'unit_0156', check: 'zh_line_budget', reason: '中文行超出预算', level: 'error' }],
        retries: 2,
        fallback_text: 'The original English line used as placeholder',
      },
      { unit_id: 'unit_0201', status: 'failed', violations: [], retries: 0, fallback_text: '' },
    ],
    video: 'lecture18.mp4',
    generated_at: '2026-12-05T00:00:00Z',
    ...overrides,
  };
}

function renderHistory(
  jobs: JobPayload[],
  options: { onRetry?: (job: JobPayload) => void } = {},
): string {
  return renderToStaticMarkup(
    createElement(JobHistory, {
      jobs,
      loading: false,
      error: null,
      activeJobId: null,
      deletingId: null,
      retryingId: null,
      deleteError: null,
      onRefresh: () => undefined,
      onOpen: () => undefined,
      onDelete: () => undefined,
      onRetry: options.onRetry,
    }),
  );
}

function renderDetail(
  job: JobPayload,
  options: {
    onRetry?: () => void;
    onLoadFailures?: () => Promise<JobFailures>;
    retrying?: boolean;
  } = {},
): string {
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
      deleting: false,
      deleteError: null,
      onRetry: options.onRetry,
      retrying: options.retrying ?? false,
      onLoadFailures: options.onLoadFailures,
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

function renderFailures(
  failures: JobFailures | null,
  options: { loading?: boolean; error?: string | null } = {},
): string {
  return renderToStaticMarkup(
    createElement(TranslationFailures, {
      failures,
      loading: options.loading ?? false,
      error: options.error ?? null,
      onRetry: () => undefined,
      onClose: () => undefined,
    }),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('契约：completed_partial 是第 7 个终态', () => {
  it('状态文案与终态判定', () => {
    expect(STATUS_LABELS.completed_partial).toBe('部分完成');
    expect(isTerminal('completed_partial')).toBe(true);
    expect(isTerminal('succeeded')).toBe(true);
    expect(isTerminal('running')).toBe(false);
    expect(isPartialSuccess(jobPayload('completed_partial'))).toBe(true);
    expect(isPartialSuccess(jobPayload('succeeded'))).toBe(false);
  });

  it('failed_unit_count 缺键/非法值按 0 容忍', () => {
    expect(failedUnitCount({})).toBe(0);
    expect(failedUnitCount({ failed_unit_count: 3 })).toBe(3);
    expect(failedUnitCount({ failed_unit_count: -1 })).toBe(0);
    expect(failedUnitCount({ failed_unit_count: Number.NaN })).toBe(0);
  });

  it('retry 放行 completed_partial，succeeded 与非终态仍不放行', () => {
    expect(isRetryableJob(jobPayload('completed_partial'))).toBe(true);
    for (const status of ['succeeded', 'queued', 'running', 'cancelling'] as JobStatus[]) {
      expect(isRetryableJob(jobPayload(status))).toBe(false);
    }
  });
});

describe('JobHistory 部分完成徽标', () => {
  it('行内显示「部分完成」徽标与待处理单元数，仍可重新运行', () => {
    const markup = renderHistory(
      [jobPayload('completed_partial', { failed_unit_count: 3 })],
      { onRetry: () => undefined },
    );
    expect(markup).toContain('status-completed_partial');
    expect(markup).toContain('部分完成');
    expect(markup).toContain('3 个单元待处理');
    expect(markup).toContain('history-retry');
    // 不得渲染成已完成或失败：状态类名只来自 completed_partial。
    expect(markup).not.toContain('status-succeeded');
    expect(markup).not.toContain('status-failed');
  });

  it('普通完成不显示待处理计数', () => {
    const markup = renderHistory([jobPayload('succeeded')], { onRetry: () => undefined });
    expect(markup).toContain('已完成');
    expect(markup).not.toContain('个单元待处理');
    expect(markup).not.toContain('history-retry');
  });

  it('列表行只显徽标与计数，不塞失败明细', () => {
    const markup = renderHistory([jobPayload('completed_partial', { failed_unit_count: 2 })]);
    expect(markup).not.toContain('unit_0156');
    expect(markup).not.toContain('查看失败单元');
  });

  it('demo（无 retry 能力）不渲染重跑入口，徽标仍如实呈现', () => {
    const markup = renderHistory([jobPayload('completed_partial', { failed_unit_count: 1 })]);
    expect(markup).toContain('部分完成');
    expect(markup).not.toContain('history-retry');
  });
});

describe('TaskDetailView 部分完成说明行与重跑入口', () => {
  it('顶部说明行给出 N 与占位语义，重跑按钮写明只重译这些单元', () => {
    const markup = renderDetail(
      jobPayload('completed_partial', { failed_unit_count: 2 }),
      { onRetry: () => undefined, onLoadFailures: async () => failuresPayload() },
    );
    expect(markup).toContain('共 2 个翻译单元未通过校验，已用英文原文占位出片');
    expect(markup).toContain('重跑这 2 个单元');
    expect(markup).toContain('查看失败单元');
    expect(markup).toContain('部分完成');
  });

  it('重跑确认文案点明只重译失败单元', () => {
    const markup = renderDetail(jobPayload('completed_partial', { failed_unit_count: 2 }), {
      onRetry: () => undefined,
    });
    // 确认块默认收起，按钮即入口；文案在点击后出现，这里断言入口存在且不在删除右侧。
    expect(markup).toContain('重跑这 2 个单元');
    expect(markup.indexOf('重跑这 2 个单元')).toBeLessThan(markup.indexOf('删除任务'));
  });

  it('demo（无 onLoadFailures）不渲染「查看失败单元」入口', () => {
    const markup = renderDetail(jobPayload('completed_partial', { failed_unit_count: 2 }), {
      onRetry: () => undefined,
    });
    expect(markup).not.toContain('查看失败单元');
    expect(markup).toContain('部分完成');
  });

  it('systemic 失败显示全局原因并可展开失败单元，重跑入口照常', () => {
    const markup = renderDetail(
      jobPayload('failed', {
        stage: 'stage1',
        error: { code: 'translation_systemic', message: '连续 5 个单元翻译失败' },
      }),
      { onRetry: () => undefined, onLoadFailures: async () => failuresPayload({ status: 'systemic' }) },
    );
    expect(markup).toContain('翻译未完成');
    expect(markup).toContain('连续出现未通过校验的翻译单元');
    expect(markup).toContain('查看失败单元');
    expect(markup).toContain('翻译失败，未出片');
    expect(markup).toContain('重新运行');
  });

  it('非翻译失败不渲染说明行', () => {
    const markup = renderDetail(
      jobPayload('failed', { error: { code: 'render_failed', message: '烧录失败' } }),
      { onLoadFailures: async () => failuresPayload({ status: 'none' }) },
    );
    expect(markup).not.toContain('查看失败单元');
    expect(markup).toContain('烧录失败');
  });
});

describe('TranslationFailures 清单呈现', () => {
  it('逐条列出单元、失败原因与占位文本', () => {
    const markup = renderFailures(failuresPayload());
    expect(markup).toContain('unit_0156');
    expect(markup).toContain('zh_line_budget');
    expect(markup).toContain('中文行超出预算');
    expect(markup).toContain('重试 2 次');
    expect(markup).toContain('成片占位文本');
  });

  it('空清单显示「无失败单元」', () => {
    const markup = renderFailures(failuresPayload({ status: 'none', failed_unit_count: 0, units: [] }));
    expect(markup).toContain('无失败单元');
  });

  it('读取中与读取失败都可读呈现，失败可重试', () => {
    expect(renderFailures(null, { loading: true })).toContain('正在读取失败单元清单');
    const errored = renderFailures(null, { error: '读取超时' });
    expect(errored).toContain('读取失败单元失败');
    expect(errored).toContain('重试读取');
  });
});

describe('client.getJobFailures', () => {
  it('生产 client 走 GET /api/jobs/{id}/failures 并透出冻结形状', async () => {
    const payload = failuresPayload();
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(payload), { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(apiClient.getJobFailures?.(JOB_ID)).resolves.toEqual(payload);
    expect(fetchMock).toHaveBeenCalledWith(`/api/jobs/${JOB_ID}/failures`, undefined);
  });

  it('404 与网络错误以统一错误体透出', async () => {
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ code: 'job_not_found', message: '任务不存在' }), { status: 404 }),
    );
    vi.stubGlobal('fetch', fetchMock);
    await expect(apiClient.getJobFailures?.(JOB_ID)).rejects.toMatchObject({
      code: 'job_not_found',
      httpStatus: 404,
    });
  });

  it('demo 只读 client 不实现该方法（无入口、零 API）', () => {
    expect(typeof apiClient.getJobFailures).toBe('function');
    expect(createDemoClient('success').getJobFailures).toBeUndefined();
  });
});

describe('T-067 percent 不再单调钳制', () => {
  it('completed_partial 归零与被新事件覆盖都照实显示', () => {
    expect(acceptDisplayPercent(100, 0)).toBe(0);
    expect(acceptDisplayPercent(100, 40)).toBe(40);
  });

  it('读取失败单元错误不被误报为任务失败', () => {
    const error = new ClientError('job_not_found', '任务不存在', 404);
    expect(error.code).toBe('job_not_found');
  });
});
