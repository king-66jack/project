/**
 * 术语表管理（DESIGN §8.5 / API §7.9）：查看课程术语表、整表导入与删除。
 *
 * 术语表是**可选资源**（SPEC §8）：没配就自动没有术语门，用户不需要任何操作也能直接跑作业。
 * 因此本视图沿用「音色管理」的资源型结构（列表 + 导入表单 + 行内删除二次确认），
 * 空态文案固定为「未配置术语表，翻译照常运行，不会启用术语约束」，不做 per-job 开关。
 *
 * 边界：不做术语条目级编辑器（只有整表导入/删除）；demo 只读——不列真实表、不导入、不删除，
 * 无任何 API 依赖（DESIGN §8.2/§8.5），能力由 client 方法是否存在决定。
 */
import { useRef, useState } from 'react';
import type { ChangeEvent, FormEvent } from 'react';
import type { Glossary, GlossaryKind } from '../contract.ts';
import {
  ClientError,
  GLOSSARY_COURSE_PATTERN,
  GLOSSARY_FILE_MAX_BYTES,
} from '../contract.ts';
import type { UploadErrorInfo } from './CreateTaskView.tsx';
import { ErrorState } from './ErrorState.tsx';
import { formatBytes } from './UploadPanel.tsx';
import { IconSubtitles } from './icons.tsx';

/** 无术语时展示的唯一文案（DESIGN §8.5 冻结，不得改写）。 */
export const GLOSSARY_EMPTY_TEXT = '未配置术语表，翻译照常运行，不会启用术语约束';

export const GLOSSARY_KIND_LABELS: Record<GlossaryKind, string> = {
  builtin: '内置',
  imported: '已导入',
};

/** 更新时间：null/不可解析一律「未知时间」，避免把 Invalid Date 丢给用户。 */
export function formatGlossaryUpdatedAt(value: string | null): string {
  if (!value) return '未知时间';
  const time = new Date(value);
  if (Number.isNaN(time.getTime())) return '未知时间';
  const pad = (part: number) => String(part).padStart(2, '0');
  return `${time.getFullYear()}-${pad(time.getMonth() + 1)}-${pad(time.getDate())} ${pad(
    time.getHours(),
  )}:${pad(time.getMinutes())}`;
}

/** 前端预校验（仅 .json / 非空 / ≤5 MiB），与服务端冻结上限同一口径；不合规不发请求。 */
export function validateGlossaryFile(file: File): string | null {
  if (!file.name.toLowerCase().endsWith('.json')) {
    return `「${file.name}」不是 .json 文件：术语表仅支持 .json 格式，请重新选择。`;
  }
  if (file.size === 0) {
    return '所选术语表为空（0 字节），请重新选择 .json 文件。';
  }
  if (file.size > GLOSSARY_FILE_MAX_BYTES) {
    return `「${file.name}」大小 ${formatBytes(file.size)} 超过上限 5 MiB（5242880 字节），已拒绝，未发起导入。`;
  }
  return null;
}

/** course 须匹配 `^[a-z0-9][a-z0-9_]{0,31}$`（DESIGN §7.9），非法在本地拦下。 */
export function validateGlossaryCourse(course: string): string | null {
  const value = course.trim();
  if (value.length === 0) {
    return '请填写课程 ID（例如 cs168）：术语表按课程归档，未发起导入。';
  }
  if (!GLOSSARY_COURSE_PATTERN.test(value)) {
    return `课程 ID「${value}」不合法：只允许小写字母、数字与下划线，且须以字母或数字开头、不超过 32 字符，未发起导入。`;
  }
  return null;
}

/** 可选的视频 stem 输入：逗号/空白/顿号分隔，去空去重（服务端按 stem 匹配 course）。 */
export function normalizeGlossaryVideos(value: string): string[] {
  const seen = new Set<string>();
  for (const part of value.split(/[\s,，、]+/)) {
    const stem = part.trim();
    if (stem.length > 0) seen.add(stem);
  }
  return Array.from(seen);
}

function serverMessageOf(error: unknown): string {
  const clientError = error instanceof ClientError ? error : null;
  return clientError?.message ?? (error instanceof Error ? error.message : String(error));
}

/** 导入失败：400 glossary_invalid / 507 分别给出可读标题，其余保留原始信息。 */
export function describeGlossaryImportError(error: unknown): UploadErrorInfo {
  const clientError = error instanceof ClientError ? error : null;
  const message = serverMessageOf(error);
  const code = clientError?.code ?? 'unknown_error';
  if (clientError?.httpStatus === 507) {
    return { title: '磁盘空间不足（507）', code, message };
  }
  if (clientError?.httpStatus === 400) {
    return {
      title: '导入校验失败（400）',
      code,
      message: `术语表未通过服务端校验（仅 .json、≤5 MiB、terms 须为列表且至少一条合法条目）。${message}`,
    };
  }
  return { title: '导入术语表失败', code, message };
}

