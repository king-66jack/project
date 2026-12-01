/**
 * DubStudio 静态演示站（web/demo/）—— 与真实应用同一套视图组件与视觉令牌，
 * 只把数据源替换为内置只读 client（零 API、零上传、零生产事件）。
 * 三视图 hash 路由：工作台 #/workbench / 任务库 #/jobs / 详情 #/jobs/<id>。
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import type { ArtifactKind, Disposition, JobPayload, Voice } from '../src/contract.ts';
import { ClientError, DEFAULT_VOICE_ID, isTerminal } from '../src/contract.ts';
import type { SrtCue } from '../src/lib/srt.ts';
import { parseSrt } from '../src/lib/srt.ts';
import type { UploadErrorInfo } from '../src/components/CreateTaskView.tsx';
import { CreateTaskView } from '../src/components/CreateTaskView.tsx';
import type { JobDeleteErrorInfo } from '../src/components/JobHistory.tsx';
import { TaskDetailView } from '../src/components/TaskDetailView.tsx';
import { TaskLibraryView } from '../src/components/TaskLibraryView.tsx';
import { IconDoc, IconFilmUpload } from '../src/components/icons.tsx';
import type { DemoScenario } from './client.ts';
import { createStaticDemoClient } from './client.ts';

type ViewName = 'workbench' | 'library' | 'detail';
type DetailOrigin = 'workbench' | 'library';
interface RouteState { view: ViewName; jobId: string | null }

function readRoute(): RouteState {
  const parts = window.location.hash.replace(/^#\/?/, '').split('/');
  if (parts[0] === 'jobs' && parts[1]) {
    try {
      return { view: 'detail', jobId: decodeURIComponent(parts[1]) };
    } catch {
      return { view: 'library', jobId: null };
    }
  }
  if (parts[0] === 'jobs') return { view: 'library', jobId: null };
  return { view: 'workbench', jobId: null };
}

function routeHash(view: ViewName, jobId: string | null = null): string {
  if (view === 'detail' && jobId) return `#/jobs/${encodeURIComponent(jobId)}`;
  if (view === 'library') return '#/jobs';
  return '#/workbench';
}

export default function DemoApp() {
  const [client] = useState(createStaticDemoClient);
  const [scenario, setScenario] = useState<DemoScenario>('success');
  const [route, setRoute] = useState<RouteState>(readRoute);
  const [detailOrigin, setDetailOrigin] = useState<DetailOrigin>('library');
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [detailAttempt, setDetailAttempt] = useState(0);

  const navigate = useCallback((view: ViewName, jobId: string | null = null, replace = false) => {
    const hash = routeHash(view, jobId);
    setRoute({ view, jobId });
    if (replace) window.history.replaceState(null, '', hash);
    else if (window.location.hash !== hash) window.location.hash = hash;
  }, []);

  useEffect(() => {
    const onHashChange = () => {
      const next = readRoute();
      const canonical = routeHash(next.view, next.jobId);
      if (window.location.hash !== canonical) window.history.replaceState(null, '', canonical);
      setRoute(next);
    };
    window.addEventListener('hashchange', onHashChange);
    const initial = readRoute();
    const initialHash = routeHash(initial.view, initial.jobId);
    if (window.location.hash !== initialHash) window.history.replaceState(null, '', initialHash);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  useEffect(() => {
    client.setScenario(scenario);
  }, [client, scenario]);

  const [voices, setVoices] = useState<Voice[] | null>(null);
  const [voicesLoading, setVoicesLoading] = useState(true);
  const [voicesError, setVoicesError] = useState<string | null>(null);
  const [selectedVoiceId, setSelectedVoiceId] = useState(DEFAULT_VOICE_ID);
  const [voicesReload, setVoicesReload] = useState(0);

  const [file, setFile] = useState<File | null>(null);
  const [uploadError, setUploadError] = useState<UploadErrorInfo | null>(null);
  const [uploading, setUploading] = useState(false);

  const [job, setJob] = useState<JobPayload | null>(null);
  const [displayPercent, setDisplayPercent] = useState(0);
  const [sseError, setSseError] = useState<string | null>(null);
  const [cancelRequesting, setCancelRequesting] = useState(false);
  const [cancelError, setCancelError] = useState<string | null>(null);

  const [cues, setCues] = useState<SrtCue[] | null>(null);
  const [srtLoading, setSrtLoading] = useState(false);
  const [srtError, setSrtError] = useState<string | null>(null);
  const [srtReload, setSrtReload] = useState(0);

  const [historyJobs, setHistoryJobs] = useState<JobPayload[] | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [historyReload, setHistoryReload] = useState(0);
  const [deletingJobId, setDeletingJobId] = useState<string | null>(null);
  const [historyActionError, setHistoryActionError] = useState<JobDeleteErrorInfo | null>(null);

  const unsubscribeRef = useRef<(() => void) | null>(null);
  const subscribedJobIdRef = useRef<string | null>(null);
  const jobIdRef = useRef<string | null>(null);

  /** payload 是唯一事实来源；百分比显示单调钳制，不回退。 */
  const applyPayload = useCallback((payload: JobPayload) => {
    if (jobIdRef.current !== null && payload.id !== jobIdRef.current) return;
    setJob(payload);
    setDisplayPercent((prev) => (payload.percent > prev ? payload.percent : prev));
    setSseError(null);
  }, []);

  const openSubscription = useCallback(
    (id: string) => {
      unsubscribeRef.current?.();
      subscribedJobIdRef.current = id;
      unsubscribeRef.current = client.subscribeJob(id, applyPayload, (error) => {
        setSseError(error.message || '本地模拟事件异常');
        client.getJob(id).then(applyPayload).catch(() => undefined);
      });
    },
    [client, applyPayload],
  );

  function resetJobState(): void {
    unsubscribeRef.current?.();
    unsubscribeRef.current = null;
    subscribedJobIdRef.current = null;
    jobIdRef.current = null;
    setJob(null);
    setDisplayPercent(0);
    setSseError(null);
    setCancelError(null);
    setCancelRequesting(false);
    setCues(null);
    setSrtError(null);
  }

  useEffect(() => () => unsubscribeRef.current?.(), []);

  /** 详情深链接：取得内置 payload；未结束的样例任务接入本地事件。 */
  useEffect(() => {
    if (route.view !== 'detail' || !route.jobId) return;
    const id = route.jobId;
    if (job?.id === id) {
      setDetailLoading(false);
      setDetailError(null);
      if (!isTerminal(job.status) && subscribedJobIdRef.current !== id) openSubscription(id);
      return;
    }

    let cancelled = false;
    unsubscribeRef.current?.();
    unsubscribeRef.current = null;
    subscribedJobIdRef.current = null;
    jobIdRef.current = id;
    setJob(null);
    setDisplayPercent(0);
    setSseError(null);
    setCancelError(null);
    setCancelRequesting(false);
    setCues(null);
    setSrtError(null);
    setDetailError(null);
    setDetailLoading(true);
    client
      .getJob(id)
      .then((payload) => {
        if (cancelled || jobIdRef.current !== id) return;
        setJob(payload);
        setDisplayPercent(payload.percent);
        if (!isTerminal(payload.status)) openSubscription(id);
      })
      .catch((error: unknown) => {
        if (cancelled || jobIdRef.current !== id) return;
        if (error instanceof ClientError && error.httpStatus === 404) {
          resetJobState();
          navigate('library', null, true);
          return;
        }
        setDetailError(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        if (!cancelled) setDetailLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [client, route.view, route.jobId, detailAttempt, job?.id, navigate, openSubscription]);

  // 任务库：内置样例 + 本次演示创建的任务。
  useEffect(() => {
    let cancelled = false;
    setHistoryLoading(true);
    setHistoryError(null);
    client
      .listJobs?.()
      .then((payload) => {
        if (!cancelled) setHistoryJobs(payload.jobs);
      })
      .catch((error: unknown) => {
        if (!cancelled) setHistoryError(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        if (!cancelled) setHistoryLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [client, historyReload]);

  useEffect(() => {
    let cancelled = false;
    setVoicesLoading(true);
    setVoicesError(null);
    client
      .listVoices()
      .then((payload) => {
        if (cancelled) return;
        setVoices(payload.voices);
        setSelectedVoiceId((prev) =>
          payload.voices.some((voice) => voice.id === prev)
            ? prev
            : payload.default_voice_id || DEFAULT_VOICE_ID,
        );
      })
      .catch((error: unknown) => {
        if (!cancelled) setVoicesError(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        if (!cancelled) setVoicesLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [client, voicesReload]);

  const jobId = job?.id ?? null;
  const bilingualUrl = job?.artifacts.find((artifact) => artifact.kind === 'bilingual_srt')?.url ?? null;

  useEffect(() => {
    if (!jobId || !bilingualUrl) {
      setCues(null);
      return;
    }
    let cancelled = false;
    setSrtLoading(true);
    setSrtError(null);
    client
      .getArtifactText(jobId, 'bilingual_srt')
      .then((text) => {
        if (!cancelled) setCues(parseSrt(text));
      })
      .catch((error: unknown) => {
        if (!cancelled) setSrtError(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        if (!cancelled) setSrtLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [client, jobId, bilingualUrl, srtReload]);

  async function handleStart(): Promise<void> {
    if (uploading) return;
    setUploadError(null);
    setCancelError(null);
    setSseError(null);
    setUploading(true);
    try {
      const created = await client.createJob(null, selectedVoiceId);
      resetJobState();
      jobIdRef.current = created.id;
      setJob({
        id: created.id,
        status: created.status,
        stage: null,
        percent: 0,
        error: null,
        artifacts: [],
      });
      setDisplayPercent(0);
      openSubscription(created.id);
      setDetailOrigin('workbench');
      setHistoryReload((n) => n + 1);
      navigate('detail', created.id);
    } catch (error) {
      const clientError = error instanceof ClientError ? error : null;
      setUploadError({
        title: '创建演示任务失败',
        code: clientError?.code ?? 'unknown_error',
        message: clientError?.message ?? (error instanceof Error ? error.message : String(error)),
      });
    } finally {
      setUploading(false);
    }
  }

  /** 内置样例任务只读：打开即进入独立详情，由详情路由读取 payload。 */
  function handleOpenHistoryJob(target: JobPayload): void {
    setHistoryActionError(null);
    setDetailOrigin('library');
    navigate('detail', target.id);
  }

  async function handleDeleteJob(target: JobPayload): Promise<void> {
    if (!client.deleteJob || deletingJobId) return;
    setDeletingJobId(target.id);
    setHistoryActionError(null);
    try {
      await client.deleteJob(target.id);
      if (job?.id === target.id) {
        resetJobState();
        navigate('library', null, true);
      }
    } catch (error) {
      const clientError = error instanceof ClientError ? error : null;
      const code = clientError?.code ?? 'unknown_error';
      setHistoryActionError({
        title: code === 'job_not_deletable' ? '任务未处于终态，不能删除（409）' : '删除演示任务失败',
        code,
        message:
          clientError?.message ??
          (error instanceof Error ? error.message : String(error)),
      });
    } finally {
      setDeletingJobId(null);
      setHistoryReload((n) => n + 1);
    }
  }

  async function handleCancel(): Promise<void> {
    if (!job) return;
    const id = job.id;
    setCancelRequesting(true);
    setCancelError(null);
    try {
      const result = await client.cancelJob(id);
      setJob((prev) => (prev && prev.id === id ? { ...prev, status: result.status } : prev));
      client.getJob(id).then(applyPayload).catch(() => undefined);
    } catch (error) {
      setCancelError(error instanceof Error ? error.message : String(error));
      client.getJob(id).then(applyPayload).catch(() => undefined);
    } finally {
      setCancelRequesting(false);
    }
  }

  function handleReconnect(): void {
    if (!job) return;
    setSseError(null);
    openSubscription(job.id);
    client.getJob(job.id).then(applyPayload).catch(() => undefined);
  }

  function handleRestart(): void {
    resetJobState();
    setUploadError(null);
    navigate('workbench');
  }

  const selectedVoice = voices?.find((voice) => voice.id === selectedVoiceId) ?? null;
  const selectedVoiceName = selectedVoice?.name ?? (voicesLoading ? '读取音色中…' : '默认音色');

  return (
    <div className="app-shell demo-shell">
      <a className="skip-link" href="#main-content">跳到主要内容</a>
      <aside className="app-rail">
        <a
          className="brand"
          href="#/workbench"
          onClick={(event) => { event.preventDefault(); navigate('workbench'); }}
          aria-label="DubStudio 工作台首页"
        >
          <span className="tally" data-state={job?.status ?? 'idle'} aria-hidden="true" />
          <span className="brand-text">
            <span className="wordmark">Dub<span className="hack">Studio</span></span>
          </span>
        </a>

        <nav className="primary-nav" aria-label="主要视图">
          <button
            type="button"
            className={route.view === 'workbench' ? 'nav-item active' : 'nav-item'}
            aria-current={route.view === 'workbench' ? 'page' : undefined}
            onClick={() => navigate('workbench')}
          >
            <IconFilmUpload size={18} />
            <span>工作台</span>
          </button>
          <button
            type="button"
            className={route.view === 'library' || route.view === 'detail' ? 'nav-item active' : 'nav-item'}
            aria-current={route.view === 'library' || route.view === 'detail' ? 'page' : undefined}
            onClick={() => navigate('library')}
          >
            <IconDoc size={18} />
            <span>任务库</span>
          </button>
        </nav>

        <div className="rail-demo-note">
          <span className="demo-tag">静态演示</span>
          <p>内置样例与本地样片，不连接本机服务，不上传文件。</p>
        </div>
      </aside>

      <div className="app-main">
        <div className="demo-banner" role="status">
          <span>
            <strong>DubStudio 静态演示</strong>
            ：三视图、六阶段进度、双语字幕与四类产物均为内置只读数据；不会上传文件、不创建真实任务、不请求后端。
          </span>
        </div>

        <main id="main-content" className="view-host" tabIndex={-1}>
          {route.view === 'workbench' ? (
            <CreateTaskView
              mode="demo"
              file={file}
              voices={voices}
              voicesLoading={voicesLoading}
              voicesError={voicesError}
              selectedVoiceId={selectedVoiceId}
              selectedVoiceName={selectedVoiceName}
              uploading={uploading}
              uploadError={uploadError}
              demoScenario={scenario}
              canManageVoices={false}
              deletingVoiceId={null}
              voiceDeleteError={null}
              onSelectFile={(picked) => { setFile(picked); setUploadError(null); }}
              onRejectFile={(message) =>
                setUploadError({ title: '文件校验失败', code: 'invalid_video', message })
              }
              onClearFile={() => setFile(null)}
              onSelectVoice={setSelectedVoiceId}
              onRetryVoices={() => setVoicesReload((n) => n + 1)}
              onDeleteVoice={() => undefined}
              onRegisterVoice={async () => undefined}
              onDemoScenario={setScenario}
              onStart={handleStart}
            />
          ) : null}

          {route.view === 'library' ? (
            <TaskLibraryView
              jobs={historyJobs}
              loading={historyLoading}
              error={historyError}
              activeJobId={job?.id ?? null}
              deletingId={deletingJobId}
              deleteError={historyActionError}
              onRefresh={() => setHistoryReload((n) => n + 1)}
              onOpen={handleOpenHistoryJob}
              onDelete={handleDeleteJob}
              onCreate={() => navigate('workbench')}
            />
          ) : null}

          {route.view === 'detail' ? (
            <TaskDetailView
              job={job}
              loading={detailLoading}
              error={detailError}
              demoMode
              backLabel={detailOrigin === 'workbench' ? '返回工作台' : '返回任务库'}
              displayPercent={displayPercent}
              cues={cues}
              srtLoading={srtLoading}
              srtError={srtError}
              sseError={sseError}
              cancelRequesting={cancelRequesting}
              cancelError={cancelError}
              deleting={deletingJobId !== null}
              deleteError={historyActionError}
              onBack={() => navigate(detailOrigin)}
              onRestart={handleRestart}
              onRetryDetail={() => setDetailAttempt((n) => n + 1)}
              onRetrySrt={() => setSrtReload((n) => n + 1)}
              onConfirmCancel={handleCancel}
              onReconnect={handleReconnect}
              onDelete={job ? () => handleDeleteJob(job) : undefined}
              resolveUrl={(kind: ArtifactKind, disposition: Disposition) =>
                client.artifactUrl(job?.id ?? '', kind, disposition)
              }
            />
          ) : null}
        </main>
      </div>
    </div>
  );
}
