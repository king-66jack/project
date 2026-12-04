/** 任务详情：进度、常驻媒体/字幕预览、取消、删除与下载。 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { ArtifactKind, Disposition, JobFailures, JobPayload } from '../contract.ts';
import { failedUnitCount, isPartialSuccess, isTerminal } from '../contract.ts';
import type { SrtCue } from '../lib/srt.ts';
import { findCueIndexAtTime, srtTimeToSeconds } from '../lib/srt.ts';
import type { RerunIntent, StatusNote } from '../lib/jobFeedback.ts';
import { FULL_RETRANSLATION_NOTE, isFullRetranslationInFlight } from '../lib/jobFeedback.ts';
import { ArtifactDownloads } from './ArtifactDownloads.tsx';
import { ErrorState } from './ErrorState.tsx';
import { InlineNotice } from './InlineNotice.tsx';
import { JobProgress } from './JobProgress.tsx';
import { SubtitlePreview } from './SubtitlePreview.tsx';
import { TranslationFailures } from './TranslationFailures.tsx';
import { VideoPreview } from './VideoPreview.tsx';
import { IconArrowLeft, IconExpand, IconRefresh, IconTrash, IconVideo, IconWarning } from './icons.tsx';
import { isRetryableJob } from './JobHistory.tsx';
import { enterFullscreen } from '../lib/fullscreen.ts';

/** 整级翻译失败的错误码：给出全局原因，并可展开失败单元清单（有清单时）。 */
const SYSTEMIC_TRANSLATION_CODES = ['translation_systemic', 'translation_failed'];

interface TaskDetailViewProps {
  job: JobPayload | null;
  loading: boolean;
  error: string | null;
  demoMode: boolean;
  backLabel: string;
  displayPercent: number;
  cues: SrtCue[] | null;
  srtLoading: boolean;
  srtError: string | null;
  sseError: string | null;
  cancelRequesting: boolean;
  cancelError: string | null;
  deleting: boolean;
  deleteError: { title: string; code: string | null; message: string } | null;
  /** 缺省即不提供重跑入口（demo 只读 client 不实现 retryJob）。 */
  onRetry?: () => void;
  retrying?: boolean;
  /** 缺省即不提供「查看失败单元」入口（demo 只读 client 不实现 getJobFailures）。 */
  onLoadFailures?: () => Promise<JobFailures>;
  /** 手动刷新：与 30s 自动轮询同一取数口径（GET 权威 payload）；缺省即不提供按钮。 */
  onRefresh?: () => void;
  refreshing?: boolean;
  /** 刷新失败的轻量提示：只占一行文字，不替换页面主体。 */
  refreshError?: string | null;
  /** 重跑 409「已在队列」的正常状态提示（成功色系），不是报错。 */
  retryNotice?: StatusNote | null;
  /** 本次运行是否为重跑，用于判定顶部「全量重译」说明行。 */
  rerun?: RerunIntent | null;
  onBack: () => void;
  onRestart: () => void;
  onRetryDetail: () => void;
  onRetrySrt: () => void;
  onConfirmCancel: () => void;
  onReconnect: () => void;
  onDelete?: () => void;
  resolveUrl: (kind: ArtifactKind, disposition: Disposition) => string;
}

