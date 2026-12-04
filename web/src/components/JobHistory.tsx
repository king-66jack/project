/** 历史任务列表：状态筛选、打开任务、终态删除；预览与下载属于任务详情。 */
import { useMemo, useState } from 'react';
import type { JobPayload, JobStatus } from '../contract.ts';
import {
  ClientError,
  STAGE_LABELS,
  STATUS_LABELS,
  failedUnitCount,
  isPartialSuccess,
  isTerminal,
} from '../contract.ts';
import { jobIdTimeLabel } from '../lib/lastJob.ts';
import type { StatusNote } from '../lib/jobFeedback.ts';
import { ErrorState } from './ErrorState.tsx';
import { InlineNotice } from './InlineNotice.tsx';
import { IconArrowRight, IconRefresh, IconTrash } from './icons.tsx';

export interface JobDeleteErrorInfo {
  title: string;
  code: string | null;
  message: string;
}

/**
 * failed/cancelled/completed_partial 允许重跑（DESIGN §7.8，2026-12-06 裁决 a）：
 * 部分完成重跑时翻译缓存只重译失败单元；succeeded 与全部非终态不显示入口。
 */
export function isRetryableJob(job: JobPayload): boolean {
  return job.status === 'failed' || job.status === 'cancelled' || isPartialSuccess(job);
}

/** 行内二次确认状态：删除与重跑互斥，同一时刻只允许一个确认块打开。 */
export interface HistoryConfirmState {
  deleteId: string | null;
  retryId: string | null;
}

export const NO_HISTORY_CONFIRM: HistoryConfirmState = { deleteId: null, retryId: null };

export function toggleHistoryConfirm(
  state: HistoryConfirmState,
  kind: 'delete' | 'retry',
  id: string,
): HistoryConfirmState {
  if (kind === 'delete') {
    return { deleteId: state.deleteId === id ? null : id, retryId: null };
  }
  return { deleteId: null, retryId: state.retryId === id ? null : id };
}

/** 确认键语义：只有确认块正好对应该任务时才产出动作；取消或错位一律无动作（不发请求）。 */
export function resolveHistoryConfirm(
  state: HistoryConfirmState,
  kind: 'delete' | 'retry',
  id: string,
): 'delete' | 'retry' | null {
  const openId = kind === 'delete' ? state.deleteId : state.retryId;
  return openId === id ? kind : null;
}

/**
 * 重跑失败的呈现：409 job_not_retryable / 404 job_not_found 与删除同型，
 * 标题带状态码，服务端信息始终可见，不静默吞错。
 */
export function describeRetryError(target: JobPayload, error: unknown): JobDeleteErrorInfo {
  const clientError = error instanceof ClientError ? error : null;
  const code = clientError?.code ?? 'unknown_error';
  const serverMessage =
    clientError?.message ?? (error instanceof Error ? error.message : String(error));
  if (code === 'job_not_retryable' || clientError?.httpStatus === 409) {
    return {
      title: '任务当前不可重新运行（409）',
      code,
      message: `任务 ${target.id} 仅失败或已取消时可重新运行；它可能已在跑或已完成。请刷新列表确认状态后再试。服务端信息：${serverMessage}`,
    };
  }
  if (code === 'job_not_found' || clientError?.httpStatus === 404) {
    return {
      title: '任务不存在（404）',
      code,
      message: `任务 ${target.id} 可能已被删除，列表将刷新。服务端信息：${serverMessage}`,
    };
  }
  return { title: '重新运行失败', code, message: serverMessage };
}

type HistoryFilter = 'all' | 'active' | 'succeeded' | 'closed';

function matchesFilter(job: JobPayload, filter: HistoryFilter): boolean {
  if (filter === 'all') return true;
  if (filter === 'active') return !isTerminal(job.status);
  // 部分完成同样出片交付，归入「已完成」筛选，避免它只在「全部状态」里才可见。
  if (filter === 'succeeded') return job.status === 'succeeded' || isPartialSuccess(job);
  return job.status === 'failed' || job.status === 'cancelled';
}

const FILTER_LABELS: Record<HistoryFilter, string> = {
  all: '全部状态',
  active: '处理中',
  succeeded: '已完成',
  closed: '失败 / 已取消',
};

interface JobHistoryProps {
  jobs: JobPayload[] | null;
  loading: boolean;
  error: string | null;
  activeJobId: string | null;
  deletingId: string | null;
  /** 正在重新运行的任务 id；进行中禁用全部重跑键与删除键。 */
  retryingId: string | null;
  deleteError: JobDeleteErrorInfo | null;
  /** 重跑 409「已在队列」的正常状态提示（成功色系）；缺省即不显示。 */
  retryNotice?: StatusNote | null;
  onRefresh: () => void;
  onOpen: (job: JobPayload) => void;
  onDelete: (job: JobPayload) => void;
  /** 缺省即不提供重跑入口（demo 只读 client 不实现 retryJob）。 */
  onRetry?: (job: JobPayload) => void;
}

