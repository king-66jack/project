/**
 * 冻结契约类型与常量 —— 来源 docs/DESIGN.md §3（数据契约）、§7（字段级 API）。
 * 中立模块：api/ 与 demo/ 共享类型，但各自 client 实现完全隔离（DESIGN §8.2）。
 * 本文件不得引入任何有副作用的生产逻辑。
 */

/**
 * 状态枚举 7 值：`completed_partial`（部分完成）为 T-060/T-062 裁决 a 新增终态
 * ——单元级翻译失败未达 systemic 阈值时仍照常出片，失败单元以英文原文占位（SPEC §6）。
 */
export type JobStatus =
  | 'queued'
  | 'running'
  | 'cancelling'
  | 'succeeded'
  | 'failed'
  | 'cancelled'
  | 'completed_partial';

/** 阶段枚举：payload 结构不变，仅既有枚举增加 compress 展示（DESIGN §7.5）。 */
export type Stage = 'asr' | 'survey' | 'stage1' | 'tts' | 'compress' | 'render';

/** 白名单产物 kind，仅四类（DESIGN §7.6）。 */
export type ArtifactKind = 'video' | 'bilingual_srt' | 'zh_srt' | 'wav';

export type Disposition = 'inline' | 'attachment';

export interface JobError {
  code: string;
  message: string;
}

export interface Artifact {
  kind: ArtifactKind;
  url: string;
}

/** GET /api/jobs/{id} 与 SSE data 完全同构的 payload（DESIGN §7.2 / §7.5）。 */
export interface JobPayload {
  id: string;
  status: JobStatus;
  stage: Stage | null;
  percent: number;
  error: JobError | null;
  artifacts: Artifact[];
  /**
   * 翻译单元失败数（DESIGN §7.2 增补，缺省 0）：列表项/SSE/retry 返回同构携带。
   * 旧 `job.json` 缺键读 0，故类型为可选；消费方一律经 `failedUnitCount()` 归一。
   */
  failed_unit_count?: number;
}

/** 音色来源（DESIGN §7.4，Lead 批准新增字段）：builtin=内置，uploaded=用户上传。 */
export type VoiceKind = 'builtin' | 'uploaded';

export interface Voice {
  id: string;
  name: string;
  default: boolean;
  kind: VoiceKind;
}

/** GET /api/voices（DESIGN §7.4）。 */
export interface VoicesPayload {
  default_voice_id: string;
  voices: Voice[];
}

/** POST /api/jobs 202 响应（DESIGN §7.1）。 */
export interface CreateJobResult {
  id: string;
  status: 'queued';
}

export const DEFAULT_VOICE_ID = 'voice_odette';

/** POST /api/voices 冻结上限（DESIGN §7.4）：20 MiB = 20971520 字节（二进制口径）。 */
export const VOICE_AUDIO_MAX_BYTES = 20 * 1024 * 1024;
/** 参考文本上限 500 字；名称 1–40 字。时长 3–30s 以服务端校验为准（400 可读展示）。 */
export const VOICE_TEXT_MAX_CHARS = 500;
export const VOICE_NAME_MAX_CHARS = 40;

/** DELETE /api/voices/{id} 200 响应（DESIGN §7.4）。 */
export interface DeleteVoiceResult {
  id: string;
  deleted: boolean;
}

/**
 * 术语表来源（DESIGN §7.9）：builtin=随安装包分发且未被用户覆盖，
 * imported=用户导入（覆盖内置表后也算 imported）。
 */
export type GlossaryKind = 'builtin' | 'imported';

/** GET /api/glossaries 单项（DESIGN §7.9，字段固定，不增不减）。 */
export interface Glossary {
  course: string;
  term_count: number;
  videos: string[];
  updated_at: string | null;
  kind: GlossaryKind;
}

/** GET /api/glossaries 200 响应（DESIGN §7.9）：列出课程映射内的全部 course。 */
export interface GlossariesPayload {
  glossaries: Glossary[];
}

/** POST /api/glossaries/{course} 201 响应（DESIGN §7.9）：skipped=被剔除的非法条目数。 */
export interface ImportGlossaryResult {
  course: string;
  term_count: number;
  skipped: number;
  kind: 'imported';
}

