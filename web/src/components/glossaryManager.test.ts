/**
 * 术语表管理视图（T-058，DESIGN §8.5 / 契约 §7.9）。
 * 组件渲染用 react-dom/server 静态标记（vitest 环境为 node，不引入 jsdom 依赖）；
 * 校验口径、错误文案、导入 payload 与删除二次确认都是纯逻辑，逐条断言。
 */
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { Glossary } from '../contract.ts';
import { ClientError, GLOSSARY_FILE_MAX_BYTES } from '../contract.ts';
import { apiClient } from '../api/client.ts';
import { createDemoClient } from '../demo/client.ts';
import type { UploadErrorInfo } from './CreateTaskView.tsx';
import {
  GLOSSARY_EMPTY_TEXT,
  GlossaryManagerView,
  describeGlossaryDeleteError,
  describeGlossaryImportError,
  formatGlossaryUpdatedAt,
  normalizeGlossaryVideos,
  validateGlossaryCourse,
  validateGlossaryFile,
} from './GlossaryManagerView.tsx';

function glossary(course: string, overrides: Partial<Glossary> = {}): Glossary {
  return {
    course,
    term_count: 569,
    videos: ['lecture18_full'],
    updated_at: '2026-12-03T00:00:00Z',
    kind: 'builtin',
    ...overrides,
  };
}

