/**
 * DubStudio 静态演示的内置只读数据。
 * 全部内容随构建打包（字幕文本 + 本地样片 web/demo/public/），不请求任何后端接口。
 * payload 形状与 docs/DESIGN.md §3 / §7.2 的 JobPayload 完全同构。
 */
import bilingualSrt from './content/bilingual.srt?raw';
import zhSrt from './content/zh.srt?raw';
import type { Artifact, JobPayload, VoicesPayload } from '../src/contract.ts';

/** 双语 / 中文 SRT 文本直接内联，预览不经过网络。 */
export const DEMO_BILINGUAL_SRT = bilingualSrt;
export const DEMO_ZH_SRT = zhSrt;

/** 内置样片（web/demo/public/，构建后与 index.html 同目录，全部相对引用）。 */
export const DEMO_SAMPLE_META = {
  name: 'sample.mp4（内置本地样片）',
  size: 600273,
  type: 'video/mp4',
};

export const DEMO_VOICES: VoicesPayload = {
  default_voice_id: 'voice_odette',
  voices: [
    { id: 'voice_odette', name: 'Odette', default: true, kind: 'builtin' },
    { id: 'voice_lin', name: '林（示例上传音色）', default: false, kind: 'uploaded' },
  ],
};

/** 四类白名单产物，路径相对 index.html，静态托管在任意子路径下都可用。 */
export const DEMO_ARTIFACTS: Artifact[] = [
  { kind: 'video', url: './sample.mp4' },
  { kind: 'bilingual_srt', url: './bilingual.srt' },
  { kind: 'zh_srt', url: './zh.srt' },
  { kind: 'wav', url: './sample.wav' },
];

const SUCCEEDED_JOB_ID = '20261130104612-7d31ac9e';

/** 任务库内置样例：覆盖成功 / 排队 / 进行中停滞 / 失败 / 取消中 / 已取消。 */
export const DEMO_JOBS: JobPayload[] = [
  {
    id: SUCCEEDED_JOB_ID,
    status: 'succeeded',
    stage: 'render',
    percent: 100,
    error: null,
    artifacts: DEMO_ARTIFACTS,
  },
  {
    id: '20261130110207-9fb2e6a1',
    status: 'queued',
    stage: null,
    percent: 0,
    error: null,
    artifacts: [],
  },
  {
    id: '20261130095830-ce41b8d0',
    status: 'running',
    stage: 'tts',
    percent: 62,
    error: null,
    artifacts: [],
  },
  {
    id: '20261130101944-b02e5f17',
    status: 'failed',
    stage: 'stage1',
    percent: 46,
    error: {
      code: 'translation_failed',
      message:
        '完整语义单元翻译失败：unit_0017 未返回可用译文（缺译），已按硬门停止，双语字幕未生成，后续 TTS / Compress / Render 未执行。修正术语表或换用更长的上下文后重试。（内置示例错误，用于展示失败态。）',
    },
    artifacts: [],
  },
  {
    id: '20261129220107-1a5c9e34',
    status: 'cancelling',
    stage: 'compress',
    percent: 82,
    error: null,
    artifacts: [],
  },
  {
    id: '20261128193005-44fa0c61',
    status: 'cancelled',
    stage: 'tts',
    percent: 70,
    error: null,
    artifacts: [],
  },
];

export interface DemoStep {
  /** 距上一步的毫秒数（仅本地定时模拟，不涉及任何网络请求）。 */
  delay: number;
  payload: JobPayload;
}

function base(id: string): JobPayload {
  return { id, status: 'queued', stage: null, percent: 0, error: null, artifacts: [] };
}

function running(id: string, stage: JobPayload['stage'], percent: number): JobPayload {
  return { ...base(id), status: 'running', stage, percent };
}

/** 成功流程：阶段序 asr→survey→stage1→tts→compress→render，percent 单调前进至 100。 */
export function demoSuccessTimeline(id: string): DemoStep[] {
  return [
    { delay: 500, payload: running(id, 'asr', 4) },
    { delay: 700, payload: running(id, 'asr', 12) },
    { delay: 700, payload: running(id, 'asr', 18) },
    { delay: 800, payload: running(id, 'survey', 30) },
    { delay: 700, payload: running(id, 'survey', 38) },
    { delay: 700, payload: running(id, 'stage1', 46) },
    { delay: 800, payload: running(id, 'stage1', 54) },
    { delay: 800, payload: running(id, 'tts', 62) },
    { delay: 800, payload: running(id, 'tts', 70) },
    { delay: 700, payload: running(id, 'tts', 76) },
    { delay: 700, payload: running(id, 'compress', 82) },
    { delay: 800, payload: running(id, 'compress', 88) },
    { delay: 700, payload: running(id, 'compress', 92) },
    { delay: 700, payload: running(id, 'render', 96) },
    { delay: 800, payload: running(id, 'render', 98) },
    {
      delay: 600,
      payload: { ...base(id), status: 'succeeded', stage: 'render', percent: 100, artifacts: DEMO_ARTIFACTS },
    },
  ];
}

/** 失败流程：stage1 语义单元翻译失败（translation_failed），停在 46%，不登记半成品产物。 */
export function demoFailureTimeline(id: string): DemoStep[] {
  return [
    { delay: 500, payload: running(id, 'asr', 4) },
    { delay: 700, payload: running(id, 'asr', 12) },
    { delay: 700, payload: running(id, 'asr', 18) },
    { delay: 800, payload: running(id, 'survey', 30) },
    { delay: 700, payload: running(id, 'survey', 38) },
    { delay: 900, payload: running(id, 'stage1', 46) },
    {
      delay: 1100,
      payload: {
        ...base(id),
        status: 'failed',
        stage: 'stage1',
        percent: 46,
        error: {
          code: 'translation_failed',
          message:
            '完整语义单元翻译失败：unit_0017 未返回可用译文（缺译），已按硬门停止，双语字幕未生成，后续 TTS / Compress / Render 未执行。修正术语表或换用更长的上下文后重试。（内置示例错误，用于展示失败态。）',
        },
      },
    },
  ];
}