export function JobHistory({
  jobs, loading, error, activeJobId, deletingId, retryingId, deleteError, retryNotice = null,
  onRefresh, onOpen, onDelete, onRetry,
}: JobHistoryProps) {
  const [filter, setFilter] = useState<HistoryFilter>('all');
  const [query, setQuery] = useState('');
  const [confirm, setConfirm] = useState<HistoryConfirmState>(NO_HISTORY_CONFIRM);
  const [guideId, setGuideId] = useState<string | null>(null);
  const closeConfirms = () => { setConfirm(NO_HISTORY_CONFIRM); setGuideId(null); };
  const trimmedQuery = query.trim().toLowerCase();
  const filteredJobs = useMemo(() => jobs?.filter((job) => {
    if (!matchesFilter(job, filter)) return false;
    if (!trimmedQuery) return true;
    const haystack = [
      job.id,
      STATUS_LABELS[job.status],
      job.stage ? STAGE_LABELS[job.stage] : '未开始',
      job.error?.code ?? '',
    ].join(' ').toLowerCase();
    return haystack.includes(trimmedQuery);
  }) ?? null, [jobs, filter, trimmedQuery]);

  return (
    <section className="job-history" aria-label="历史任务">
      <div className="history-toolbar">
        <label className="history-filter">
          <span>筛选</span>
          <select value={filter} onChange={(event) => setFilter(event.target.value as HistoryFilter)}>
            {(Object.keys(FILTER_LABELS) as HistoryFilter[]).map((value) => (
              <option key={value} value={value}>{FILTER_LABELS[value]}</option>
            ))}
          </select>
        </label>
        <label className="history-search">
          <span>搜索</span>
          <input
            type="search"
            value={query}
            placeholder="任务 ID / 状态 / 阶段"
            autoComplete="off"
            onChange={(event) => { setQuery(event.target.value); closeConfirms(); }}
          />
        </label>
        <span className="history-count">{filteredJobs ? `${filteredJobs.length} 个任务` : '读取任务中'}</span>
        <button type="button" className="btn btn-quiet btn-sm" onClick={onRefresh} disabled={loading}>
          <IconRefresh size={14} />{loading ? '加载中…' : '刷新列表'}
        </button>
      </div>

      <p className="history-note">产物会永久保留，直到你自行删除。删除仅对已结束的任务开放，且不可恢复。</p>

      {error ? (
        <div className="history-error" role="alert">
          <span className="error-message">{error}</span>
          <button type="button" className="btn btn-secondary btn-sm" onClick={onRefresh}>重试</button>
        </div>
      ) : null}
      {retryNotice ? <InlineNotice note={retryNotice} /> : null}
      {deleteError ? <ErrorState title={deleteError.title} code={deleteError.code} message={deleteError.message} /> : null}
      {loading && !jobs ? <p className="history-empty">正在加载历史任务…</p> : null}
      {!loading && !error && jobs && jobs.length === 0 ? (
        <p className="history-empty">暂无历史任务。创建第一个配音任务后，它会出现在这里。</p>
      ) : null}
      {!loading && !error && jobs && jobs.length > 0 && filteredJobs?.length === 0 ? (
        <p className="history-empty">
          {trimmedQuery ? `没有匹配「${query.trim()}」的任务，换个关键词或清除搜索。` : '没有符合当前筛选条件的任务。'}
        </p>
      ) : null}

      {filteredJobs && filteredJobs.length > 0 ? (
        <ul className="history-list">
          {filteredJobs.map((job) => {
            const terminal = isTerminal(job.status);
            const confirmingDelete = confirm.deleteId === job.id;
            const confirmingRetry = confirm.retryId === job.id;
            const guiding = guideId === job.id;
            const deleting = deletingId === job.id;
            const retrying = retryingId === job.id;
            const busy = retryingId !== null || deletingId !== null;
            /** 部分完成：行内只显徽标与待处理单元数，明细在详情页（§8.1 不塞列表行）。 */
            const pendingUnits = isPartialSuccess(job) ? failedUnitCount(job) : 0;
            return (
              <li key={job.id} className={job.id === activeJobId ? 'history-item active' : 'history-item'}>
                <div className="history-row">
                  <button type="button" className="history-open" onClick={() => {
                    closeConfirms(); onOpen(job);
                  }} aria-label={`打开任务 ${job.id}`}>
                    <span className="history-main">
                      <code className="history-id" title={job.id}>{job.id}</code>
                      <span className="history-time">{jobIdTimeLabel(job.id) ?? '时间未知'}</span>
                    </span>
                    <IconArrowRight className="history-open-arrow" size={16} />
                  </button>
                  <div className="history-meta">
                    <span className="history-status">
                      <span className={`status-badge status-${job.status}`}>{STATUS_LABELS[job.status]}</span>
                      {isPartialSuccess(job) ? (
                        <span className="history-partial">
                          {pendingUnits > 0 ? `${pendingUnits} 个单元待处理` : '有单元待处理'}
                        </span>
                      ) : null}
                    </span>
                    <span className="history-stage">{job.stage ? STAGE_LABELS[job.stage] : '未开始'}</span>
                    <span className="history-percent">{Math.round(job.percent)}%</span>
                    <span className="history-progress" aria-hidden="true">
                      <span className={`history-progress-fill fill-${job.status}`} style={{ width: `${job.percent}%` }} />
                    </span>
                  </div>
                  <div className="history-actions">
                    {onRetry && isRetryableJob(job) ? (
                      <button
                        type="button"
                        className="history-retry"
                        onClick={() => {
                          setGuideId(null);
                          setConfirm(toggleHistoryConfirm(confirm, 'retry', job.id));
                        }}
                        disabled={busy}
                        aria-label={`重新运行任务 ${job.id}`}
                        title="重新运行任务：已完成的阶段沿用缓存，翻译规则变化时需全量重译"
                      >
                        <IconRefresh size={15} />
                        <span>{retrying ? '重新运行中…' : '重新运行'}</span>
                      </button>
                    ) : null}
                    <button
                      type="button"
                      className="history-delete"
                      onClick={() => {
                        if (terminal) { setGuideId(null); setConfirm(toggleHistoryConfirm(confirm, 'delete', job.id)); }
                        else { setConfirm(NO_HISTORY_CONFIRM); setGuideId(guiding ? null : job.id); }
                      }}
                      disabled={deleting || busy}
                      aria-label={`${terminal ? '删除' : '查看删除限制'}任务 ${job.id}`}
                      title={terminal ? '删除任务' : '查看删除限制'}
                    >
                      <IconTrash size={15} />
                      <span>{deleting ? '删除中…' : '删除'}</span>
                    </button>
                  </div>
                </div>

                {confirmingRetry ? (
                  <div className="history-retry-confirm" role="alertdialog" aria-label="确认重新运行任务">
                    <p className="history-retry-confirm-text">
                      重新运行任务 <code>{job.id}</code>？
                      {pendingUnits > 0
                        ? `翻译只会重译这 ${pendingUnits} 个失败单元，其余单元命中缓存；`
                        : '已完成的阶段会跳过；若翻译规则与上次不同，翻译缓存会整片作废、只能全量重译（约一小时），'}
                      进度从 0 重算，旧产物在覆盖前仍可下载。
                    </p>
                    <div className="history-delete-confirm-actions">
                      <button type="button" className="btn btn-secondary btn-sm" disabled={busy}
                        onClick={() => {
                          if (resolveHistoryConfirm(confirm, 'retry', job.id) !== 'retry') return;
                          setConfirm(NO_HISTORY_CONFIRM);
                          onRetry?.(job);
                        }}>
                        {retrying ? '重新运行中…' : '确认重新运行'}
                      </button>
                      <button type="button" className="btn btn-quiet btn-sm" disabled={busy}
                        onClick={() => setConfirm(NO_HISTORY_CONFIRM)}>取消</button>
                    </div>
                  </div>
                ) : null}
                {confirmingDelete ? (
                  <div className="history-delete-confirm" role="alertdialog" aria-label="确认删除任务">
                    <p className="history-delete-confirm-text">确认删除任务 <code>{job.id}</code>？整个作业目录（含全部产物）将被移除，不可恢复。</p>
                    <div className="history-delete-confirm-actions">
                      <button type="button" className="btn btn-danger btn-sm" disabled={deleting}
                        onClick={() => {
                          if (resolveHistoryConfirm(confirm, 'delete', job.id) !== 'delete') return;
                          setConfirm(NO_HISTORY_CONFIRM);
                          onDelete(job);
                        }}>
                        {deleting ? '删除中…' : '确认删除'}
                      </button>
                      <button type="button" className="btn btn-secondary btn-sm" disabled={deleting}
                        onClick={() => setConfirm(NO_HISTORY_CONFIRM)}>取消</button>
                    </div>
                  </div>
                ) : null}
                {guiding ? (
                  <div className="history-guide" role="status">
                    <p className="history-guide-text">任务尚未结束（{STATUS_LABELS[job.status as JobStatus]}），不能直接删除（<code>409 job_not_deletable</code>）。请先打开任务并取消，待进入已取消终态后再回来删除。</p>
                    <button type="button" className="btn btn-secondary btn-sm"
                      onClick={() => { setGuideId(null); onOpen(job); }}>打开任务去取消</button>
                  </div>
                ) : null}
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}
