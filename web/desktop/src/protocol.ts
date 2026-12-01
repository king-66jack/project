export type SetupPhase = 'choose' | 'checking' | 'starting' | 'ready' | 'error';
export type StepState = 'pending' | 'active' | 'done' | 'error';

export interface SetupStep {
  id: 'data' | 'project' | 'service';
  label: string;
  detail: string;
  state: StepState;
}

export interface SetupIssue {
  code: string;
  message: string;
  recovery: string;
}

/* ------------------------------------------------------------------ T-034 */

/** 向导四步（首次使用）。第 ③ 步未通过前不得进入工作台。 */
export type WizardStepId = 'data' | 'checks' | 'install' | 'complete';

export type CheckStatus = 'PASS' | 'WARN' | 'FAIL' | 'UNKNOWN';

/**
 * 自检必需项集合（T-034 §5 冻结）。`ollama` 是唯一 `required=false` 的可选项，
 * 因此不参与 onboarding 完成标记的 checks_digest。
 */
export const REQUIRED_CHECK_IDS = [
  'python_runtime',
  'ffmpeg',
  'ffprobe',
  'gpu',
  'vram',
  'model_asr',
  'model_tts',
  'disk',
] as const;

export interface SetupCheckItem {
  id: string;
  label: string;
  status: CheckStatus;
  required: boolean;
  detail: string;
  recovery: string;
  /**
   * T-037：该项的 FAIL 能否由第③步安装/下载修复。脚本未提供时由 main 的
   * INSTALLABLE_CHECK_IDS 常量回退，UI 不得自行分类。
   */
  installable?: boolean;
}

/**
 * T-037 §1/§实现要点 1：②→③ 放行判定的唯一载体（main 计算，UI 只渲染）。
 * `nextLabel` 只取三档固定文案，渲染层不拼字符串。
 */
export interface SetupChecksGate {
  /** 可安装类 FAIL（不阻断②→③，进③勾选同意后修复）。 */
  installableFail: string[];
  /** 非安装类 FAIL（阻断②→③，须手工修复）。 */
  nonInstallableFail: string[];
  /** 未判定项（可安装类与非安装类都阻断，UNKNOWN≠PASS）。 */
  unknown: string[];
  canAdvanceToInstall: boolean;
  nextLabel: string;
}

export interface SetupCheckReport {
  schema_version: number;
  generated_at: string;
  ok: boolean;
  items: SetupCheckItem[];
}

export interface SetupPlanStep {
  step_id: string;
  title: string;
  target: string;
  /** T-039：模型步骤写 `models_root`；T-040 按它分卷（不再用数据目录代表模型卷）。 */
  writes: 'runtime_root' | 'models_root' | 'data_directory';
  estimated_bytes: number | null;
  workflow: string;
  source: {
    status: string;
    index_url: string | null;
    torch_index: { probe_candidates: string[]; fallback: string } | null;
    hf_endpoint: string | null;
    sha256: string;
  };
  commands: string[];
  /**
   * 仅 `step_id` 以 `runtime_` 开头的步骤会带该键：该运行时 venv 是否已装好
   * （venv python 存在 + marker 指纹匹配的轻量判定，不是安装流程用的完整
   * `venv_installed`）。模型步骤与旧主进程没有该键，`undefined` 表示“不适用”，
   * 不得当作未安装；② 自检页只据此显示告知条，不参与 `checksGate`。
   */
  ready?: boolean;
}

export interface SetupPlan {
  schema_version: number;
  plan_id: string;
  generated_at: string;
  project_root: string;
  data_directory: string;
  runtime_root: string;
  /**
   * T-039/T-040：模型根（安装态 `<安装目录>\models`）。旧服务端不转发该值时缺省，
   * ③ 分卷按 `data_directory` 如实回退，不得假装它是安装目录卷。
   */
  models_root?: string;
  python: string;
  read_only: boolean;
  requires_consent: boolean;
  executable: boolean;
  index_url: string;
  hf_endpoint: string;
  steps: SetupPlanStep[];
  steps_total: number;
  blocked_reason?: string | null;
  blocked_message?: string;
  source_status?: string;
}

/** 冻结的 `studyhack:setup:progress` payload（main → renderer 事件）。 */
export interface SetupProgress {
  run_id: string;
  step_id: string;
  step_index: number;
  step_total: number;
  phase: 'start' | 'progress' | 'done' | 'error';
  percent: number;
  message: string;
}

/** 磁盘预检摘要：按卷合并计划体积，只用于展示，不替代脚本内的预检。 */
export interface SetupDiskVolume {
  label: string;
  path: string;
  requiredBytes: number;
  freeBytes: number;
  sufficient: boolean;
}

export interface SetupInstallStepState {
  step_id: string;
  title: string;
  percent: number;
  phase: 'pending' | 'start' | 'progress' | 'done' | 'error';
  message: string;
}

export interface SetupInstallResult {
  status: string;
  code?: string;
  message?: string;
  log_path?: string;
  retryable?: boolean;
}

export interface SetupInstallState {
  state: 'idle' | 'running' | 'succeeded' | 'failed' | 'cancelled';
  runId: string | null;
  progress: SetupProgress | null;
  steps: SetupInstallStepState[];
  logTail: string[];
  error: SetupIssue | null;
  notice: string | null;
  result: SetupInstallResult | null;
}

export interface SetupConsent {
  planId: string;
  acceptedAt: string;
}

