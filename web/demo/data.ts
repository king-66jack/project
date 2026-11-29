import bilingualSrt from './content/bilingual.srt?raw';
import zhSrt from './content/zh.srt?raw';

export type DemoStage = 'asr' | 'survey' | 'stage1' | 'tts' | 'compress' | 'render';
export type DemoArtifactKind = 'video' | 'bilingual_srt' | 'zh_srt' | 'wav';

export interface DemoArtifact {
  readonly kind: DemoArtifactKind;
  readonly label: string;
  readonly file: string;
  readonly url: string;
  readonly size: string;
}

export interface DemoJob {
  readonly id: string;
  readonly status: 'succeeded';
  readonly stage: 'render';
  readonly percent: 100;
  readonly voice: string;
  readonly duration: string;
  readonly artifacts: readonly DemoArtifact[];
}

export const DEMO_STAGES: readonly {
  id: DemoStage;
  label: string;
  detail: string;
}[] = Object.freeze([
  { id: 'asr', label: '语音识别', detail: '英文课程转写与强制对齐' },
  { id: 'survey', label: '画面调研', detail: '测量源字幕与画面节奏' },
  { id: 'stage1', label: '语义切分', detail: '保留术语的完整语义单元' },
  { id: 'tts', label: '中文配音', detail: 'Odette 完整单元自然合成' },
  { id: 'compress', label: '时间压缩', detail: '以音频为主轴压缩死时间' },
  { id: 'render', label: '字幕烧录', detail: '英上中下直接烧录并封装' },
]);

export const DEMO_ARTIFACTS: readonly DemoArtifact[] = Object.freeze([
  Object.freeze({
    kind: 'video',
    label: '成片视频',
    file: 'sample.mp4',
    url: './sample.mp4',
    size: '587 KB',
  }),
  Object.freeze({
    kind: 'bilingual_srt',
    label: '双语字幕',
    file: 'bilingual.srt',
    url: './bilingual.srt',
    size: '742 B',
  }),
  Object.freeze({
    kind: 'zh_srt',
    label: '中文字幕',
    file: 'zh.srt',
    url: './zh.srt',
    size: '352 B',
  }),
  Object.freeze({
    kind: 'wav',
    label: '中文配音',
    file: 'sample.wav',
    url: './sample.wav',
    size: '720 KB',
  }),
]);

export const DEMO_JOB: Readonly<DemoJob> = Object.freeze({
  id: 'demo-local-job',
  status: 'succeeded',
  stage: 'render',
  percent: 100,
  voice: 'Odette',
  duration: '15.72 秒',
  artifacts: DEMO_ARTIFACTS,
});

export const DEMO_BILINGUAL_SRT = bilingualSrt;
export const DEMO_ZH_SRT = zhSrt;