export function TaskDetailView({
  job, loading, error, demoMode, backLabel, displayPercent, cues, srtLoading, srtError, sseError,
  cancelRequesting, cancelError, deleting, deleteError, onRetry, retrying = false, onLoadFailures,
  onRefresh, refreshing = false, refreshError = null, retryNotice = null, rerun = null,
  onBack, onRestart, onRetryDetail, onRetrySrt, onConfirmCancel, onReconnect, onDelete, resolveUrl,
}: TaskDetailViewProps) {
  const [confirmDelete, setConfirmDelete] = useState(false);
  /** 重跑使用独立确认状态，不复用删除确认（DESIGN §8.1 落盘条）。 */
  const [confirmRetry, setConfirmRetry] = useState(false);
  /** 失败单元清单按需展开：不展开不发请求（§7.10 只读端点）。 */
  const [failuresOpen, setFailuresOpen] = useState(false);
  const [failures, setFailures] = useState<JobFailures | null>(null);
  const [failuresLoading, setFailuresLoading] = useState(false);
  const [failuresError, setFailuresError] = useState<string | null>(null);
  const failuresSeqRef = useRef(0);
  const [mediaCueIndex, setMediaCueIndex] = useState<number | null>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const monitorFrameRef = useRef<HTMLDivElement>(null);
  const mediaPaneRef = useRef<HTMLElement>(null);
  const pendingSeekRef = useRef<number | null>(null);
  const videoUrl = job?.artifacts.find((artifact) => artifact.kind === 'video')?.url ?? null;
  const bilingualUrl = job?.artifacts.find((artifact) => artifact.kind === 'bilingual_srt')?.url ?? null;

  useEffect(() => {
    setConfirmDelete(false);
    setConfirmRetry(false);
    setMediaCueIndex(null);
    pendingSeekRef.current = null;
  }, [job?.id, videoUrl, bilingualUrl]);

  /** 状态变化即丢弃旧清单：重跑后旧失败单元不再代表当前任务。 */
  useEffect(() => {
    setFailures(null);
    setFailuresError(null);
    setFailuresLoading(false);
    setFailuresOpen(false);
  }, [job?.id, job?.status]);

  /** 清单只在展开时拉取一次；失败可重试，重试与首次走同一路径（不轮询）。 */
  const loadFailures = useCallback(() => {
    if (!onLoadFailures) return;
    const seq = failuresSeqRef.current + 1;
    failuresSeqRef.current = seq;
    setFailuresLoading(true);
    setFailuresError(null);
    onLoadFailures()
      .then((payload) => {
        if (failuresSeqRef.current === seq) setFailures(payload);
      })
      .catch((failure: unknown) => {
        if (failuresSeqRef.current !== seq) return;
        setFailuresError(failure instanceof Error ? failure.message : String(failure));
      })
      .finally(() => {
        if (failuresSeqRef.current === seq) setFailuresLoading(false);
      });
  }, [onLoadFailures]);

  function toggleFailures(): void {
    if (failuresOpen) {
      setFailuresOpen(false);
      return;
    }
    setFailuresOpen(true);
    if (!failures && !failuresLoading) loadFailures();
  }

  const partial = job ? isPartialSuccess(job) : false;
  const failedCount = job ? failedUnitCount(job) : 0;
  const systemicTranslation =
    job != null &&
    job.status === 'failed' &&
    SYSTEMIC_TRANSLATION_CODES.includes(job.error?.code ?? '');
  const showFailuresEntry = onLoadFailures != null && (partial || systemicTranslation);
  /** 整片重译进行中：顶部说明行（判定见 lib/jobFeedback.ts，只用 payload 现有字段）。 */
  const fullRetranslation = isFullRetranslationInFlight(job, rerun);

  const syncMediaCue = useCallback(() => {
    const video = videoRef.current;
    if (!video || !cues) return;
    setMediaCueIndex(findCueIndexAtTime(cues, video.currentTime));
  }, [cues]);

  const applyPendingSeek = useCallback(() => {
    const video = videoRef.current;
    const target = pendingSeekRef.current;
    if (!video || target === null) return;
    try {
      video.currentTime = target;
      pendingSeekRef.current = null;
      syncMediaCue();
    } catch {
      // 媒体元数据尚未就绪时保留目标，loadedmetadata 后再次应用。
    }
  }, [syncMediaCue]);

  const revealMediaOnNarrow = useCallback(() => {
    if (window.matchMedia('(max-width: 899px)').matches) {
      mediaPaneRef.current?.scrollIntoView({
        behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
        block: 'start',
      });
    }
  }, []);

  const seekCue = useCallback((cue: SrtCue): boolean => {
    const target = srtTimeToSeconds(cue.start);
    if (target === null || !videoRef.current) return false;
    setMediaCueIndex(cue.index);
    pendingSeekRef.current = target;
    applyPendingSeek();
    revealMediaOnNarrow();
    return true;
  }, [applyPendingSeek, revealMediaOnNarrow]);

  /** 放大成片：全屏结果由浏览器决定，失败时保持页面原样（见 lib/fullscreen.ts）。 */
  const zoomMedia = useCallback(() => {
    enterFullscreen(monitorFrameRef.current);
  }, []);

  const pendingCopy = job?.status === 'failed'
    ? ['任务失败，暂无预览', '当前任务没有可预览的成片或双语字幕；错误详情显示在进度区。']
    : job?.status === 'cancelled'
      ? ['任务已取消，暂无预览', '当前任务未产生可预览的成片或双语字幕；已落盘产物仍会显示在下载区。']
      : job?.status === 'completed_partial'
        ? ['部分完成，暂无预览', '当前任务没有找到可预览的成片或双语字幕；已落盘产物仍会显示在下载区。']
        : ['正在准备预览', '双语字幕与烧录成片落盘后，可在这里直接校对和播放。'];

  return (
    <div className="view view-detail">
      <header className="detail-heading">
        <button type="button" className="back-action" onClick={onBack}>
          <IconArrowLeft size={16} />{backLabel}
        </button>
        <div className="detail-title-row">
          <div className="detail-title">
            <h1>任务详情</h1>
            <code title={job?.id}>{job?.id ?? '正在读取任务…'}</code>
          </div>
          {job && (onRefresh || isTerminal(job.status)) ? (
            <div className="detail-heading-actions">
              {onRefresh ? (
                <button
                  type="button"
                  className="btn btn-quiet btn-sm"
                  onClick={onRefresh}
                  disabled={refreshing}
                  title="立即取一次本机服务的最新状态（列表与详情每 30 秒也会自动刷新）"
                >
                  <IconRefresh size={15} />
                  {refreshing ? '刷新中…' : '刷新状态'}
                </button>
              ) : null}
              {isTerminal(job.status) ? (
                <>
                  <button type="button" className="btn btn-quiet btn-sm" onClick={onRestart}>创建新任务</button>
                  {onRetry && isRetryableJob(job) ? (
                    <button
                      type="button"
                      className="btn btn-quiet btn-sm"
                      onClick={() => { setConfirmDelete(false); setConfirmRetry(true); }}
                      disabled={retrying || deleting}
                      title="重新运行任务：已完成的阶段沿用缓存，翻译规则变化时需全量重译"
                    >
                      <IconRefresh size={15} />
                      {retrying
                        ? '正在重新运行…'
                        : partial && failedCount > 0
                          ? `重跑这 ${failedCount} 个单元`
                          : '重新运行'}
                    </button>
                  ) : null}
                  {onDelete ? (
                    <button type="button" className="btn btn-quiet btn-sm detail-delete-button" onClick={() => {
                      setConfirmRetry(false); setConfirmDelete(true);
                    }} disabled={deleting || retrying}>
                      <IconTrash size={15} />删除任务
                    </button>
                  ) : null}
                </>
              ) : null}
            </div>
          ) : null}
        </div>
      </header>

      {error ? (
        <ErrorState
          title="读取任务失败"
          code="detail_load_failed"
          message={`${error} 可重试读取，或返回任务库选择其他任务。`}
          onRetry={onRetryDetail}
          retryLabel="重试读取"
        />
      ) : loading || !job ? (
        <section className="detail-loading" role="status">
          <span className="spinner" aria-hidden="true" />
          <div><strong>{loading ? '正在读取任务' : '任务尚未载入'}</strong><p>正在从本机服务获取权威状态与产物清单。</p></div>
        </section>
      ) : (
        <>
          {refreshError ? <p className="progress-context" role="status">{refreshError}</p> : null}
          {retryNotice ? <InlineNotice note={retryNotice} /> : null}
          {fullRetranslation ? <InlineNotice note={FULL_RETRANSLATION_NOTE} /> : null}

          {partial || systemicTranslation ? (
            <div
              className={partial ? 'translation-notice is-partial' : 'translation-notice is-stopped'}
              role="status"
            >
              <div className="translation-notice-text">
                <strong>{partial ? '部分完成' : '翻译未完成'}</strong>
                <p>
                  {partial
                    ? `共 ${failedCount} 个翻译单元未通过校验，已用英文原文占位出片。成片与字幕可正常下载，重跑只会重译这些单元。`
                    : '连续出现未通过校验的翻译单元，任务在翻译阶段停止，没有生成成片。可展开失败单元查看原因；处理后重新运行，已通过的阶段沿用缓存，但翻译规则若已更新则缓存整片作废、这一轮需全量重译。'}
                </p>
              </div>
              {showFailuresEntry ? (
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={toggleFailures}
                  aria-expanded={failuresOpen}
                >
                  <IconWarning size={15} />
                  {failuresOpen ? '收起失败单元' : '查看失败单元'}
                </button>
              ) : null}
            </div>
          ) : null}

          {failuresOpen ? (
            <TranslationFailures
              failures={failures}
              loading={failuresLoading}
              error={failuresError}
              onRetry={loadFailures}
              onClose={() => setFailuresOpen(false)}
            />
          ) : null}

          <section className="detail-progress" aria-labelledby="progress-title">
            <h2 id="progress-title" className="sr-only">处理进度</h2>
            <JobProgress
              job={job}
              displayPercent={displayPercent}
              sseError={sseError}
              cancelRequesting={cancelRequesting}
              cancelError={cancelError}
              demoMode={demoMode}
              onConfirmCancel={onConfirmCancel}
              onReconnect={onReconnect}
            />
            {confirmRetry ? (
              <div className="detail-retry-confirm" role="alertdialog" aria-label="确认重新运行当前任务">
                <p>
                  重新运行任务 <code>{job.id}</code>？
                  {partial && failedCount > 0
                    ? `翻译只会重译这 ${failedCount} 个失败单元，其余单元命中缓存；`
                    : '已完成的阶段会跳过；若翻译规则与上次不同，翻译缓存会整片作废、只能全量重译（约一小时），'}
                  进度从 0 重算，旧产物在覆盖前仍可下载。
                </p>
                <div className="confirm-actions">
                  <button type="button" className="btn btn-secondary btn-sm" disabled={retrying}
                    onClick={() => { setConfirmRetry(false); onRetry?.(); }}>
                    {retrying ? '正在重新运行…' : '确认重新运行'}
                  </button>
                  <button type="button" className="btn btn-quiet btn-sm" disabled={retrying}
                    onClick={() => setConfirmRetry(false)}>取消</button>
                </div>
              </div>
            ) : null}
            {confirmDelete ? (
              <div className="detail-delete-confirm" role="alertdialog" aria-label="确认删除当前任务">
                <p>确认删除任务 <code>{job.id}</code>？全部产物将移除，且不可恢复。</p>
                <div className="confirm-actions">
                  <button type="button" className="btn btn-danger btn-sm" disabled={deleting}
                    onClick={() => { setConfirmDelete(false); onDelete?.(); }}>
                    {deleting ? '删除中…' : '确认删除'}
                  </button>
                  <button type="button" className="btn btn-secondary btn-sm" disabled={deleting}
                    onClick={() => setConfirmDelete(false)}>取消</button>
                </div>
              </div>
            ) : null}
            {deleteError ? <ErrorState title={deleteError.title} code={deleteError.code} message={deleteError.message} /> : null}
          </section>

          <div className="detail-workspace">
            <section ref={mediaPaneRef} className="detail-media" aria-labelledby="media-title">
              <div className="pane-heading">
                <h2 id="media-title">成片预览</h2>
                <div className="pane-heading-tools">
                  <span>{videoUrl ? '英上中下双语烧录' : '等待成片落盘'}</span>
                  {videoUrl ? (
                    <button type="button" className="btn btn-quiet btn-sm" onClick={zoomMedia}>
                      <IconExpand size={15} />放大
                    </button>
                  ) : null}
                </div>
              </div>
              {videoUrl ? (
                <VideoPreview
                  key={videoUrl}
                  src={videoUrl}
                  demoMode={demoMode}
                  videoRef={videoRef}
                  frameRef={monitorFrameRef}
                  onTimeUpdate={syncMediaCue}
                  onLoadedMetadata={applyPendingSeek}
                />
              ) : (
                <div className="output-pending" role="status"><IconVideo size={24} /><div><strong>{pendingCopy[0]}</strong><p>{pendingCopy[1]}</p></div></div>
              )}
            </section>

            <section className="detail-subtitles" aria-labelledby="subtitles-title">
              <div className="pane-heading">
                <h2 id="subtitles-title">双语字幕</h2>
                <span>点击任意字幕定位成片</span>
              </div>
              {bilingualUrl ? (
                <SubtitlePreview
                  key={job.id}
                  jobId={job.id}
                  cues={cues}
                  loading={srtLoading}
                  error={srtError}
                  mediaCueIndex={mediaCueIndex}
                  onRetry={onRetrySrt}
                  onSeekCue={seekCue}
                />
              ) : (
                <div className="output-pending compact" role="status"><IconVideo size={24} /><div><strong>{pendingCopy[0]}</strong><p>{pendingCopy[1]}</p></div></div>
              )}
            </section>

            <section className="detail-downloads" aria-labelledby="downloads-title">
              <div className="pane-heading">
                <h2 id="downloads-title">产物下载</h2>
                <span>仅已完整落盘</span>
              </div>
              <ArtifactDownloads jobId={job.id} artifacts={job.artifacts} resolveUrl={resolveUrl} />
              <p className="download-note">产物永久保存在本机，直到你从任务库自行删除任务。</p>
            </section>
          </div>
        </>
      )}
    </div>
  );
}
