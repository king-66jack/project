/**
 * 失败/取消任务「重新运行」入口（T-046，DESIGN §7.8 / §8.1）。
 * 组件渲染用 react-dom/server 静态标记（vitest 环境为 node，不引入 jsdom 依赖）；
 * 二次确认语义、409/404 文案与 client 请求层都是纯逻辑，逐条断言。
 */
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { JobPayload, JobStatus } from '../contract.ts';
import { ClientError } from '../contract.ts';
import { apiClient } from '../api/client.ts';
import { createDemoClient } from '../demo/client.ts';
import {
  JobHistory,
  NO_HISTORY_CONFIRM,
  describeRetryError,
  isRetryableJob,
  resolveHistoryConfirm,
  toggleHistoryConfirm,
} from './JobHistory.tsx';
import { TaskDetailView } from './TaskDetailView.tsx';

const JOB_ID = '20261202153000-abc12345';

function jobPayload(status: JobStatus, overrides: Partial<JobPayload> = {}): JobPayload {
  return {
    id: JOB_ID,
    status,
    stage: status === 'failed' ? 'render' : null,
    percent: status === 'succeeded' ? 100 : status === 'failed' ? 100 : 0,
    error: status === 'failed' ? { code: 'render_failed', message: '烧录阶段失败' } : null,
    artifacts: [],
    ...overrides,
  };
}