/** 删除失败：404 glossary_not_found 提示列表将刷新，400/507 保留可读原因。 */
export function describeGlossaryDeleteError(course: string, error: unknown): UploadErrorInfo {
  const clientError = error instanceof ClientError ? error : null;
  const message = serverMessageOf(error);
  const code = clientError?.code ?? 'unknown_error';
  if (clientError?.httpStatus === 404 || code === 'glossary_not_found') {
    return {
      title: '术语表不存在（404）',
      code,
      message: `「${course}」的术语表可能已被删除，列表将刷新。服务端信息：${message}`,
    };
  }
  if (clientError?.httpStatus === 507) {
    return { title: '磁盘空间不足（507）', code, message };
  }
  if (clientError?.httpStatus === 400) {
    return {
      title: '删除请求被拒绝（400）',
      code,
      message: `服务端不接受该课程 ID（须匹配小写字母、数字与下划线）。${message}`,
    };
  }
  return { title: '删除术语表失败', code, message };
}

interface GlossaryImportFormProps {
  disabled: boolean;
  /** 由 App 调 client.importGlossary；成功后 App 刷新列表，失败抛 ClientError（由视图 ErrorState 呈现）。 */
  onSubmit: (course: string, file: File, videos: string[]) => Promise<void>;
}

function GlossaryImportForm({ disabled, onSubmit }: GlossaryImportFormProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [course, setCourse] = useState('');
  const [file, setFile] = useState<File | null>(null);
  const [videos, setVideos] = useState('');
  const [localError, setLocalError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  function onFileChange(event: ChangeEvent<HTMLInputElement>): void {
    const picked = event.target.files?.[0] ?? null;
    event.target.value = '';
    if (!picked) return;
    const problem = validateGlossaryFile(picked);
    if (problem) {
      setFile(null);
      setLocalError(problem);
      return;
    }
    setFile(picked);
    setLocalError(null);
  }

  function clearFile(): void {
    setFile(null);
    if (inputRef.current) inputRef.current.value = '';
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (disabled || submitting) return;
    const problem =
      validateGlossaryCourse(course) ??
      (file ? validateGlossaryFile(file) : '请先选择 .json 术语表文件，未发起导入。');
    if (problem) {
      setLocalError(problem);
      return;
    }
    setLocalError(null);
    setSubmitting(true);
    try {
      await onSubmit(course.trim(), file as File, normalizeGlossaryVideos(videos));
      // 成功：清空表单；列表刷新与错误呈现由 App 负责。
      setCourse('');
      setVideos('');
      clearFile();
    } catch {
      // 失败由视图层 ErrorState 呈现（400/507 等），表单保留输入便于修正后重试。
    } finally {
      setSubmitting(false);
    }
  }

  // 请求进行中（含 App 侧 importing）统一呈现禁用态与进行中文案，避免双击重复提交。
  const busy = disabled || submitting;

  return (
    <form className="voice-register" onSubmit={handleSubmit} noValidate>
      <fieldset className="voice-register-fields" disabled={busy}>
        <legend>导入课程术语表</legend>
        <p className="voice-register-hint">
          仅 .json、≤5 MiB（5242880 字节）；结构与现有 glossary.json 一致（course + terms[]），
          缺省字段按默认值补齐，非法条目会被剔除。课表按课程归档，同课程会覆盖内置表。
        </p>

        <div className="voice-form-row">
          <label className="voice-form-label" htmlFor="glossary-course-input">
            课程 ID（小写字母、数字、下划线，≤32 字符）
          </label>
          <input
            id="glossary-course-input"
            className="voice-input"
            type="text"
            value={course}
            onChange={(e) => setCourse(e.target.value)}
            placeholder="cs168"
            autoComplete="off"
            spellCheck={false}
          />
        </div>

        <div className="voice-form-row">
          <label className="voice-form-label" htmlFor="glossary-file-input">
            术语表文件（.json）
          </label>
          <input
            ref={inputRef}
            id="glossary-file-input"
            type="file"
            accept=".json,application/json"
            onChange={onFileChange}
          />
        </div>
        {file ? (
          <div className="file-info">
            <span className="file-name" title={file.name}>
              {file.name}
            </span>
            <span className="file-meta">{formatBytes(file.size)}</span>
            <button type="button" className="btn btn-link" onClick={clearFile}>
              移除
            </button>
          </div>
        ) : null}

        <div className="voice-form-row">
          <label className="voice-form-label" htmlFor="glossary-videos-input">
            关联视频（可选，逗号或空格分隔的视频名）
          </label>
          <textarea
            id="glossary-videos-input"
            className="voice-textarea"
            rows={2}
            value={videos}
            onChange={(e) => setVideos(e.target.value)}
            placeholder="lecture18_full, lecture19_full"
          />
          <span className="voice-char-count">留空则不改动课程映射</span>
        </div>

        <div className="voice-form-actions">
          <button type="submit" className="btn btn-primary" disabled={busy}>
            {busy ? '正在导入…' : '导入术语表'}
          </button>
          {busy ? <span className="start-hint">正在上传术语表，请稍候。</span> : null}
        </div>
      </fieldset>

      {localError ? (
        <ErrorState title="本地校验未通过" code="local_validation" message={localError} />
      ) : null}
    </form>
  );
}

interface GlossaryManagerViewProps {
  mode: 'api' | 'demo';
  glossaries: Glossary[] | null;
  loading: boolean;
  error: string | null;
  /** 仅 api 模式且 client 具备 list/import/delete 时为 true；demo 恒 false（只读）。 */
  canManage: boolean;
  importing: boolean;
  /** 正在删除的课程（请求进行中禁用该行入口）。 */
  deletingCourse: string | null;
  /** 行内二次确认的课程（null 表示没有待确认行）。 */
  confirmingCourse: string | null;
  actionError: UploadErrorInfo | null;
  onRetry: () => void;
  onImport: (course: string, file: File, videos: string[]) => Promise<void>;
  onConfirmDelete: (course: string) => void;
  onCancelConfirm: () => void;
  onDelete: (course: string) => void;
}

export function GlossaryManagerView({
  mode,
  glossaries,
  loading,
  error,
  canManage,
  importing,
  deletingCourse,
  confirmingCourse,
  actionError,
  onRetry,
  onImport,
  onConfirmDelete,
  onCancelConfirm,
  onDelete,
}: GlossaryManagerViewProps) {
  const count = glossaries?.length ?? 0;

  function renderRow(glossary: Glossary) {
    const confirming = confirmingCourse === glossary.course;
    const deleting = deletingCourse === glossary.course;
    const videos =
      glossary.videos.length > 0 ? glossary.videos.join('、') : '未映射视频，按课程映射匹配';
    return (
      <div className="file-info" role="listitem" key={glossary.course}>
        <span className="selected-file-copy">
          <span className="file-name" title={glossary.course}>
            {glossary.course}
          </span>
          <span className="file-meta">
            {glossary.term_count} 条 · {GLOSSARY_KIND_LABELS[glossary.kind]} · 更新{' '}
            {formatGlossaryUpdatedAt(glossary.updated_at)}
          </span>
          <span className="file-meta">视频：{videos}</span>
        </span>
        {canManage ? (
          deleting ? (
            <span className="voice-delete-pending" role="status">
              删除中…
            </span>
          ) : confirming ? (
            <span
              className="voice-delete-confirm"
              role="alertdialog"
              aria-label={`确认删除术语表 ${glossary.course}`}
            >
              <span className="voice-delete-confirm-text">
                删除后该课程回到无术语表状态，翻译照常运行。
              </span>
              <button type="button" className="btn btn-danger btn-sm" onClick={() => onDelete(glossary.course)}>
                确认删除
              </button>
              <button type="button" className="btn btn-secondary btn-sm" onClick={onCancelConfirm}>
                取消
              </button>
            </span>
          ) : (
            <button
              type="button"
              className="btn btn-danger-outline btn-sm"
              onClick={() => onConfirmDelete(glossary.course)}
              aria-label={`删除术语表 ${glossary.course}`}
            >
              删除
            </button>
          )
        ) : null}
      </div>
    );
  }

  return (
    <div className="view view-glossary" data-mode={mode}>
      <header className="view-heading">
        <h1>术语表</h1>
        <p>
          术语表是可选资源：配置后翻译会按课程约束专有名词；未配置时术语门自动跳过，翻译照常运行。
        </p>
      </header>

      {actionError ? (
        <ErrorState title={actionError.title} code={actionError.code} message={actionError.message} />
      ) : null}

      <div className="create-grid">
        <section className="create-source" aria-labelledby="glossary-list-title">
          <div className="section-heading">
            <h2 id="glossary-list-title">课程术语表</h2>
          </div>
          <div className="field-tools">
            <span>
              {loading
                ? '正在读取术语表…'
                : error
                  ? '术语表不可用'
                  : `${count} 张表`}
            </span>
            {canManage ? (
              <span className="manage-hint">
                <IconSubtitles size={14} />
                导入与删除在此完成
              </span>
            ) : (
              <span className="manage-hint">只读</span>
            )}
          </div>

          {error ? (
            <div className="voices-error" role="alert">
              <p className="error-message">术语表加载失败：{error}</p>
              <button type="button" className="btn btn-secondary" onClick={onRetry}>
                重新加载
              </button>
            </div>
          ) : null}

          {!error && !loading && glossaries && glossaries.length === 0 ? (
            <p className="history-empty">{GLOSSARY_EMPTY_TEXT}</p>
          ) : null}

          {!error && glossaries && glossaries.length > 0 ? (
            <div className="voice-list" role="list" aria-label="课程术语表">
              {glossaries.map(renderRow)}
            </div>
          ) : null}
        </section>

        <section className="create-voice" aria-labelledby="glossary-import-title">
          <div className="section-heading">
            <h2 id="glossary-import-title">导入术语表</h2>
          </div>
          {canManage ? (
            <GlossaryImportForm disabled={importing} onSubmit={onImport} />
          ) : (
            <p className="history-empty">
              Demo 只读：不读取、不导入、不删除术语表，术语门在演示流程中不会启用。
            </p>
          )}
        </section>
      </div>
    </div>
  );
}
