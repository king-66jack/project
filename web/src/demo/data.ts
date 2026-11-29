/**
 * Demo 内置只读数据 —— 命名空间 web/src/demo/（DESIGN §8.2）。
 * 样片为本地文件（web/public/demo/，复制自本机 workspace/smoke30 真实产物），
 * 不使用任何远程样片；SRT 文本内置，预览不依赖后端。
 */
import type { Artifact, JobPayload, Stage, VoicesPayload } from '../contract.ts';

export const DEMO_JOB_ID = 'demo-local-job';

export const DEMO_VOICES: VoicesPayload = {
  default_voice_id: 'voice_odette',
  voices: [{ id: 'voice_odette', name: 'Odette', default: true, kind: 'builtin' }],
};

export const DEMO_SAMPLE_META = {
  name: 'sample.mp4（内置本地样片）',
  size: 600273,
  type: 'video/mp4',
};

export const DEMO_BILINGUAL_SRT = `1
00:00:00,000 --> 00:00:11,689
Is as follows: You have your own personal computer that exchanges packets with a with a different server in the network. So, take the simple diagram where you send data from your computer, which goes through your home router, and travels across the internet to reach the YouTube server.
如下：你有自己的个人电脑交换数据包，与网络中的另一台服务器通信，我们来看一个简单示意图，数据从你的电脑经家庭路由器，穿越互联网到达YouTube服务器

2
00:00:11,989 --> 00:00:15,712
Now, here what I've done is we've made the YouTube server as one single host, and it's not possible.
现在我将YouTube服务器设为一个主机，这是不可能的
`;

export const DEMO_ZH_SRT = `1
00:00:00,000 --> 00:00:11,689
如下：你有自己的个人电脑交换数据包，与网络中的另一台服务器通信，我们来看一个简单示意图，数据从你的电脑经家庭路由器，穿越互联网到达YouTube服务器

2
00:00:11,989 --> 00:00:15,712
现在我将YouTube服务器设为一个主机，这是不可能的
`;

const DEMO_ARTIFACTS: Artifact[] = [
  { kind: 'video', url: '/demo/sample.mp4' },
  { kind: 'bilingual_srt', url: '/demo/bilingual.srt' },
  { kind: 'zh_srt', url: '/demo/zh.srt' },
  { kind: 'wav', url: '/demo/sample.wav' },
];

export interface DemoStep {
  /** 距上一步的毫秒数（仅 demo 本地模拟，不涉及任何网络请求）。 */
  delay: number;
  payload: JobPayload;
}

function queued(): JobPayload {
  return { id: DEMO_JOB_ID, status: 'queued', stage: null, percent: 0, error: null, artifacts: [] };
}

function running(stage: Stage, percent: number): JobPayload {
  return { ...queued(), status: 'running', stage, percent };
}

/** 成功流程：阶段序 asr→survey（与后端 Runner 一致），含 compress，percent 单调前进，终态 succeeded=100。 */
export function demoSuccessTimeline(): DemoStep[] {
  return [
    { delay: 600, payload: running('asr', 4) },
    { delay: 700, payload: running('asr', 10) },
    { delay: 700, payload: running('asr', 18) },
    { delay: 800, payload: running('survey', 30) },
    { delay: 700, payload: running('survey', 38) },
    { delay: 700, payload: running('stage1', 46) },
    { delay: 800, payload: running('stage1', 54) },
    { delay: 800, payload: running('tts', 62) },
    { delay: 800, payload: running('tts', 70) },
    { delay: 700, payload: running('tts', 76) },
    { delay: 700, payload: running('compress', 82) },
    { delay: 800, payload: running('compress', 88) },
    { delay: 700, payload: running('compress', 92) },
    { delay: 700, payload: running('render', 96) },
    { delay: 800, payload: running('render', 98) },
    {
      delay: 600,
      payload: {
        ...queued(),
        status: 'succeeded',
        stage: 'render',
        percent: 100,
        error: null,
        artifacts: DEMO_ARTIFACTS,
      },
    },
  ];
}

/** 失败演示：TTS 阶段失败，error 为 {code,message}，无半成品产物登记。 */
export function demoFailureTimeline(): DemoStep[] {
  return [
    { delay: 600, payload: running('asr', 4) },
    { delay: 700, payload: running('asr', 10) },
    { delay: 700, payload: running('asr', 18) },
    { delay: 800, payload: running('survey', 30) },
    { delay: 700, payload: running('stage1', 46) },
    { delay: 800, payload: running('tts', 62) },
    { delay: 800, payload: running('tts', 70) },
    {
      delay: 900,
      payload: {
        ...queued(),
        status: 'failed',
        stage: 'tts',
        percent: 70,
        error: {
          code: 'demo_tts_failure',
          message:
            'Demo 模拟失败：TTS 阶段子进程异常退出（演示数据，非真实错误）。用于展示失败状态、错误详情与重试入口。',
        },
        artifacts: [],
      },
    },
  ];
}

export function demoCancellingPayload(current: JobPayload): JobPayload {
  return { ...current, status: 'cancelling' };
}

export function demoCancelledPayload(current: JobPayload): JobPayload {
  return { ...current, status: 'cancelled' };
}