export interface SetupWizardState {
  step: WizardStepId;
  index: number;
  /** 源码树开发者覆盖（仅 dev）：允许提示后绕过自检进入工作台。 */
  devBypass: boolean;
  modelsDirectory: string;
  runtimeDirectory: string;
  /**
   * 运行时根来源档位（T-040 冻结契约 6）：`packaged` = 安装态固定 `<安装目录>\runtime`；
   * `env` / `legacy_default` 只在开发态出现。
   */
  runtimeDirectorySource: 'packaged' | 'env' | 'legacy_default';
  /** T-040：① 运行时路径只读展示，不提供选择/编辑/恢复默认控件。 */
  runtimeDirectoryReadOnly: boolean;
  /** T-040：安装态被固定根忽略的根 env（可见说明，非空时 ① 显示一行）。 */
  ignoredRootEnv: string[];
  /**
   * T-040：① 旧数据只读提示（≤3 条绝对路径：旧 `%APPDATA%\studyHack\runtime`
   * 或旧数据目录下的 models/jobs/voices）。为空即不显示；不提供删除/迁移。
   */
  legacyDataPaths: string[];
  /** @deprecated T-040 起 ① 不再有“恢复默认运行时目录”：恒等于 {@link runtimeDirectory}。 */
  runtimeDirectoryDefault: string;
  /** @deprecated T-040 起 ① 不再预填/落盘运行时目录：恒为 false。 */
  runtimeDirectoryPrefilled: boolean;
  /** @deprecated T-040 起运行时根不可在向导内切换：恒为 false。 */
  runtimeMigrationRequired: boolean;
  /** 运行时根所在盘的可用字节；-1 表示未知。 */
  runtimeDirectoryFreeBytes: number;
  /** 运行时根当前占用字节；null 表示未统计/超时。 */
  runtimeDirectoryUsedBytes: number | null;
  onboardingCompleted: boolean;
  onboardingCompletedAt: string | null;
  checks: {
    state: 'idle' | 'running' | 'done' | 'error';
    report: SetupCheckReport | null;
    error: SetupIssue | null;
  };
  /** ② 门禁（T-037 §1）：UI 一律读它，不得本地重算分类。 */
  checksGate: SetupChecksGate;
  plan: {
    state: 'idle' | 'loading' | 'ready' | 'error';
    value: SetupPlan | null;
    error: SetupIssue | null;
    disk: SetupDiskVolume[] | null;
  };
  consent: SetupConsent | null;
  install: SetupInstallState;
}

export interface SetupSnapshot {
  phase: SetupPhase;
  title: string;
  description: string;
  defaultDataDirectory: string;
  dataDirectory: string;
  previousDataDirectory: string | null;
  legacyDataDirectory: string | null;
  projectRoot: string | null;
  acknowledgementRequired: boolean;
  canContinue: boolean;
  issue: SetupIssue | null;
  steps: SetupStep[];
  wizard: SetupWizardState;
}

export const DESKTOP_CHANNELS = {
  getState: 'studyhack:setup:get-state',
  chooseDirectory: 'studyhack:setup:choose-directory',
  useDirectory: 'studyhack:setup:use-directory',
  reopenSetup: 'studyhack:setup:reopen',
  retry: 'studyhack:setup:retry',
  openData: 'studyhack:setup:open-data',
  quit: 'studyhack:setup:quit',
  stateChanged: 'studyhack:setup:state-changed',
  // T-034 §7：只新增，不复用、不改名。
  check: 'studyhack:setup:check',
  plan: 'studyhack:setup:plan',
  consent: 'studyhack:setup:consent',
  installStart: 'studyhack:setup:install-start',
  installCancel: 'studyhack:setup:install-cancel',
  progress: 'studyhack:setup:progress',
  // T-037 §10：新增 1 个通道（只增不改）。
  runtimeDirectory: 'studyhack:setup:runtime-directory',
} as const;

export interface StudyHackDesktopBridge {
  getState(): Promise<SetupSnapshot>;
  chooseDataDirectory(): Promise<string | null>;
  useDataDirectory(directory: string, acknowledgeSwitch: boolean): Promise<void>;
  /** 从工作台退回数据目录设置页：只停本地服务，不改数据目录与 settings。 */
  reopenSetup(): Promise<void>;
  retry(): Promise<void>;
  /** 无参 = 数据目录；'runtime' = 当前运行时根；绝对路径 = 指定目录（T-037“打开旧目录”）。 */
  openDataDirectory(target?: 'data' | 'runtime' | string): Promise<void>;
  quit(): Promise<void>;
  /** 只读环境自检（向导②与工作台 rail 共用同一报告）。 */
  runEnvironmentCheck(): Promise<SetupCheckReport>;
  /** 只读安装计划：不写文件、不下载。 */
  loadInstallPlan(): Promise<SetupPlan>;
  /** 显式同意门：accepted 必须与当前 plan_id 一次提交。 */
  grantInstallConsent(planId: string, accepted: boolean): Promise<SetupConsent>;
  /** 已同意后才启动安装；立即返回本次 run_id，进度经 onSetupProgress 到达。 */
  startInstall(planId: string): Promise<{ run_id: string }>;
  cancelInstall(runId: string): Promise<{ cancelled: boolean }>;
  onSetupProgress(listener: (progress: SetupProgress) => void): () => void;
  /** T-037：选择运行时目录；仅返回路径，不落盘、不创建（校验在 useRuntimeDirectory）。 */
  chooseRuntimeDirectory(): Promise<string | null>;
  /**
   * T-037：保存运行时目录。`accepted` 为“视旧环境为未安装”的二次确认；
   * 已装环境且目录变化时未勾选会被拒绝。
   */
  useRuntimeDirectory(directory: string, accepted: boolean): Promise<SetupSnapshot>;
}

declare global {
  interface Window {
    studyHackDesktop: StudyHackDesktopBridge;
  }
}
