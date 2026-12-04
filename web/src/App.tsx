/**
 * 三视图信息架构：工作台创建 / 任务库查找 / 任务详情处理与交付。
 * hash 路由独立可刷新；创建、历史打开与浏览器历史统一进入详情。
 * api/demo 双模式隔离；SSE、服务端 payload 与 localStorage 消费契约保持不变。
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { Glossary, JobPayload, Voice } from './contract.ts';
import { ClientError, DEFAULT_VOICE_ID, isTerminal } from './contract.ts';
import { apiClient } from './api/client.ts';
import type { DemoScenario } from './demo/client.ts';
import { createDemoClient } from './demo/client.ts';
import type { SrtCue } from './lib/srt.ts';
import { parseSrt } from './lib/srt.ts';
import { clearLastJobId, readLastJobId, writeLastJobId } from './lib/lastJob.ts';
import { acceptDisplayPercent } from './lib/progress.ts';
import {
  HISTORY_REFRESH_INTERVAL_MS,
  shouldPollDetail,
  shouldPollHistory,
  shouldRefreshOnVisible,
} from './lib/historyRefresh.ts';
import type { RerunIntent, StatusNote } from './lib/jobFeedback.ts';
import {
  QUEUED_RETRY_NOTE,
  isQueuedRetryConflict,
  keepsFailureFeedback,
  rerunIntentOf,
} from './lib/jobFeedback.ts';
import type { UploadErrorInfo } from './components/CreateTaskView.tsx';
import { CreateTaskView } from './components/CreateTaskView.tsx';
import type { JobDeleteErrorInfo } from './components/JobHistory.tsx';
import { describeRetryError } from './components/JobHistory.tsx';
import {
  GlossaryManagerView,
  describeGlossaryDeleteError,
  describeGlossaryImportError,
} from './components/GlossaryManagerView.tsx';
import { TaskDetailView } from './components/TaskDetailView.tsx';
import { TaskLibraryView } from './components/TaskLibraryView.tsx';
import { IconDoc, IconFilmUpload, IconFolder, IconWarning } from './components/icons.tsx';
import { IconRefresh } from './components/icons.tsx';
import { IconSubtitles } from './components/icons.tsx';
import type { DeskCheckReport } from './lib/desktop.ts';
import { readDesktopBridge } from './lib/desktop.ts';

type Mode = 'api' | 'demo';
/**
 * 三视图骨架不变（工作台/任务库/详情）；`glossary` 是与「音色管理」同级的资源管理视图
 * （DESIGN §8.5：独立视图，不占创建流程、不改三视图的创建→进度→交付主流程）。
 */
type ViewName = 'workbench' | 'library' | 'detail' | 'glossary';
type DetailOrigin = 'workbench' | 'library';
interface RouteState { view: ViewName; jobId: string | null }

