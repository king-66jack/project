/** 历史任务列表：状态筛选、打开任务、终态删除；预览与下载属于任务详情。 */
import { useMemo, useState } from 'react';
import type { JobPayload, JobStatus } from '../contract.ts';
import { STAGE_LABELS, STATUS_LABELS, isTerminal } from '../contract.ts';
import { jobIdTimeLabel } from '../lib/lastJob.ts';
import { ErrorState } from './ErrorState.tsx';
import { IconArrowRight, IconRefresh, IconTrash } from './icons.tsx';

export interface JobDeleteErrorInfo {
  title: string;
  code: string | null;
  message: string;
}

type HistoryFilter = 'all' | 'active' | 'succeeded' | 'closed';

function matchesFilter(job: JobPayload, filter: HistoryFilter): boolean {
  if (filter === 'all') return true;
  if (filter === 'active') return !isTerminal(job.status);
  if (filter === 'succeeded') return job.status === 'succeeded';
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
  deleteError: JobDeleteErrorInfo | null;
  onRefresh: () => void;
  onOpen: (job: JobPayload) => void;
  onDelete: (job: JobPayload) => void;
}

export function JobHistory({
  jobs, loading, error, activeJobId, deletingId, deleteError, onRefresh, onOpen, onDelete,
}: JobHistoryProps) {
  const [filter, setFilter] = useState<HistoryFilter>('all');
  const [query, setQuery] = useState('');
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [guideId, setGuideId] = useState<string | null>(null);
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
            onChange={(event) => { setQuery(event.target.value); setConfirmId(null); setGuideId(null); }}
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
            const confirming = confirmId === job.id;
            const guiding = guideId === job.id;
            const deleting = deletingId === job.id;
            return (
              <li key={job.id} className={job.id === activeJobId ? 'history-item active' : 'history-item'}>
                <div className="history-row">
                  <button type="button" className="history-open" onClick={() => {
                    setConfirmId(null); setGuideId(null); onOpen(job);
                  }} aria-label={`打开任务 ${job.id}`}>
                    <span className="history-main">
                      <code className="history-id" title={job.id}>{job.id}</code>
                      <span className="history-time">{jobIdTimeLabel(job.id) ?? '时间未知'}</span>
                    </span>
                    <IconArrowRight className="history-open-arrow" size={16} />
                  </button>
                  <div className="history-meta">
                    <span className={`status-badge status-${job.status}`}>{STATUS_LABELS[job.status]}</span>
                    <span className="history-stage">{job.stage ? STAGE_LABELS[job.stage] : '未开始'}</span>
                    <span className="history-percent">{Math.round(job.percent)}%</span>
                    <span className="history-progress" aria-hidden="true">
                      <span className={`history-progress-fill fill-${job.status}`} style={{ width: `${job.percent}%` }} />
                    </span>
                  </div>
                  <button
                    type="button"
                    className="history-delete"
                    onClick={() => {
                      if (terminal) { setGuideId(null); setConfirmId(confirming ? null : job.id); }
                      else { setConfirmId(null); setGuideId(guiding ? null : job.id); }
                    }}
                    disabled={deleting || deletingId !== null}
                    aria-label={`${terminal ? '删除' : '查看删除限制'}任务 ${job.id}`}
                    title={terminal ? '删除任务' : '查看删除限制'}
                  >
                    <IconTrash size={15} />
                    <span>{deleting ? '删除中…' : '删除'}</span>
                  </button>
                </div>

                {confirming ? (
                  <div className="history-delete-confirm" role="alertdialog" aria-label="确认删除任务">
                    <p className="history-delete-confirm-text">确认删除任务 <code>{job.id}</code>？整个作业目录（含全部产物）将被移除，不可恢复。</p>
                    <div className="history-delete-confirm-actions">
                      <button type="button" className="btn btn-danger btn-sm" disabled={deleting}
                        onClick={() => { setConfirmId(null); onDelete(job); }}>
                        {deleting ? '删除中…' : '确认删除'}
                      </button>
                      <button type="button" className="btn btn-secondary btn-sm" disabled={deleting}
                        onClick={() => setConfirmId(null)}>取消</button>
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
