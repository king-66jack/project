/**
 * Demo 只读 client —— 命名空间 web/src/demo/（DESIGN §8.2）。
 * 与 web/src/api/ 完全隔离：不 import 生产 client、不上传、不创建真实任务、
 * 不写生产事件；仅内置只读 job + 本地样片（web/public/demo/）。
 * 进度为本地定时模拟（明确标注 DEMO），payload 结构与冻结契约同构。
 */
import type { ArtifactKind, Disposition, JobClient, JobPayload } from '../contract.ts';
import { ClientError, isTerminal } from '../contract.ts';
import type { DemoStep } from './data.ts';
import {
  DEMO_BILINGUAL_SRT,
  DEMO_JOB_ID,
  DEMO_VOICES,
  DEMO_ZH_SRT,
  demoCancelledPayload,
  demoCancellingPayload,
  demoFailureTimeline,
  demoSuccessTimeline,
} from './data.ts';

export type DemoScenario = 'success' | 'failure';

const DEMO_ARTIFACT_PATHS: Record<ArtifactKind, string> = {
  video: '/demo/sample.mp4',
  bilingual_srt: '/demo/bilingual.srt',
  zh_srt: '/demo/zh.srt',
  wav: '/demo/sample.wav',
};

export function createDemoClient(scenario: DemoScenario = 'success'): JobClient {
  let current: JobPayload | null = null;
  let timers: ReturnType<typeof setTimeout>[] = [];
  const listeners = new Set<(payload: JobPayload) => void>();

  function clearTimers(): void {
    for (const timer of timers) clearTimeout(timer);
    timers = [];
  }

  function emit(payload: JobPayload): void {
    current = payload;
    for (const listener of Array.from(listeners)) listener(payload);
  }

  function schedule(steps: DemoStep[]): void {
    let accumulated = 0;
    for (const step of steps) {
      accumulated += step.delay;
      timers.push(setTimeout(() => emit(step.payload), accumulated));
    }
  }

  function requireJob(id: string): JobPayload {
    if (id !== DEMO_JOB_ID || !current) {
      throw new ClientError('not_found', 'Demo 任务不存在（内置只读任务仅一个）。', 404);
    }
    return current;
  }

  return {
    mode: 'demo',

    async listVoices() {
      return DEMO_VOICES;
    },

    /** Demo 不上传任何文件：忽略入参文件，仅启动内置只读 job 的本地模拟。 */
    async createJob(_file: File | null, _voiceId: string) {
      clearTimers();
      current = {
        id: DEMO_JOB_ID,
        status: 'queued',
        stage: null,
        percent: 0,
        error: null,
        artifacts: [],
      };
      schedule(scenario === 'failure' ? demoFailureTimeline() : demoSuccessTimeline());
      return { id: DEMO_JOB_ID, status: 'queued' as const };
    },

    async getJob(id: string) {
      return requireJob(id);
    },

    async cancelJob(id: string) {
      const job = requireJob(id);
      if (isTerminal(job.status)) {
        throw new ClientError('conflict', '任务已处于终态，无法取消。', 409);
      }
      clearTimers();
      emit(demoCancellingPayload(job));
      timers.push(setTimeout(() => emit(demoCancelledPayload(job)), 1200));
      return { status: 'cancelling' as const };
    },

    subscribeJob(id, onPayload, onError) {
      if (id !== DEMO_JOB_ID) {
        onError(new ClientError('not_found', 'Demo 任务不存在。', 404));
        return () => undefined;
      }
      listeners.add(onPayload);
      if (current) onPayload(current);
      return () => {
        listeners.delete(onPayload);
      };
    },

    artifactUrl(id: string, kind: ArtifactKind, _disposition?: Disposition) {
      requireJob(id);
      const path = DEMO_ARTIFACT_PATHS[kind];
      if (!path) {
        throw new ClientError('invalid_kind', `非法产物 kind：${kind}`, 400);
      }
      return path;
    },

    async getArtifactText(id: string, kind: 'bilingual_srt' | 'zh_srt') {
      requireJob(id);
      if (kind === 'bilingual_srt') return DEMO_BILINGUAL_SRT;
      if (kind === 'zh_srt') return DEMO_ZH_SRT;
      throw new ClientError('invalid_kind', 'Demo 仅支持 SRT 文本预览。', 400);
    },
  };
}