function renderHistory(
  jobs: JobPayload[],
  options: {
    error?: string | null;
    retryingId?: string | null;
    deleteError?: { title: string; code: string | null; message: string } | null;
    onRetry?: (job: JobPayload) => void;
  } = {},
): string {
  return renderToStaticMarkup(
    createElement(JobHistory, {
      jobs,
      loading: false,
      error: options.error ?? null,
      activeJobId: null,
      deletingId: null,
      retryingId: options.retryingId ?? null,
      deleteError: options.deleteError ?? null,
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
    retrying?: boolean;
    deleteError?: { title: string; code: string | null; message: string } | null;
    onRetry?: () => void;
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
      deleteError: options.deleteError ?? null,
      onRetry: options.onRetry,
      retrying: options.retrying ?? false,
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

const RETRY_BUTTON = /<button[^>]*class="history-retry"[^>]*>/;

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('isRetryableJob', () => {
  it('仅 failed / cancelled 可重新运行', () => {
    expect(isRetryableJob(jobPayload('failed'))).toBe(true);
    expect(isRetryableJob(jobPayload('cancelled'))).toBe(true);
  });

  it('succeeded 与全部非终态不可重新运行', () => {
    for (const status of ['succeeded', 'queued', 'running', 'cancelling'] as JobStatus[]) {
      expect(isRetryableJob(jobPayload(status))).toBe(false);
    }
  });
});

describe('JobHistory 行内「重新运行」', () => {
  it('failed 与 cancelled 行渲染入口', () => {
    const markup = renderHistory([jobPayload('failed'), jobPayload('cancelled', { id: '20261202153001-def67890' })], {
      onRetry: () => undefined,
    });
    expect(markup.match(/重新运行/g)?.length).toBeGreaterThanOrEqual(2);
    expect(markup).toContain('aria-label="重新运行任务 20261202153000-abc12345"');
    expect(markup).toContain('aria-label="重新运行任务 20261202153001-def67890"');
  });

  it('succeeded 与非终态行不渲染入口', () => {
    for (const status of ['succeeded', 'queued', 'running', 'cancelling'] as JobStatus[]) {
      const markup = renderHistory([jobPayload(status)], { onRetry: () => undefined });
      expect(markup).not.toContain('重新运行');
      expect(markup).not.toContain('history-retry');
    }
  });

  it('没有 retryJob 能力（demo）时不渲染入口', () => {
    const markup = renderHistory([jobPayload('failed')]);
    expect(markup).not.toContain('重新运行');
  });

  it('刷新列表的「重试」与「重新运行」文案不冲突', () => {
    const markup = renderHistory([jobPayload('failed')], {
      error: '读取历史任务失败',
      onRetry: () => undefined,
    });
    expect(markup).toContain('>重试</button>');
    expect(markup).toContain('重新运行');
    expect(markup).not.toContain('>重新运行</button>');
  });

  it('请求进行中禁用全部「重新运行」键', () => {
    const markup = renderHistory([jobPayload('failed')], {
      retryingId: JOB_ID,
      onRetry: () => undefined,
    });
    const retryButton = markup.match(RETRY_BUTTON)?.[0] ?? '';
    expect(retryButton).toContain('disabled');
    expect(markup).toContain('重新运行中…');
  });
});

describe('二次确认：确认才调用，取消不发请求', () => {
  it('打开重跑确认时清空删除确认，反之亦然', () => {
    const retryOpen = toggleHistoryConfirm(NO_HISTORY_CONFIRM, 'retry', JOB_ID);
    expect(retryOpen).toEqual({ deleteId: null, retryId: JOB_ID });

    const deleteOpen = toggleHistoryConfirm(retryOpen, 'delete', JOB_ID);
    expect(deleteOpen).toEqual({ deleteId: JOB_ID, retryId: null });

    const retryReopened = toggleHistoryConfirm(deleteOpen, 'retry', JOB_ID);
    expect(retryReopened).toEqual({ deleteId: null, retryId: JOB_ID });
  });

  it('确认态检测：只有确认块对应该任务才产出动作', () => {
    const opened = toggleHistoryConfirm(NO_HISTORY_CONFIRM, 'retry', JOB_ID);
    expect(resolveHistoryConfirm(opened, 'retry', JOB_ID)).toBe('retry');
    expect(resolveHistoryConfirm(opened, 'retry', '20261202153001-def67890')).toBeNull();
    expect(resolveHistoryConfirm(opened, 'delete', JOB_ID)).toBeNull();
    expect(resolveHistoryConfirm(NO_HISTORY_CONFIRM, 'retry', JOB_ID)).toBeNull();
  });

  it('确认后触发重跑；再次点击取消后不触发', () => {
    const onRetry = vi.fn();
    const opened = toggleHistoryConfirm(NO_HISTORY_CONFIRM, 'retry', JOB_ID);
    if (resolveHistoryConfirm(opened, 'retry', JOB_ID) === 'retry') onRetry(JOB_ID);
    expect(onRetry).toHaveBeenCalledTimes(1);

    const cancelled = toggleHistoryConfirm(opened, 'retry', JOB_ID);
    expect(cancelled).toEqual(NO_HISTORY_CONFIRM);
    if (resolveHistoryConfirm(cancelled, 'retry', JOB_ID) === 'retry') onRetry(JOB_ID);
    expect(onRetry).toHaveBeenCalledTimes(1);
  });
});

describe('409 / 404 呈现', () => {
  it('409 job_not_retryable 映射为可读标题并保留服务端信息', () => {
    const info = describeRetryError(
      jobPayload('succeeded'),
      new ClientError('job_not_retryable', '任务已完成，不可重跑', 409),
    );
    expect(info.title).toContain('409');
    expect(info.code).toBe('job_not_retryable');
    expect(info.message).toContain(JOB_ID);
    expect(info.message).toContain('任务已完成，不可重跑');
  });

  it('404 job_not_found 映射为不存在并提示刷新列表', () => {
    const info = describeRetryError(jobPayload('failed'), new ClientError('job_not_found', '任务不存在', 404));
    expect(info.title).toContain('404');
    expect(info.code).toBe('job_not_found');
    expect(info.message).toContain('列表将刷新');
  });

  it('其他错误保留原始码与信息', () => {
    const info = describeRetryError(jobPayload('failed'), new ClientError('network_error', '无法连接', null));
    expect(info.title).toBe('重新运行失败');
    expect(info.code).toBe('network_error');
    expect(info.message).toBe('无法连接');
  });

  it('错误条在列表与详情都可见（标题 + 冻结码）', () => {
    const info = describeRetryError(jobPayload('failed'), new ClientError('job_not_retryable', '不可重跑', 409));
    const list = renderHistory([jobPayload('failed')], { deleteError: info, onRetry: () => undefined });
    expect(list).toContain(info.title);
    expect(list).toContain('job_not_retryable');
    const detail = renderDetail(jobPayload('failed'), { deleteError: info, onRetry: () => undefined });
    expect(detail).toContain(info.title);
    expect(detail).toContain('job_not_retryable');
  });
});

describe('TaskDetailView 终态「重新运行」', () => {
  it('failed / cancelled 在删除键左侧渲染入口', () => {
    for (const status of ['failed', 'cancelled'] as JobStatus[]) {
      const markup = renderDetail(jobPayload(status), { onRetry: () => undefined });
      expect(markup).toContain('重新运行');
      expect(markup.indexOf('重新运行')).toBeLessThan(markup.indexOf('删除任务'));
    }
  });

  it('succeeded 与非终态不渲染入口', () => {
    for (const status of ['succeeded', 'queued', 'running', 'cancelling'] as JobStatus[]) {
      const markup = renderDetail(jobPayload(status), { onRetry: () => undefined });
      expect(markup).not.toContain('重新运行');
    }
  });

  it('demo（无 onRetry）不渲染入口', () => {
    expect(renderDetail(jobPayload('failed'))).not.toContain('重新运行');
  });

  it('请求进行中禁用入口并显示进行中', () => {
    const markup = renderDetail(jobPayload('failed'), { retrying: true, onRetry: () => undefined });
    expect(markup).toContain('正在重新运行…');
    expect(markup).toMatch(/<button[^>]*disabled[^>]*>[\s\S]*?正在重新运行…/);
  });
});

describe('client.retryJob', () => {
  it('生产 client 走 POST /api/jobs/{id}/retry 并透出 200 payload', async () => {
    const payload = jobPayload('queued', { percent: 0, stage: null });
    const fetchMock = vi.fn(async () => new Response(JSON.stringify(payload), { status: 200 }));
    vi.stubGlobal('fetch', fetchMock);

    await expect(apiClient.retryJob?.(JOB_ID)).resolves.toEqual(payload);
    expect(fetchMock).toHaveBeenCalledWith(`/api/jobs/${JOB_ID}/retry`, { method: 'POST' });
  });

  it('409 与 404 以统一错误体透出 ClientError', async () => {
    const fetchMock = vi.fn(async () =>
      new Response(JSON.stringify({ code: 'job_not_retryable', message: '不可重跑' }), { status: 409 }),
    );
    vi.stubGlobal('fetch', fetchMock);
    await expect(apiClient.retryJob?.(JOB_ID)).rejects.toMatchObject({
      code: 'job_not_retryable',
      httpStatus: 409,
    });

    fetchMock.mockImplementationOnce(
      async () => new Response(JSON.stringify({ code: 'job_not_found', message: '不存在' }), { status: 404 }),
    );
    await expect(apiClient.retryJob?.(JOB_ID)).rejects.toMatchObject({
      code: 'job_not_found',
      httpStatus: 404,
    });
  });

  it('demo 只读 client 不实现 retryJob（无入口）', () => {
    expect(typeof apiClient.retryJob).toBe('function');
    expect(createDemoClient('failure').retryJob).toBeUndefined();
  });
});
