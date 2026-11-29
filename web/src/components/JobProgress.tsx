/**
 * 任务进度：SSE 驱动，阶段枚举含 compress（DESIGN §7.5 / §8.1）。
 * 百分比单调前进（App 层钳制）；失败展示 {code,message}；取消中/终态可区分。
 * 进度只保留单一状态摘要、一条连续轨与轻量阶段标签；百分比仅供辅助技术读取。
 */
import type { JobPayload } from '../contract.ts';
import { STAGE_LABELS, STAGE_ORDER, STATUS_LABELS, isTerminal } from '../contract.ts';
import { CancelButton } from './CancelButton.tsx';
import { ErrorState } from './ErrorState.tsx';

interface JobProgressProps {
  job: JobPayload;
  displayPercent: number;
  sseError: string | null;
  cancelRequesting: boolean;
  cancelError: string | null;
  demoMode: boolean;
  onConfirmCancel: () => void;
  onReconnect: () => void;
}

export function JobProgress({
  job,
  displayPercent,
  sseError,
  cancelRequesting,
  cancelError,
  demoMode,
  onConfirmCancel,
  onReconnect,
}: JobProgressProps) {
  const stageIndex = job.stage ? STAGE_ORDER.indexOf(job.stage) : -1;
  const succeeded = job.status === 'succeeded';
  const percent = Math.round(displayPercent);
  const stageSummary = job.stage
    ? STAGE_LABELS[job.stage]
    : job.status === 'queued'
      ? '等待 Runner'
      : succeeded
        ? '全部阶段'
        : '尚未开始';

  return (
    <div className="job-progress">
      <div className="progress-summary">
        <span className={`status-badge status-${job.status}`}>{STATUS_LABELS[job.status]}</span>
        {demoMode ? <span className="demo-tag">DEMO 模拟</span> : null}
      </div>

      <div
        className="tl-track"
        role="progressbar"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={percent}
        aria-valuetext={`${STATUS_LABELS[job.status]}，${stageSummary}，${percent}%`}
        aria-label="任务进度"
      >
        <div className={`tl-fill fill-${job.status}`} style={{ width: `${displayPercent}%` }} />
      </div>

      <ol className="stage-stepper" aria-label="流水线阶段">
        {STAGE_ORDER.map((stage, i) => {
          let state: 'done' | 'active' | 'stopped' | 'pending';
          if (succeeded || i < stageIndex) state = 'done';
          else if (i === stageIndex) state = isTerminal(job.status) ? 'stopped' : 'active';
          else state = 'pending';
          const stateLabel = state === 'done' ? '已完成' : state === 'active' ? '当前阶段' : state === 'stopped' ? '已停止' : '未开始';
          return (
            <li
              key={stage}
              className={`stage-label stage-${state}`}
              aria-current={state === 'active' ? 'step' : undefined}
              title={`${STAGE_LABELS[stage]}（${stage}）`}
            >
              <span className="stage-name">{STAGE_LABELS[stage]}</span>
              <span className="sr-only">，{stateLabel}</span>
            </li>
          );
        })}
      </ol>

      {job.status === 'queued' ? (
        <p className="progress-context">排队中，等待当前任务结束；同一时刻仅运行一个任务。</p>
      ) : null}
      {job.stage === 'compress' && !isTerminal(job.status) ? (
        <p className="progress-context">正在以音频为主轴压缩死时间，成片时长短于源视频属于预期。</p>
      ) : null}
      {job.status === 'cancelled' ? (
        <p className="progress-context">任务已取消；已落盘产物仍保留并可下载。</p>
      ) : null}

      {sseError && !isTerminal(job.status) ? (
        <div className="sse-error" role="alert">
          <span className="error-message">{sseError}</span>
          <button type="button" className="btn btn-secondary btn-sm" onClick={onReconnect}>立即重连</button>
        </div>
      ) : null}

      {job.status === 'failed' && job.error ? (
        <ErrorState title="任务失败" code={job.error.code} message={job.error.message} />
      ) : null}

      <CancelButton status={job.status} requesting={cancelRequesting} error={cancelError} onConfirmCancel={onConfirmCancel} />
    </div>
  );
}