/** DELETE /api/glossaries/{course} 200 响应（DESIGN §7.9）：不存在 404 glossary_not_found。 */
export interface DeleteGlossaryResult {
  course: string;
  deleted: boolean;
}

/**
 * 术语表导入冻结上限（DESIGN §7.9）：5 MiB = 5242880 字节（二进制口径，二进制流式计数）。
 * 前端据此预校验，超限不发请求；服务端仍以 400 glossary_invalid / 507 为准。
 */
export const GLOSSARY_FILE_MAX_BYTES = 5242880;

/** course 路径参数冻结约束（DESIGN §7.9），前端预校验同一口径。 */
export const GLOSSARY_COURSE_PATTERN = /^[a-z0-9][a-z0-9_]{0,31}$/;

/** GET /api/jobs 200 响应（DESIGN §7.7）：元素与 §7.2 payload 同构，按 id 降序。 */
export interface JobsPayload {
  jobs: JobPayload[];
}

/** DELETE /api/jobs/{id} 200 响应（DESIGN §7.7）：仅终态可删，409 job_not_deletable。 */
export interface DeleteJobResult {
  id: string;
  deleted: boolean;
}

/**
 * 失败翻译单元（DESIGN §7.10 / §5.19）：`units[]` 由服务端逐条透传 failures.json，
 * 前端不裁剪、不改写；`violations` 形态为服务端审计结构（`{check,reason,level,…}`），
 * 渲染层经 `lib/failures.ts` 容错读取，不在此处收紧类型。
 */
export interface FailureUnit {
  unit_id: string;
  status: 'failed';
  violations: unknown[];
  retries: number;
  fallback_text: string;
}

/** §7.10 三形状：completed_partial=有失败单元但已出片；systemic=达阈值未出片；none=无清单。 */
export type FailuresStatus = 'completed_partial' | 'systemic' | 'none';

/** GET /api/jobs/{id}/failures 200 响应（DESIGN §7.10，字段集冻结）。 */
export interface JobFailures {
  schema_version: number;
  status: FailuresStatus;
  failed_unit_count: number;
  units: FailureUnit[];
  video: string | null;
  generated_at: string | null;
}

/**
 * 刷新恢复 localStorage 键名（SPEC §5 / DESIGN §8.1，Lead 冻结，不得改名）。
 * 仅生产模式读写；demo 只读演示不触碰该键。
 */
export const LAST_JOB_ID_KEY = 'studyhack.last_job_id';

/** 与后端 server/runner/stages.py 实际执行序一致：survey 测量 ASR 产出的源字幕，依赖 ASR 在先。 */
export const STAGE_ORDER: readonly Stage[] = [
  'asr',
  'survey',
  'stage1',
  'tts',
  'compress',
  'render',
];

export const STAGE_LABELS: Record<Stage, string> = {
  survey: '画面调研',
  asr: '语音识别',
  stage1: '语义切分',
  tts: '中文配音',
  compress: '时间压缩',
  render: '字幕烧录',
};

export const STATUS_LABELS: Record<JobStatus, string> = {
  queued: '排队中',
  running: '生成中',
  cancelling: '取消中',
  succeeded: '已完成',
  failed: '失败',
  cancelled: '已取消',
  completed_partial: '部分完成',
};

export const ARTIFACT_ORDER: readonly ArtifactKind[] = [
  'video',
  'bilingual_srt',
  'zh_srt',
  'wav',
];

export const ARTIFACT_LABELS: Record<ArtifactKind, string> = {
  video: '成片视频（MP4）',
  bilingual_srt: '双语字幕（SRT）',
  zh_srt: '中文字幕（SRT）',
  wav: '中文配音（WAV）',
};

const TERMINAL_STATUSES: readonly JobStatus[] = [
  'succeeded',
  'failed',
  'cancelled',
  // 部分完成同样是终态：已出片、不再有进程在跑（T-060 裁决 a）。
  'completed_partial',
];

export function isTerminal(status: JobStatus): boolean {
  return TERMINAL_STATUSES.includes(status);
}

/** 部分完成：出片成功但存在未通过校验的翻译单元（DESIGN §8.1 徽标判定唯一口径）。 */
export function isPartialSuccess(job: Pick<JobPayload, 'status'>): boolean {
  return job.status === 'completed_partial';
}

