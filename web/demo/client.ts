/**
 * DubStudio 静态演示 client —— 与 web/src/api/ 的生产 client 零共享、零请求。
 * 只实现 JobClient 的只读语义：内置多任务样例 + 本地样片 + 本地定时模拟，
 * 不上传文件、不创建真实任务、不写生产事件、不访问 /api 或任何网络端点。
 */
import type {
  ArtifactKind,
  CreateJobResult,
  DeleteJobResult,
  Disposition,
  JobClient,
  JobPayload,
  JobsPayload,
  JobStatus,
  VoicesPayload,
} from '../src/contract.ts';
import { ClientError, isTerminal } from '../src/contract.ts';
import type { DemoStep } from './data.ts';
import {
  DEMO_BILINGUAL_SRT,
  DEMO_JOBS,
  DEMO_VOICES,
  DEMO_ZH_SRT,
  demoFailureTimeline,
  demoSuccessTimeline,
} from './data.ts';

export type DemoScenario = 'success' | 'failure';

const ARTIFACT_PATH: Record<ArtifactKind, string> = {
  video: './sample.mp4',
  bilingual_srt: './bilingual.srt',
  zh_srt: './zh.srt',
  wav: './sample.wav',
};

/** 与服务端 new_job_id 同构：YYYYMMDDHHMMSS-hex8（任务库时间列据此解析）。 */
function newJobId(now: Date): string {
  const pad = (value: number, width = 2) => String(value).padStart(width, '0');
  const stamp =
    `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}` +
    `${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`;
  const suffix = Math.floor(Math.random() * 0xffffffff)
    .toString(16)
    .padStart(8, '0');
  return `${stamp}-${suffix}`;
}

export interface StaticDemoClient extends JobClient {
  /** 工作台选择的演示场景：成功流程 / 翻译失败流程。 */
  setScenario(scenario: DemoScenario): void;
}

export function createStaticDemoClient(): StaticDemoClient {
  const jobs = new Map<string, JobPayload>();
  const listeners = new Map<string, Set<(payload: JobPayload) => void>>();
  const timers = new Map<string, Set<ReturnType<typeof setTimeout>>>();
  let scenario: DemoScenario = 'success';

  for (const job of DEMO_JOBS) jobs.set(job.id, { ...job });

  function clearTimers(id: string): void {
    const pending = timers.get(id);
    if (!pending) return;
    for (const timer of pending) clearTimeout(timer);
    timers.delete(id);
  }

  function schedule(id: string, steps: DemoStep[]): void {
    const pending = new Set<ReturnType<typeof setTimeout>>();
    timers.set(id, pending);
    let accumulated = 0;
    for (const step of steps) {
      accumulated += step.delay;
      const timer = setTimeout(() => {
        pending.delete(timer);
        emit(id, step.payload);
      }, accumulated);
      pending.add(timer);
    }
  }

  function emit(id: string, payload: JobPayload): void {
    jobs.set(id, payload);
    const set = listeners.get(id);
    if (!set) return;
    for (const listener of Array.from(set)) listener(payload);
  }

  function requireJob(id: string): JobPayload {
    const job = jobs.get(id);
    if (!job) throw new ClientError('not_found', '任务不存在：静态演示只包含内置样例任务。', 404);
    return job;
  }

  return {
    mode: 'demo',

    setScenario(next: DemoScenario) {
      scenario = next;
    },

    async listVoices(): Promise<VoicesPayload> {
      return DEMO_VOICES;
    },

    async listJobs(): Promise<JobsPayload> {
      return {
        jobs: Array.from(jobs.values()).sort((a, b) => (a.id < b.id ? 1 : -1)),
      };
    },

    /** 静态演示不接收文件：忽略入参，只在本机跑一遍内置流程。 */
    async createJob(_file: File | null, _voiceId: string): Promise<CreateJobResult> {
      const id = newJobId(new Date());
      const queued: JobPayload = {
        id,
        status: 'queued',
        stage: null,
        percent: 0,
        error: null,
        artifacts: [],
      };
      jobs.set(id, queued);
      schedule(id, scenario === 'failure' ? demoFailureTimeline(id) : demoSuccessTimeline(id));
      return { id, status: 'queued' };
    },

    async getJob(id: string): Promise<JobPayload> {
      return requireJob(id);
    },

    async cancelJob(id: string): Promise<{ status: JobStatus }> {
      const job = requireJob(id);
      if (isTerminal(job.status)) {
        throw new ClientError('conflict', '任务已处于终态，无法取消。', 409);
      }
      clearTimers(id);
      emit(id, { ...job, status: 'cancelling' });
      const timer = setTimeout(() => {
        const current = jobs.get(id);
        if (current) emit(id, { ...current, status: 'cancelled' });
      }, 1400);
      const pending = new Set<ReturnType<typeof setTimeout>>([timer]);
      timers.set(id, pending);
      return { status: 'cancelling' };
    },

    async deleteJob(id: string): Promise<DeleteJobResult> {
      const job = requireJob(id);
      if (!isTerminal(job.status)) {
        throw new ClientError(
          'job_not_deletable',
          '任务仍处于进行中状态，仅已完成 / 失败 / 已取消的任务可删除。',
          409,
        );
      }
      clearTimers(id);
      jobs.delete(id);
      listeners.delete(id);
      return { id, deleted: true };
    },

    subscribeJob(id, onPayload, onError) {
      if (!jobs.has(id)) {
        onError(new ClientError('not_found', '任务不存在：静态演示只包含内置样例任务。', 404));
        return () => undefined;
      }
      const set = listeners.get(id) ?? new Set();
      set.add(onPayload);
      listeners.set(id, set);
      const current = jobs.get(id);
      if (current) onPayload(current);
      return () => {
        set.delete(onPayload);
        if (set.size === 0) listeners.delete(id);
      };
    },

    artifactUrl(id: string, kind: ArtifactKind, _disposition?: Disposition): string {
      requireJob(id);
      const path = ARTIFACT_PATH[kind];
      if (!path) throw new ClientError('invalid_kind', `非法产物 kind：${kind}`, 400);
      return path;
    },

    async getArtifactText(id: string, kind: 'bilingual_srt' | 'zh_srt'): Promise<string> {
      const job = requireJob(id);
      if (!job.artifacts.some((artifact) => artifact.kind === kind)) {
        throw new ClientError('artifact_missing', '该任务尚未生成此字幕产物。', 404);
      }
      if (kind === 'bilingual_srt') return DEMO_BILINGUAL_SRT;
      return DEMO_ZH_SRT;
    },
  };
}