function readRoute(): RouteState {
  const raw = window.location.hash;
  if (!raw) {
    const lastJobId = readLastJobId();
    return lastJobId ? { view: 'detail', jobId: lastJobId } : { view: 'workbench', jobId: null };
  }
  const parts = raw.replace(/^#\/?/, '').split('/');
  if (parts[0] === 'jobs' && parts[1]) {
    try { return { view: 'detail', jobId: decodeURIComponent(parts[1]) }; }
    catch { return { view: 'library', jobId: null }; }
  }
  if (parts[0] === 'jobs') return { view: 'library', jobId: null };
  if (parts[0] === 'glossary') return { view: 'glossary', jobId: null };
  return { view: 'workbench', jobId: null };
}

function routeHash(view: ViewName, jobId: string | null = null): string {
  if (view === 'detail' && jobId) return `#/jobs/${encodeURIComponent(jobId)}`;
  if (view === 'library') return '#/jobs';
  if (view === 'glossary') return '#/glossary';
  return '#/workbench';
}

export default function App() {
  const [mode, setMode] = useState<Mode>('api');
  const [demoScenario, setDemoScenario] = useState<DemoScenario>('success');
  const [route, setRoute] = useState<RouteState>(readRoute);
  const [detailOrigin, setDetailOrigin] = useState<DetailOrigin>('library');
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [detailAttempt, setDetailAttempt] = useState(0);
  const client = useMemo(
    () => (mode === 'api' ? apiClient : createDemoClient(demoScenario)),
    [mode, demoScenario],
  );
  const previousClientRef = useRef(client);

  /**
   * 数据目录入口只属于桌面壳：桥存在说明运行在 Electron 内，否则（浏览器/demo）整体隐藏。
   * 入口只把窗口退回 setup 页，数据目录本身由 setup 页确认后再改。
   */
  const [desktopBridge] = useState(() => readDesktopBridge());
  const [dataDirConfirming, setDataDirConfirming] = useState(false);
  const [dataDirSwitching, setDataDirSwitching] = useState(false);
  const [dataDirError, setDataDirError] = useState<string | null>(null);
  const dataDirConfirmRef = useRef<HTMLButtonElement | null>(null);

  /**
   * 环境自检入口：与安装向导第②步共用主进程的只读自检，报告结构一致。
   * 仅在桌面壳内出现；浏览器/demo 模式没有桥，入口整体隐藏。
   */
  const [checkOpen, setCheckOpen] = useState(false);
  const [checkState, setCheckState] = useState<'idle' | 'running' | 'ready' | 'error'>('idle');
  const [checkReport, setCheckReport] = useState<DeskCheckReport | null>(null);
  const [checkError, setCheckError] = useState<string | null>(null);
  const checkCloseRef = useRef<HTMLButtonElement | null>(null);

  const navigate = useCallback((view: ViewName, jobId: string | null = null, replace = false) => {
    const next = { view, jobId };
    const hash = routeHash(view, jobId);
    setRoute(next);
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

  const [voices, setVoices] = useState<Voice[] | null>(null);
  const [voicesLoading, setVoicesLoading] = useState(true);
  const [voicesError, setVoicesError] = useState<string | null>(null);
  const [selectedVoiceId, setSelectedVoiceId] = useState(DEFAULT_VOICE_ID);
  const [voicesReload, setVoicesReload] = useState(0);
  const [deletingVoiceId, setDeletingVoiceId] = useState<string | null>(null);
  const [voiceDeleteError, setVoiceDeleteError] = useState<UploadErrorInfo | null>(null);

  const canManageVoices =
    mode === 'api' &&
    typeof client.createVoice === 'function' &&
    typeof client.deleteVoice === 'function';
  const canManageHistory =
    mode === 'api' &&
    typeof client.listJobs === 'function' &&
    typeof client.deleteJob === 'function' &&
    // 能力门并入 retryJob：demo 只读 client 不实现即无「重新运行」入口（DESIGN §8.1）。
    typeof client.retryJob === 'function';

  /**
   * 术语表（DESIGN §8.5 / §7.9）：可选资源，与音色同为「读列表 + 导入 + 删除」三件事。
   * demo 只读 client 不实现三个方法 → 入口无导入/删除，也不发任何请求（列表按空态呈现）。
   */
  const [glossaries, setGlossaries] = useState<Glossary[] | null>(null);
  const [glossariesLoading, setGlossariesLoading] = useState(false);
  const [glossariesError, setGlossariesError] = useState<string | null>(null);
  const [glossariesReload, setGlossariesReload] = useState(0);
  const [importingGlossary, setImportingGlossary] = useState(false);
  const [deletingGlossaryCourse, setDeletingGlossaryCourse] = useState<string | null>(null);
  const [confirmingGlossaryCourse, setConfirmingGlossaryCourse] = useState<string | null>(null);
  const [glossaryActionError, setGlossaryActionError] = useState<UploadErrorInfo | null>(null);
  const canManageGlossaries =
    mode === 'api' &&
    typeof client.listGlossaries === 'function' &&
    typeof client.importGlossary === 'function' &&
    typeof client.deleteGlossary === 'function';

  /**
   * 失败单元清单（DESIGN §7.10）：只有生产 client 实现 getJobFailures；
   * demo 只读 client 不实现 → 详情页无「查看失败单元」入口，也不发请求。
   */
  const readJobFailures =
    typeof client.getJobFailures === 'function' ? client.getJobFailures.bind(client) : undefined;

  const [file, setFile] = useState<File | null>(null);
  const [uploadError, setUploadError] = useState<UploadErrorInfo | null>(null);
  const [uploading, setUploading] = useState(false);

  const [job, setJob] = useState<JobPayload | null>(null);
  const [displayPercent, setDisplayPercent] = useState(0);
  const [sseError, setSseError] = useState<string | null>(null);
  const [cancelRequesting, setCancelRequesting] = useState(false);
  const [cancelError, setCancelError] = useState<string | null>(null);
  /** 详情页手动/自动刷新（T-068）：刷新中标记与轻量失败提示，不替换页面主体。 */
  const [detailRefreshing, setDetailRefreshing] = useState(false);
  const [detailRefreshError, setDetailRefreshError] = useState<string | null>(null);
  /** 重跑 409「已在队列」的正常状态提示（成功色系，不是报错）。 */
  const [retryNotice, setRetryNotice] = useState<StatusNote | null>(null);
  /** 本次运行是否为重跑（终态→运行中的翻转），决定详情页是否给「全量重译」说明。 */
  const [rerunIntent, setRerunIntent] = useState<RerunIntent | null>(null);

  const [cues, setCues] = useState<SrtCue[] | null>(null);
  const [srtLoading, setSrtLoading] = useState(false);
  const [srtError, setSrtError] = useState<string | null>(null);
  const [srtReload, setSrtReload] = useState(0);

  const [historyJobs, setHistoryJobs] = useState<JobPayload[] | null>(null);
  const [historyLoading, setHistoryLoading] = useState(false);
  const [historyError, setHistoryError] = useState<string | null>(null);
  const [historyReload, setHistoryReload] = useState(0);
  const [deletingJobId, setDeletingJobId] = useState<string | null>(null);
  const [retryingJobId, setRetryingJobId] = useState<string | null>(null);
  const [historyActionError, setHistoryActionError] = useState<JobDeleteErrorInfo | null>(null);

  const unsubscribeRef = useRef<(() => void) | null>(null);
  const subscribedJobIdRef = useRef<string | null>(null);
  const jobIdRef = useRef<string | null>(null);
  /** 当前详情 payload 快照：SSE/轮询回调里读上一帧状态，不依赖闭包里的旧 props。 */
  const jobStateRef = useRef<JobPayload | null>(null);
  jobStateRef.current = job;
  /** 后台刷新标记与列表快照：定时器读 ref，不因列表更新重建 interval。 */
  const historySilentRef = useRef(false);
  const historyJobsRef = useRef<JobPayload[] | null>(null);
  historyJobsRef.current = historyJobs;

  /** 历史拉取入口：silent=后台刷新，不动 loading/错误条。 */
  const requestHistoryRefresh = useCallback((silent = false) => {
    historySilentRef.current = silent;
    setHistoryReload((n) => n + 1);
  }, []);

  /**
   * 服务端 payload 是唯一事实来源（T-067）：百分比照实显示，不再单调钳制——
   * retry/重跑归零与跨阶段回落都是合法更新，只挡非数字与越界值。
   */
  const applyPayload = useCallback((payload: JobPayload) => {
    if (jobIdRef.current !== null && payload.id !== jobIdRef.current) return;
    const previous = jobStateRef.current;
    if (previous && previous.id === payload.id && isTerminal(previous.status) && !isTerminal(payload.status)) {
      // 终态 → 运行中：这一轮是重跑（可能是列表里点的，详情页只看到翻转）。
      // 重译范围按翻转前的快照推断：服务端重跑后会把 failed_unit_count 清零。
      setRerunIntent(rerunIntentOf(previous));
      setDetailRefreshError(null);
    }
    setJob(payload);
    setDisplayPercent((prev) => acceptDisplayPercent(prev, payload.percent));
    setSseError(null);
  }, []);

  const openSubscription = useCallback(
    (id: string) => {
      unsubscribeRef.current?.();
      subscribedJobIdRef.current = id;
      unsubscribeRef.current = client.subscribeJob(id, applyPayload, (error) => {
        setSseError(error.message || '进度事件流（SSE）异常');
        client
          .getJob(id)
          .then(applyPayload)
          .catch(() => undefined);
      });
    },
    [client, applyPayload],
  );

  /**
   * 详情页取数（T-068）：自动轮询与手动刷新走同一函数——GET 权威 payload，
   * 与列表同一刷新节奏（30s、隐藏不发请求）。任务在别处被重跑后这里能拿到
   * 新的运行中状态并补回 SSE；失败不弹错误，只在手动刷新时说清原因。
   */
  const refreshDetailJob = useCallback((manual: boolean) => {
    const id = jobIdRef.current;
    if (!id) return;
    if (manual) {
      setDetailRefreshing(true);
      setDetailRefreshError(null);
    }
    client
      .getJob(id)
      .then((payload) => {
        if (jobIdRef.current !== id) return;
        applyPayload(payload);
        if (!isTerminal(payload.status) && subscribedJobIdRef.current !== id) openSubscription(id);
        setDetailRefreshError(null);
      })
      .catch((error: unknown) => {
        if (jobIdRef.current !== id) return;
        if (!manual) return;
        setDetailRefreshError(
          `刷新失败：${error instanceof Error ? error.message : String(error)} 稍后会自动重试。`,
        );
      })
      .finally(() => {
        if (manual) setDetailRefreshing(false);
      });
  }, [client, applyPayload, openSubscription]);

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
    setRetryingJobId(null);
    setRetryNotice(null);
    setRerunIntent(null);
    setDetailRefreshError(null);
    setDetailRefreshing(false);
  }

  // 模式/场景切换：完整 teardown，回到工作台上传态；首次挂载不得覆盖深链接。
  useEffect(() => {
    if (previousClientRef.current === client) return;
    previousClientRef.current = client;
    resetJobState();
    setUploadError(null);
    setUploading(false);
    setVoiceDeleteError(null);
    setDeletingVoiceId(null);
    setHistoryJobs(null);
    setHistoryError(null);
    setHistoryActionError(null);
    setDeletingJobId(null);
    setDetailError(null);
    setDetailLoading(false);
    navigate('workbench', null, true);
  }, [client, navigate]);

  /**
   * 术语表状态随模式切换重置。单独成块，避免改动上面 T-024 生产隔离投影块
   * （vite.config.ts 按字节替换）——投影后 mode 恒为 'api'，这里只会清回 null。
   */
  useEffect(() => {
    setGlossaries(mode === 'demo' ? [] : null);
    setGlossariesError(null);
    setGlossaryActionError(null);
    setImportingGlossary(false);
    setDeletingGlossaryCourse(null);
    setConfirmingGlossaryCourse(null);
  }, [client, mode]);

  useEffect(() => () => unsubscribeRef.current?.(), []);

  /**
   * 详情深链接与刷新恢复：GET 权威 payload；非终态建立 SSE 全量回放。
   * 404 清恢复键并替换回工作台；其他错误保留当前视图并提供重试。
   */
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
    // 换任务即丢弃上一个任务的重跑意图与提示（重跑判定只在本任务内有效）。
    setRerunIntent(null);
    setRetryNotice(null);
    setDetailRefreshError(null);
    client
      .getJob(id)
      .then((payload) => {
        if (cancelled || jobIdRef.current !== id) return;
        setJob(payload);
        setDisplayPercent(payload.percent);
        if (isTerminal(payload.status)) {
          if (mode === 'api') clearLastJobId();
        } else {
          if (mode === 'api') writeLastJobId(payload.id);
          openSubscription(id);
        }
      })
      .catch((error: unknown) => {
        if (cancelled || jobIdRef.current !== id) return;
        if (error instanceof ClientError && error.httpStatus === 404) {
          if (mode === 'api') clearLastJobId();
          resetJobState();
          navigate('workbench', null, true);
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
  }, [client, mode, route.view, route.jobId, detailAttempt, job?.id, navigate, openSubscription]);

  /**
   * 历史列表加载；demo 只读 client 不提供 listJobs/deleteJob。
   * `historySilentRef` 标记的是一次后台刷新（轮询/回到前台）：不动 loading 与错误条，
   * 避免列表被「加载中」与既有数据来回替换。
   */
  useEffect(() => {
    if (!canManageHistory || !client.listJobs) {
      setHistoryJobs(null);
      return;
    }
    const silent = historySilentRef.current;
    historySilentRef.current = false;
    let cancelled = false;
    if (!silent) {
      setHistoryLoading(true);
      setHistoryError(null);
    }
    client
      .listJobs()
      .then((payload) => {
        if (!cancelled) setHistoryJobs(payload.jobs);
      })
      .catch((error: unknown) => {
        if (cancelled || silent) return;
        setHistoryError(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        if (!cancelled && !silent) setHistoryLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [client, canManageHistory, historyReload]);

  /**
   * 任务库后台刷新（T-067）：页面重新可见时立即拉一次；可见且列表里仍有未结束任务时
   * 按 30s 静默轮询。复用 listJobs，不建第二条 SSE 通道，隐藏页面不发请求。
   */
  useEffect(() => {
    if (!canManageHistory) return;
    const onVisibilityChange = () => {
      if (shouldRefreshOnVisible(document.hidden)) requestHistoryRefresh(true);
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    const timer = window.setInterval(() => {
      if (!shouldPollHistory(document.hidden, historyJobsRef.current)) return;
      requestHistoryRefresh(true);
    }, HISTORY_REFRESH_INTERVAL_MS);
    return () => {
      document.removeEventListener('visibilitychange', onVisibilityChange);
      window.clearInterval(timer);
    };
  }, [canManageHistory, requestHistoryRefresh]);

  /**
   * 详情页自动刷新（T-068）：打开即由路由 effect 取一次，之后每 30s 静默再取一次，
   * 页面从后台回到前台立刻取。与列表共用间隔与隐藏不拉两条约束，但详情页即使当前是
   * 终态也继续轮询——任务可能刚在列表里被重跑，否则详情会永远定格在旧的失败状态。
   * demo 模式由本地 SSE 模拟推进，不额外轮询。
   */
  useEffect(() => {
    if (mode !== 'api' || route.view !== 'detail' || !route.jobId) return;
    const onVisibilityChange = () => {
      if (shouldRefreshOnVisible(document.hidden)) refreshDetailJob(false);
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    const timer = window.setInterval(() => {
      if (!shouldPollDetail(document.hidden, jobIdRef.current)) return;
      refreshDetailJob(false);
    }, HISTORY_REFRESH_INTERVAL_MS);
    return () => {
      document.removeEventListener('visibilitychange', onVisibilityChange);
      window.clearInterval(timer);
    };
  }, [mode, route.view, route.jobId, refreshDetailJob]);

  /**
   * 任务推进即作废旧失败反馈（T-068）：失败通知、重跑 409 提示与刷新失败说明
   * 只在任务仍处 failed/completed_partial 时成立；一旦重新排队/开始生成就清掉，
   * 失败横幅与失败单元面板自身随 status 派生消失（TaskDetailView）。
   */
  useEffect(() => {
    if (!job) return;
    if (keepsFailureFeedback(job)) return;
    setHistoryActionError(null);
    setDetailRefreshError(null);
    // 「已重新排队」提示只在排队期间成立：开始生成或结束后清掉。
    if (job.status !== 'queued') setRetryNotice(null);
  }, [job?.id, job?.status]);

  // 当前任务终态：清恢复键并静默刷新历史；进行中变化同步到任务库行。
  useEffect(() => {
    if (client.mode !== 'api' || !job) return;
    if (isTerminal(job.status)) {
      clearLastJobId();
      requestHistoryRefresh(true);
      return;
    }
    setHistoryJobs((prev) => {
      if (!prev) return prev;
      const exists = prev.some((item) => item.id === job.id);
      return exists
        ? prev.map((item) => (item.id === job.id ? job : item))
        : [job, ...prev];
    });
  }, [client, job, requestHistoryRefresh]);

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

  /**
   * 术语表列表：仅 api 模式且 client 具备三个方法时请求 GET /api/glossaries。
   * demo 不发任何请求（无 API 依赖），按空态呈现只读语义（DESIGN §8.2/§8.5）。
   */
  useEffect(() => {
    if (!canManageGlossaries || !client.listGlossaries) {
      setGlossaries(mode === 'demo' ? [] : null);
      setGlossariesLoading(false);
      setGlossariesError(null);
      return;
    }
    let cancelled = false;
    setGlossariesLoading(true);
    setGlossariesError(null);
    client
      .listGlossaries()
      .then((payload) => {
        if (!cancelled) setGlossaries(payload.glossaries);
      })
      .catch((error: unknown) => {
        if (!cancelled) setGlossariesError(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        if (!cancelled) setGlossariesLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [client, canManageGlossaries, glossariesReload, mode]);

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
      const created = await client.createJob(mode === 'api' ? file : null, selectedVoiceId);
      // 202 创建成功即写恢复键；demo 不触碰生产恢复键。
      if (mode === 'api') writeLastJobId(created.id);
      resetJobState();
      jobIdRef.current = created.id;
      setJob({
        id: created.id,
        status: created.status,
        stage: null,
        percent: 0,
        error: null,
        artifacts: [],
        failed_unit_count: 0,
      });
      setDisplayPercent(0);
      openSubscription(created.id);
      setDetailOrigin('workbench');
      navigate('detail', created.id);
    } catch (error) {
      const clientError = error instanceof ClientError ? error : null;
      const status = clientError?.httpStatus ?? null;
      setUploadError({
        title:
          status === 507
            ? '磁盘空间不足（507）'
            : status === 400
              ? '上传校验失败（400）'
              : '创建任务失败',
        code: clientError?.code ?? 'unknown_error',
        message:
          clientError?.message ??
          (error instanceof Error ? error.message : String(error)),
      });
    } finally {
      setUploading(false);
    }
  }

  /** 注册音色：POST /api/voices；成功后刷新列表并选中新音色。 */
  async function handleRegisterVoice(audio: File, text: string, name: string): Promise<void> {
    if (!client.createVoice) return;
    const created = await client.createVoice(audio, text, name);
    setSelectedVoiceId(created.id);
    setVoicesReload((n) => n + 1);
  }

  /** 删除上传音色；409/404 按错误码语义可读呈现。 */
  async function handleDeleteVoice(voice: Voice): Promise<void> {
    if (!client.deleteVoice || deletingVoiceId) return;
    setDeletingVoiceId(voice.id);
    setVoiceDeleteError(null);
    try {
      await client.deleteVoice(voice.id);
      if (selectedVoiceId === voice.id) setSelectedVoiceId(DEFAULT_VOICE_ID);
      setVoicesReload((n) => n + 1);
    } catch (error) {
      const clientError = error instanceof ClientError ? error : null;
      const code = clientError?.code ?? 'unknown_error';
      const serverMessage =
        clientError?.message ?? (error instanceof Error ? error.message : String(error));
      let title = '删除音色失败';
      let message = serverMessage;
      if (code === 'voice_in_use') {
        title = '音色正在被使用，无法删除（409）';
        message = `「${voice.name}」正被任务引用，不能删除。请先处理引用该音色的任务后再试。服务端信息：${serverMessage}`;
      } else if (code === 'voice_not_deletable') {
        title = '内置音色不可删除（409）';
        message = `「${voice.name}」是内置音色，不支持删除；仅可删除用户上传的音色。服务端信息：${serverMessage}`;
      } else if (clientError?.httpStatus === 404) {
        title = '音色不存在（404）';
        message = `「${voice.name}」可能已被删除，列表将刷新。服务端信息：${serverMessage}`;
        setVoicesReload((n) => n + 1);
      }
      setVoiceDeleteError({ title, code, message });
    } finally {
      setDeletingVoiceId(null);
    }
  }

  /**
   * 导入术语表（DESIGN §7.9）：multipart POST；成功即刷新列表。
   * 400 glossary_invalid / 507 映射为可读错误条，失败向表单抛出以保留用户输入。
   */
  async function handleImportGlossary(course: string, file: File, videos: string[]): Promise<void> {
    if (!client.importGlossary) return;
    setImportingGlossary(true);
    setGlossaryActionError(null);
    try {
      await client.importGlossary(course, file, videos);
      setGlossariesReload((n) => n + 1);
    } catch (error) {
      setGlossaryActionError(describeGlossaryImportError(error));
      throw error;
    } finally {
      setImportingGlossary(false);
    }
  }

  /** 删除课程术语表：二次确认后在行内删除，404/400 可读呈现，结束后刷新列表。 */
  async function handleDeleteGlossary(course: string): Promise<void> {
    if (!client.deleteGlossary || deletingGlossaryCourse) return;
    setConfirmingGlossaryCourse(null);
    setDeletingGlossaryCourse(course);
    setGlossaryActionError(null);
    try {
      await client.deleteGlossary(course);
    } catch (error) {
      setGlossaryActionError(describeGlossaryDeleteError(course, error));
    } finally {
      setDeletingGlossaryCourse(null);
      setGlossariesReload((n) => n + 1);
    }
  }

  /** 历史“查看”：进入独立详情，由详情路由读取权威 payload 并按需接 SSE。 */
  function handleOpenHistoryJob(target: JobPayload): void {
    if (client.mode !== 'api') return;
    setHistoryActionError(null);
    setDetailOrigin('library');
    navigate('detail', target.id);
  }

  /** 删除历史/当前详情任务；仅终态可删，409/404 按冻结错误码呈现。 */
  async function handleDeleteJob(target: JobPayload): Promise<void> {
    if (!client.deleteJob || deletingJobId) return;
    setDeletingJobId(target.id);
    setHistoryActionError(null);
    try {
      await client.deleteJob(target.id);
      if (readLastJobId() === target.id) clearLastJobId();
      if (job?.id === target.id) {
        resetJobState();
        navigate('library', null, true);
      }
    } catch (error) {
      const clientError = error instanceof ClientError ? error : null;
      const code = clientError?.code ?? 'unknown_error';
      const serverMessage =
        clientError?.message ?? (error instanceof Error ? error.message : String(error));
      let title = '删除任务失败';
      let message = serverMessage;
      if (code === 'job_not_deletable') {
        title = '任务未处于终态，不能删除（409）';
        message = `仅已完成/失败/已取消的任务可删除。请先取消该任务，待进入终态后再删除。服务端信息：${serverMessage}`;
      } else if (clientError?.httpStatus === 404) {
        title = '任务不存在（404）';
        message = `任务可能已被删除，列表将刷新。服务端信息：${serverMessage}`;
      }
      setHistoryActionError({ title, code, message });
    } finally {
      setDeletingJobId(null);
      setHistoryReload((n) => n + 1);
    }
  }

  /**
   * 重新运行失败/已取消任务（DESIGN §7.8）：POST retry 返回权威 payload。
   * 成功：写回列表项与当前详情 → 显示进度归零 → 写恢复键 `studyhack.last_job_id`
   * → 当前详情即该任务时以无 Last-Event-ID 的 SSE 全量回放重建进度（不轮询、不伪造本地进度）。
   * 409 job_not_retryable / 404 job_not_found 与删除同型呈现，失败后刷新历史列表；
   * 404 另按既有 404 语义清恢复键并替换回工作台上传态（DESIGN §8.1）。
   */
  async function handleRetryJob(target: JobPayload): Promise<void> {
    if (!client.retryJob || retryingJobId) return;
    setRetryingJobId(target.id);
    setHistoryActionError(null);
    setRetryNotice(null);
    try {
      const payload = await client.retryJob(target.id);
      setHistoryJobs((prev) => {
        if (!prev) return prev;
        const exists = prev.some((item) => item.id === payload.id);
        return exists
          ? prev.map((item) => (item.id === payload.id ? payload : item))
          : [payload, ...prev];
      });
      if (mode === 'api') writeLastJobId(payload.id);
      if (job?.id === payload.id) {
        // T-067：applyPayload 已接受服务端归零（queued/percent=0）首帧，无需先复位。
        applyPayload(payload);
        openSubscription(payload.id);
      }
    } catch (error) {
      const clientError = error instanceof ClientError ? error : null;
      if (clientError?.code === 'job_not_found' || clientError?.httpStatus === 404) {
        // 既有 404 语义（DESIGN §8.1）：任务已不存在 → 清恢复键并回落到工作台上传态。
        if (readLastJobId() === target.id) clearLastJobId();
        resetJobState();
        navigate('workbench', null, true);
      }
      if (isQueuedRetryConflict(error)) {
        // 409 但任务只是「已在队列」：这是正常推进，不弹错误条（T-068）。
        setHistoryActionError(null);
        setRetryNotice(QUEUED_RETRY_NOTE);
        // 当前详情若正是这个任务，立刻对一次账，别让旧失败横幅和「已在排队」并存。
        if (jobIdRef.current === target.id) refreshDetailJob(false);
      } else {
        setRetryNotice(null);
        setHistoryActionError(describeRetryError(target, error));
      }
      setHistoryReload((n) => n + 1);
    } finally {
      setRetryingJobId(null);
    }
  }

  /** 取消：POST cancel 后只采信服务端返回状态；终态由 payload/SSE 回流。 */
  async function handleCancel(): Promise<void> {
    if (!job) return;
    const id = job.id;
    setCancelRequesting(true);
    setCancelError(null);
    try {
      const result = await client.cancelJob(id);
      setJob((prev) => (prev && prev.id === id ? { ...prev, status: result.status } : prev));
      client
        .getJob(id)
        .then(applyPayload)
        .catch(() => undefined);
    } catch (error) {
      setCancelError(error instanceof Error ? error.message : String(error));
      client
        .getJob(id)
        .then(applyPayload)
        .catch(() => undefined);
    } finally {
      setCancelRequesting(false);
    }
  }

  function handleReconnect(): void {
    if (!job) return;
    setSseError(null);
    openSubscription(job.id);
    client
      .getJob(job.id)
      .then(applyPayload)
      .catch(() => undefined);
  }

  function handleRestart(): void {
    resetJobState();
    if (mode === 'api') clearLastJobId();
    setUploadError(null);
    navigate('workbench');
  }

  /** 二次确认：切换只改本应用的数据目录，不迁移、不删除，且会重启本地服务。 */
  function openDataDirConfirm(): void {
    if (!desktopBridge || dataDirSwitching) return;
    setDataDirError(null);
    setDataDirConfirming(true);
  }

  function closeDataDirConfirm(): void {
    if (dataDirSwitching) return;
    setDataDirConfirming(false);
  }

  /** 成功后主进程会替换整个页面为 setup 页，这里保持“处理中”直到跳转发生。 */
  async function handleConfirmReopenSetup(): Promise<void> {
    if (!desktopBridge || dataDirSwitching) return;
    setDataDirSwitching(true);
    setDataDirError(null);
    try {
      await desktopBridge.reopenSetup();
    } catch (error) {
      setDataDirSwitching(false);
      setDataDirError(error instanceof Error ? error.message : String(error));
    }
  }

  async function runEnvironmentCheck(): Promise<void> {
    if (!desktopBridge?.runEnvironmentCheck) return;
    setCheckState('running');
    setCheckError(null);
    try {
      const report = await desktopBridge.runEnvironmentCheck();
      setCheckReport(report);
      setCheckState('ready');
    } catch (error) {
      setCheckState('error');
      setCheckError(error instanceof Error ? error.message : String(error));
    }
  }

  function openEnvironmentCheck(): void {
    setCheckOpen(true);
    void runEnvironmentCheck();
  }

  function closeEnvironmentCheck(): void {
    if (checkState === 'running') return;
    setCheckOpen(false);
  }

  useEffect(() => {
    if (!checkOpen) return;
    checkCloseRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || checkState === 'running') return;
      setCheckOpen(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [checkOpen, checkState]);

  useEffect(() => {
    if (!dataDirConfirming) return;
    dataDirConfirmRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      if (!dataDirSwitching) setDataDirConfirming(false);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [dataDirConfirming, dataDirSwitching]);

  const selectedVoice = voices?.find((voice) => voice.id === selectedVoiceId) ?? null;
  const selectedVoiceName = selectedVoice?.name ?? (voicesLoading ? '读取音色中…' : '默认音色');

  return (
    <div className="app-shell">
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
          <button
            type="button"
            className={route.view === 'glossary' ? 'nav-item active' : 'nav-item'}
            aria-current={route.view === 'glossary' ? 'page' : undefined}
            onClick={() => navigate('glossary')}
          >
            <IconSubtitles size={18} />
            <span>术语表</span>
          </button>
        </nav>

        {desktopBridge ? (
          <div className="rail-settings">
            {desktopBridge.runEnvironmentCheck ? (
              <button
                type="button"
                className="nav-item rail-action"
                aria-label="环境自检"
                title="环境自检"
                onClick={openEnvironmentCheck}
              >
                <IconRefresh size={18} />
                <span>环境自检</span>
              </button>
            ) : null}
            <button
              type="button"
              className="nav-item rail-action"
              aria-label="数据目录"
              title="数据目录"
              onClick={openDataDirConfirm}
            >
              <IconFolder size={18} />
              <span>数据目录</span>
            </button>
          </div>
        ) : null}

      </aside>

      <div className="app-main">
        <header className="app-topbar">
          <div className="mode-switch" role="group" aria-label="运行模式">
            <button
              type="button"
              className={mode === 'api' ? 'mode-btn active' : 'mode-btn'}
              aria-pressed={mode === 'api'}
              onClick={() => setMode('api')}
            >
              生产模式
            </button>
            <button
              type="button"
              className={mode === 'demo' ? 'mode-btn active demo' : 'mode-btn'}
              aria-pressed={mode === 'demo'}
              onClick={() => setMode('demo')}
            >
              Demo 演示
            </button>
          </div>
        </header>

        {mode === 'demo' ? (
          <div className="demo-banner" role="status">
            <IconWarning size={18} />
            <span>
              <strong>DEMO 演示模式</strong>
              ：使用内置只读任务与本地样片。不上传文件、不创建真实任务、不写生产事件；进度为本地模拟。
            </span>
          </div>
        ) : null}

        <main id="main-content" className="view-host" tabIndex={-1}>
          {route.view === 'workbench' ? (
            <CreateTaskView
              mode={mode}
              file={file}
              voices={voices}
              voicesLoading={voicesLoading}
              voicesError={voicesError}
              selectedVoiceId={selectedVoiceId}
              selectedVoiceName={selectedVoiceName}
              uploading={uploading}
              uploadError={uploadError}
              demoScenario={demoScenario}
              canManageVoices={canManageVoices}
              deletingVoiceId={deletingVoiceId}
              voiceDeleteError={voiceDeleteError}
              onSelectFile={(picked) => { setFile(picked); setUploadError(null); }}
              onRejectFile={(message) =>
                setUploadError({ title: '文件校验失败', code: 'invalid_video', message })
              }
              onClearFile={() => setFile(null)}
              onSelectVoice={setSelectedVoiceId}
              onRetryVoices={() => setVoicesReload((n) => n + 1)}
              onDeleteVoice={handleDeleteVoice}
              onRegisterVoice={handleRegisterVoice}
              onDemoScenario={setDemoScenario}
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
              retryingId={retryingJobId}
              deleteError={historyActionError}
              retryNotice={retryNotice}
              onRefresh={() => setHistoryReload((n) => n + 1)}
              onOpen={handleOpenHistoryJob}
              onDelete={handleDeleteJob}
              onRetry={canManageHistory ? handleRetryJob : undefined}
              onCreate={() => navigate('workbench')}
            />
          ) : null}

          {route.view === 'glossary' ? (
            <GlossaryManagerView
              mode={mode}
              glossaries={glossaries}
              loading={glossariesLoading}
              error={glossariesError}
              canManage={canManageGlossaries}
              importing={importingGlossary}
              deletingCourse={deletingGlossaryCourse}
              confirmingCourse={confirmingGlossaryCourse}
              actionError={glossaryActionError}
              onRetry={() => setGlossariesReload((n) => n + 1)}
              onImport={handleImportGlossary}
              onConfirmDelete={setConfirmingGlossaryCourse}
              onCancelConfirm={() => setConfirmingGlossaryCourse(null)}
              onDelete={handleDeleteGlossary}
            />
          ) : null}

          {route.view === 'detail' ? (
            <TaskDetailView
              job={job}
              loading={detailLoading}
              error={detailError}
              demoMode={mode === 'demo'}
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
              retryNotice={retryNotice}
              refreshError={detailRefreshError}
              rerun={rerunIntent}
              refreshing={detailRefreshing}
              onRefresh={mode === 'api' ? () => refreshDetailJob(true) : undefined}
              retrying={retryingJobId !== null && retryingJobId === job?.id}
              onRetry={canManageHistory && job ? () => handleRetryJob(job) : undefined}
              onLoadFailures={job && readJobFailures ? () => readJobFailures(job.id) : undefined}
              onBack={() => navigate(detailOrigin)}
              onRestart={handleRestart}
              onRetryDetail={() => setDetailAttempt((n) => n + 1)}
              onRetrySrt={() => setSrtReload((n) => n + 1)}
              onConfirmCancel={handleCancel}
              onReconnect={handleReconnect}
              onDelete={job ? () => handleDeleteJob(job) : undefined}
              resolveUrl={(kind, disposition) => client.artifactUrl(job?.id ?? '', kind, disposition)}
            />
          ) : null}
        </main>
      </div>

      {desktopBridge && checkOpen ? (
        <div
          className="rail-dialog-scrim"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) closeEnvironmentCheck();
          }}
        >
          <div
            className="rail-dialog rail-dialog-wide"
            role="dialog"
            aria-modal="true"
            aria-labelledby="env-check-title"
            aria-describedby="env-check-note"
          >
            <h2 id="env-check-title">环境自检</h2>
            <p id="env-check-note" className="rail-dialog-note">
              逐项检查运行 Python、FFmpeg、显卡与模型文件。只读检测，不改动任何文件；警告不阻断使用，未通过或无法判定的项目会阻止开始新任务。
            </p>
            {checkState === 'running' ? (
              <p className="rail-check-status">正在检测（显卡与磁盘探测需要几秒）…</p>
            ) : null}
            {checkError ? (
              <p className="rail-dialog-error" role="alert">{checkError}</p>
            ) : null}
            {checkReport ? (
              <>
                <p className="rail-check-status" role="status">
                  {checkReport.ok
                    ? '必需项全部通过，可以继续使用。'
                    : '仍有必需项未通过，请按提示处理后重新检测。'}
                </p>
                <ul className="rail-check-list">
                  {checkReport.items.map((item) => (
                    <li key={item.id} data-status={item.status}>
                      <span className="rail-check-flag">{item.status}</span>
                      <div>
                        <strong>
                          {item.label}
                          {item.required ? null : <em className="rail-check-optional">可选</em>}
                        </strong>
                        {item.detail ? <p className="rail-check-detail">{item.detail}</p> : null}
                        {item.recovery && item.status !== 'PASS'
                          ? <p className="rail-check-recovery">处理：{item.recovery}</p>
                          : null}
                      </div>
                    </li>
                  ))}
                </ul>
              </>
            ) : null}
            <div className="rail-dialog-actions">
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => { void runEnvironmentCheck(); }}
                disabled={checkState === 'running'}
              >
                {checkState === 'running' ? '正在检测…' : '重新检测'}
              </button>
              <button
                ref={checkCloseRef}
                type="button"
                className="btn btn-secondary"
                onClick={closeEnvironmentCheck}
                disabled={checkState === 'running'}
              >
                关闭
              </button>
            </div>
          </div>
        </div>
      ) : null}

      {desktopBridge && dataDirConfirming ? (
        <div
          className="rail-dialog-scrim"
          onMouseDown={(event) => {
            if (event.target === event.currentTarget) closeDataDirConfirm();
          }}
        >
          <div
            className="rail-dialog"
            role="dialog"
            aria-modal="true"
            aria-labelledby="data-dir-dialog-title"
            aria-describedby="data-dir-dialog-note"
          >
            <h2 id="data-dir-dialog-title">切换数据目录</h2>
            <p id="data-dir-dialog-note" className="rail-dialog-note">
              只切换本应用使用的数据目录，不迁移、不删除原目录中的任务与音色。切换会重启本地服务，正在运行的任务会中断。
            </p>
            {dataDirError ? (
              <p className="rail-dialog-error" role="alert">{dataDirError}</p>
            ) : null}
            <div className="rail-dialog-actions">
              <button
                ref={dataDirConfirmRef}
                type="button"
                className="btn btn-primary"
                onClick={() => { void handleConfirmReopenSetup(); }}
                disabled={dataDirSwitching}
              >
                {dataDirSwitching ? '正在停止本地服务…' : '返回设置页'}
              </button>
              <button
                type="button"
                className="btn btn-secondary"
                onClick={closeDataDirConfirm}
                disabled={dataDirSwitching}
              >
                取消
              </button>
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