/** `failed_unit_count` 归一（§7.2 缺省 0）：旧响应缺键、非数字、负数一律按 0。 */
export function failedUnitCount(job: Pick<JobPayload, 'failed_unit_count'>): number {
  const count = job.failed_unit_count;
  if (typeof count !== 'number' || !Number.isFinite(count) || count <= 0) return 0;
  return Math.floor(count);
}

/** 统一错误形状：后端错误体为 {code,message}；httpStatus 为 null 表示网络/本地错误。 */
export class ClientError extends Error {
  readonly code: string;
  readonly httpStatus: number | null;

  constructor(code: string, message: string, httpStatus: number | null = null) {
    super(message);
    this.name = 'ClientError';
    this.code = code;
    this.httpStatus = httpStatus;
  }
}

/**
 * 双模式共同接口。生产实现位于 web/src/api/，demo 只读实现位于 web/src/demo/，
 * 两者命名空间独立，demo 不得复用生产 client（DESIGN §8.2）。
 */
export interface JobClient {
  readonly mode: 'api' | 'demo';
  listVoices(): Promise<VoicesPayload>;
  /**
   * 音色管理（DESIGN §7.4）：仅生产 client 实现；demo 只读 client 不实现
   * （不注册、不删除，命名空间隔离不变，DESIGN §8.2）。UI 以方法是否存在决定是否展示管理入口。
   */
  createVoice?(audio: File, text: string, name: string): Promise<Voice>;
  deleteVoice?(id: string): Promise<DeleteVoiceResult>;
  /**
   * 历史任务（DESIGN §7.7）：仅生产 client 实现；demo 只读 client 不实现
   * （不提供历史/删除，不写生产事件，DESIGN §8.2）。UI 以方法是否存在决定展示。
   */
  listJobs?(): Promise<JobsPayload>;
  deleteJob?(id: string): Promise<DeleteJobResult>;
  /**
   * 重跑任务（DESIGN §7.8）：`POST /api/jobs/{id}/retry` → 200 完整 payload
   * （status=queued / stage=null / percent=0 / error=null，artifacts 保留）。
   * 仅 failed/cancelled 可重跑，其余 409 job_not_retryable，不存在 404 job_not_found。
   * 仅生产 client 实现；demo 只读 client 不实现（UI 以方法是否存在决定展示入口）。
   */
  retryJob?(id: string): Promise<JobPayload>;
  /**
   * 失败翻译单元清单（DESIGN §7.10）：`GET /api/jobs/{id}/failures` → 200 三形状，
   * `failures.json` 缺失/损坏由服务端兜底为 `status:"none"` 空形状（不是错误）。
   * 仅生产 client 实现；demo 只读 client 不实现（UI 以方法是否存在决定「查看失败单元」入口）。
   */
  getJobFailures?(id: string): Promise<JobFailures>;
  /**
   * 课程术语表（DESIGN §7.9）：术语表是**可选资源**——有表默认启用术语门，
   * 无表自动跳过、翻译照常（SPEC §8）。仅生产 client 实现；demo 只读 client 不实现
   * （不列真实表、不导入、不删除，无 API 依赖，DESIGN §8.2/§8.5）。
   * UI 以方法是否存在决定是否展示管理入口（照 createVoice/deleteVoice 的能力门控型）。
   */
  listGlossaries?(): Promise<GlossariesPayload>;
  importGlossary?(course: string, file: File, videos?: string[]): Promise<ImportGlossaryResult>;
  deleteGlossary?(course: string): Promise<DeleteGlossaryResult>;
  createJob(file: File | null, voiceId: string): Promise<CreateJobResult>;
  getJob(id: string): Promise<JobPayload>;
  cancelJob(id: string): Promise<{ status: JobStatus }>;
  /** 建立进度事件流（api=SSE，demo=本地模拟），返回关闭函数。禁止长任务轮询。 */
  subscribeJob(
    id: string,
    onPayload: (payload: JobPayload) => void,
    onError: (error: Error) => void,
  ): () => void;
  artifactUrl(id: string, kind: ArtifactKind, disposition?: Disposition): string;
  getArtifactText(id: string, kind: 'bilingual_srt' | 'zh_srt'): Promise<string>;
}