function renderView(
  options: {
    mode?: 'api' | 'demo';
    glossaries?: Glossary[] | null;
    loading?: boolean;
    error?: string | null;
    canManage?: boolean;
    importing?: boolean;
    deletingCourse?: string | null;
    confirmingCourse?: string | null;
    actionError?: UploadErrorInfo | null;
  } = {},
): string {
  return renderToStaticMarkup(
    createElement(GlossaryManagerView, {
      mode: options.mode ?? 'api',
      glossaries: options.glossaries ?? [],
      loading: options.loading ?? false,
      error: options.error ?? null,
      canManage: options.canManage ?? true,
      importing: options.importing ?? false,
      deletingCourse: options.deletingCourse ?? null,
      confirmingCourse: options.confirmingCourse ?? null,
      actionError: options.actionError ?? null,
      onRetry: () => undefined,
      onImport: async () => undefined,
      onConfirmDelete: () => undefined,
      onCancelConfirm: () => undefined,
      onDelete: () => undefined,
    }),
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('GlossaryManagerView 列表', () => {
  it('渲染 course / 条数 / kind / 更新时间 / 视频', () => {
    const markup = renderView({
      glossaries: [
        glossary('cs168'),
        glossary('eng101', { term_count: 12, kind: 'imported', videos: [], updated_at: null }),
      ],
    });
    expect(markup).toContain('cs168');
    expect(markup).toContain('569 条');
    expect(markup).toContain('内置');
    expect(markup).toContain('lecture18_full');
    expect(markup).toContain('eng101');
    expect(markup).toContain('12 条');
    expect(markup).toContain('已导入');
    // videos 为空时说明按课程映射匹配，不渲染半个标签
    expect(markup).toContain('未映射视频');
    expect(markup).toContain('未知时间');
    expect(markup).toContain('2 张表');
  });

  it('空态文案固定：未配置术语表，翻译照常运行，不会启用术语约束', () => {
    const markup = renderView({ glossaries: [] });
    expect(GLOSSARY_EMPTY_TEXT).toBe('未配置术语表，翻译照常运行，不会启用术语约束');
    expect(markup).toContain(GLOSSARY_EMPTY_TEXT);
    expect(markup).not.toContain('aria-label="删除术语表');
    expect(markup).not.toContain('role="listitem"');
  });

  it('加载中与加载失败都可见，失败提供重新加载', () => {
    expect(renderView({ glossaries: null, loading: true })).toContain('正在读取术语表…');
    const failed = renderView({ glossaries: null, error: '网络不可用' });
    expect(failed).toContain('术语表加载失败：网络不可用');
    expect(failed).toContain('重新加载');
  });
});

describe('GlossaryManagerView 导入表单（api）与 demo 只读', () => {
  it('api 模式渲染 course 输入、.json 文件选择、可选 videos 与提交键', () => {
    const markup = renderView({ glossaries: [glossary('cs168')] });
    expect(markup).toContain('id="glossary-course-input"');
    expect(markup).toContain('id="glossary-file-input"');
    expect(markup).toContain('accept=".json,application/json"');
    expect(markup).toContain('id="glossary-videos-input"');
    expect(markup).toContain('导入术语表');
    expect(markup).toContain('aria-label="删除术语表 cs168"');
  });

  it('导入进行中禁用提交并显示进行中文案', () => {
    const markup = renderView({ glossaries: [glossary('cs168')], importing: true });
    expect(markup).toContain('正在导入…');
    expect(markup).toMatch(/<button[^>]*disabled[^>]*>[\s\S]*?正在导入…/);
  });

  it('demo 只读：无导入表单、无删除入口，不发任何请求', () => {
    const markup = renderView({ mode: 'demo', glossaries: [], canManage: false });
    expect(markup).toContain('Demo 只读');
    expect(markup).not.toContain('id="glossary-course-input"');
    expect(markup).not.toContain('aria-label="删除术语表');
    expect(createDemoClient('success').listGlossaries).toBeUndefined();
  });
});

describe('删除二次确认与错误呈现', () => {
  it('待确认行显示「确认删除 / 取消」，且不再显示删除键', () => {
    const markup = renderView({
      glossaries: [glossary('cs168')],
      confirmingCourse: 'cs168',
    });
    expect(markup).toContain('确认删除');
    expect(markup).toContain('取消');
    expect(markup).toContain('role="alertdialog"');
    expect(markup).not.toContain('aria-label="删除术语表 cs168"');
  });

  it('删除中显示「删除中…」并隐藏删除键', () => {
    const markup = renderView({ glossaries: [glossary('cs168')], deletingCourse: 'cs168' });
    expect(markup).toContain('删除中…');
    expect(markup).not.toContain('aria-label="删除术语表 cs168"');
  });

  it('操作错误以 ErrorState 呈现标题与冻结码', () => {
    const actionError = describeGlossaryDeleteError('cs168', new ClientError('glossary_not_found', '不存在', 404));
    const markup = renderView({ glossaries: [glossary('cs168')], actionError });
    expect(markup).toContain(actionError.title);
    expect(markup).toContain('glossary_not_found');
  });

  it('400 / 404 / 507 各自映射为可读标题并保留服务端信息', () => {
    const invalid = describeGlossaryImportError(
      new ClientError('glossary_invalid', 'terms 不是列表', 400),
    );
    expect(invalid.title).toBe('导入校验失败（400）');
    expect(invalid.code).toBe('glossary_invalid');
    expect(invalid.message).toContain('terms 不是列表');

    const noSpace = describeGlossaryImportError(
      new ClientError('insufficient_storage', '磁盘不足', 507),
    );
    expect(noSpace.title).toBe('磁盘空间不足（507）');

    const missing = describeGlossaryDeleteError(
      'cs168',
      new ClientError('glossary_not_found', '术语表不存在', 404),
    );
    expect(missing.title).toContain('404');
    expect(missing.message).toContain('cs168');
    expect(missing.message).toContain('列表将刷新');

    const rejected = describeGlossaryDeleteError(
      'CS168',
      new ClientError('glossary_invalid', 'course 非法', 400),
    );
    expect(rejected.title).toBe('删除请求被拒绝（400）');

    const deleteNoSpace = describeGlossaryDeleteError(
      'cs168',
      new ClientError('insufficient_storage', '磁盘不足', 507),
    );
    expect(deleteNoSpace.title).toContain('507');
  });

  it('未分类错误保留原始码与信息', () => {
    const info = describeGlossaryImportError(new ClientError('network_error', '无法连接', null));
    expect(info.title).toBe('导入术语表失败');
    expect(info.code).toBe('network_error');
    expect(info.message).toBe('无法连接');
  });
});

describe('前端预校验（与服务端同口径）', () => {
  it('仅 .json、非空、≤5 MiB', () => {
    const json = { name: 'glossary.json', size: 1024 } as File;
    expect(validateGlossaryFile(json)).toBeNull();
    expect(GLOSSARY_FILE_MAX_BYTES).toBe(5242880);
    expect(validateGlossaryFile({ name: 'glossary.tsv', size: 10 } as File)).toContain('不是 .json');
    expect(validateGlossaryFile({ name: 'glossary.json', size: 0 } as File)).toContain('为空');
    expect(
      validateGlossaryFile({ name: 'glossary.json', size: GLOSSARY_FILE_MAX_BYTES } as File),
    ).toBeNull();
    expect(
      validateGlossaryFile({ name: 'glossary.json', size: GLOSSARY_FILE_MAX_BYTES + 1 } as File),
    ).toContain('超过上限 5 MiB');
  });

  it('course 须匹配 ^[a-z0-9][a-z0-9_]{0,31}$', () => {
    expect(validateGlossaryCourse('cs168')).toBeNull();
    expect(validateGlossaryCourse(' cs168 ')).toBeNull();
    expect(validateGlossaryCourse('a'.repeat(32))).toBeNull();
    expect(validateGlossaryCourse('')).toContain('请填写课程 ID');
    expect(validateGlossaryCourse('a'.repeat(33))).toContain('不合法');
    expect(validateGlossaryCourse('_cs168')).toContain('不合法');
    expect(validateGlossaryCourse('CS168')).toContain('不合法');
    expect(validateGlossaryCourse('cs-168')).toContain('不合法');
  });

  it('videos 按逗号/空白/顿号切分并去重', () => {
    expect(normalizeGlossaryVideos('')).toEqual([]);
    expect(normalizeGlossaryVideos(' lecture18_full, lecture19_full ')).toEqual([
      'lecture18_full',
      'lecture19_full',
    ]);
    expect(normalizeGlossaryVideos('a，b、a   b')).toEqual(['a', 'b']);
  });

  it('更新时间：合法 ISO 便于读数，null/异常回落「未知时间」', () => {
    expect(formatGlossaryUpdatedAt(null)).toBe('未知时间');
    expect(formatGlossaryUpdatedAt('not-a-date')).toBe('未知时间');
    expect(formatGlossaryUpdatedAt('2026-12-03T00:00:00Z')).toMatch(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}$/);
  });
});

describe('client 术语表方法（契约 §7.9）', () => {
  it('listGlossaries 走 GET /api/glossaries 并透出 glossaries', async () => {
    const payload = { glossaries: [glossary('cs168')] };
    const fetchMock = vi.fn(async (_path: string, _init?: RequestInit) =>
      new Response(JSON.stringify(payload), { status: 200 }),
    );
    vi.stubGlobal('fetch', fetchMock);

    await expect(apiClient.listGlossaries?.()).resolves.toEqual(payload);
    expect(fetchMock.mock.calls[0][0]).toBe('/api/glossaries');
  });

  it('importGlossary 提交 multipart：file + 可选 videos 写回课程映射', async () => {
    const created = { course: 'cs168', term_count: 569, skipped: 0, kind: 'imported' };
    const fetchMock = vi.fn(async (_path: string, _init?: RequestInit) =>
      new Response(JSON.stringify(created), { status: 201 }),
    );
    vi.stubGlobal('fetch', fetchMock);
    const file = new File(['{"course":"cs168","terms":[]}'], 'glossary.json', {
      type: 'application/json',
    });

    await expect(
      apiClient.importGlossary?.('cs168', file, ['lecture18_full', 'lecture19_full']),
    ).resolves.toEqual(created);

    const [path, init = {}] = fetchMock.mock.calls[0];
    expect(path).toBe('/api/glossaries/cs168');
    expect(init.method).toBe('POST');
    const body = init.body as FormData;
    expect(body).toBeInstanceOf(FormData);
    expect((body.get('file') as File).name).toBe('glossary.json');
    expect(body.get('videos')).toBe('lecture18_full,lecture19_full');
  });

  it('importGlossary 不带 videos 时不提交该字段', async () => {
    const fetchMock = vi.fn(async (_path: string, _init?: RequestInit) =>
      new Response(JSON.stringify({ course: 'cs168', term_count: 1, skipped: 0, kind: 'imported' }), {
        status: 201,
      }),
    );
    vi.stubGlobal('fetch', fetchMock);
    const file = new File(['{}'], 'glossary.json', { type: 'application/json' });

    await apiClient.importGlossary?.('cs168', file);
    const [, init = {}] = fetchMock.mock.calls[0];
    expect((init.body as FormData).get('videos')).toBeNull();
  });

  it('deleteGlossary 走 DELETE，400/404/507 以统一错误体透出', async () => {
    const fetchMock = vi.fn(async (_path: string, _init?: RequestInit) =>
      new Response(JSON.stringify({ course: 'cs168', deleted: true }), { status: 200 }),
    );
    vi.stubGlobal('fetch', fetchMock);
    await expect(apiClient.deleteGlossary?.('cs168')).resolves.toEqual({
      course: 'cs168',
      deleted: true,
    });
    expect(fetchMock.mock.calls[0][0]).toBe('/api/glossaries/cs168');
    expect(fetchMock.mock.calls[0][1]?.method).toBe('DELETE');

    for (const [status, code] of [
      [404, 'glossary_not_found'],
      [400, 'glossary_invalid'],
      [507, 'insufficient_storage'],
    ] as [number, string][]) {
      fetchMock.mockImplementationOnce(
        async () => new Response(JSON.stringify({ code, message: '失败' }), { status }),
      );
      await expect(apiClient.deleteGlossary?.('cs168')).rejects.toMatchObject({
        code,
        httpStatus: status,
      });
    }
  });
});
