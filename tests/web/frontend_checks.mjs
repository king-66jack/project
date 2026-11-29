/** Node logic/contract checks; all bundles are emitted under tests/web/.tmp only. */
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { createRequire } from 'node:module';
import { build } from '../../web/node_modules/esbuild/lib/main.js';

const repo = path.resolve(import.meta.dirname, '../..');
const web = path.join(repo, 'web');
const out = path.join(repo, 'tests/web/.tmp/node');
fs.rmSync(out, { recursive: true, force: true });
fs.mkdirSync(out, { recursive: true });

const entries = {
  contract: 'src/contract.ts',
  srt: 'src/lib/srt.ts',
  demoData: 'src/demo/data.ts',
  demoClient: 'src/demo/client.ts',
  apiClient: 'src/api/client.ts',
  upload: 'src/components/UploadPanel.tsx',
  voiceForm: 'src/components/VoiceRegisterForm.tsx',
  lastJob: 'src/lib/lastJob.ts',
  subtitleConversation: 'src/lib/subtitleConversation.ts',
};
for (const [name, entry] of Object.entries(entries)) {
  await build({
    entryPoints: [path.join(web, entry)], outfile: path.join(out, `${name}.cjs`),
    bundle: true, platform: 'node', format: 'cjs', logLevel: 'silent',
  });
}
await build({
  stdin: {
    contents: `
      import React from 'react';
      import { renderToStaticMarkup } from 'react-dom/server';
      import { JobProgress } from './components/JobProgress.tsx';
      import { SubtitlePreview } from './components/SubtitlePreview.tsx';
      import { VideoPreview } from './components/VideoPreview.tsx';
      import { ArtifactDownloads } from './components/ArtifactDownloads.tsx';
      import { CancelButton } from './components/CancelButton.tsx';
      import { VoiceSelect } from './components/VoiceSelect.tsx';
      import { JobHistory } from './components/JobHistory.tsx';
      export function progress(job) { return renderToStaticMarkup(<JobProgress job={job} displayPercent={job.percent} sseError={null} cancelRequesting={false} cancelError={null} demoMode={false} onConfirmCancel={() => {}} onReconnect={() => {}} />); }
      export function subtitles(cues) { return renderToStaticMarkup(<SubtitlePreview jobId="job-1" cues={cues} loading={false} error={null} mediaCueIndex={null} onRetry={() => {}} onSeekCue={() => false} />); }
      export function voices(items, canManage=true) { return renderToStaticMarkup(<VoiceSelect voices={items} loading={false} error={null} selectedId="voice_odette" disabled={false} canManage={canManage} deletingId={null} onSelect={() => {}} onRetry={() => {}} onDelete={() => {}} />); }
      export function history(jobs) { return renderToStaticMarkup(<JobHistory jobs={jobs} loading={false} error={null} activeJobId={null} deletingId={null} deleteError={null} onRefresh={() => {}} onOpen={() => {}} onDelete={() => {}} />); }
      export function video(src) { return renderToStaticMarkup(<VideoPreview src={src} demoMode={false} />); }
      export function downloads(artifacts) { return renderToStaticMarkup(<ArtifactDownloads jobId="job-1" artifacts={artifacts} resolveUrl={(kind, mode) => '/api/jobs/job-1/artifacts/' + kind + '?disposition=' + mode} />); }
      export function cancel(status, requesting=false) { return renderToStaticMarkup(<CancelButton status={status} requesting={requesting} error={null} onConfirmCancel={() => {}} />); }
    `,
    resolveDir: path.join(web, 'src'), loader: 'tsx',
  },
  outfile: path.join(out, 'components.cjs'), bundle: true, platform: 'node', format: 'cjs',
  jsx: 'automatic', logLevel: 'silent',
});
const load = (name) => createRequire(import.meta.url)(path.join(out, `${name}.cjs`));
const contract = load('contract');
const { parseSrt, shortTime } = load('srt');
const demoData = load('demoData');
const { createDemoClient } = load('demoClient');
const { apiClient } = load('apiClient');
const { validateVideoFile, MAX_UPLOAD_BYTES } = load('upload');
const voiceForm = load('voiceForm');
const lastJob = load('lastJob');
const subtitleConversation = load('subtitleConversation');
const components = load('components');
const base = { id: 'job-1', status: 'running', stage: 'compress', percent: 85, error: null, artifacts: [] };
const group = process.argv[2];

async function withFakeTimers(fn) {
  const originalSet = globalThis.setTimeout;
  const originalClear = globalThis.clearTimeout;
  let now = 0, serial = 0;
  const timers = new Map();
  globalThis.setTimeout = (callback, delay = 0) => {
    const id = ++serial; timers.set(id, { callback, at: now + Number(delay) }); return id;
  };
  globalThis.clearTimeout = (id) => timers.delete(id);
  const flush = () => {
    while (timers.size) {
      const pending = [...timers.entries()].sort((a, b) => a[1].at - b[1].at);
      const [id, timer] = pending[0]; timers.delete(id); now = timer.at; timer.callback();
    }
  };
  try { await fn(flush); } finally { globalThis.setTimeout = originalSet; globalThis.clearTimeout = originalClear; }
}

if (group === 'flow') {
  assert.deepEqual([...contract.STAGE_ORDER], ['asr', 'survey', 'stage1', 'tts', 'compress', 'render']);
  assert.equal(contract.DEFAULT_VOICE_ID, 'voice_odette');
  assert.deepEqual([...contract.ARTIFACT_ORDER], ['video', 'bilingual_srt', 'zh_srt', 'wav']);
  assert.deepEqual(Object.keys(contract.STATUS_LABELS).sort(), ['cancelled', 'cancelling', 'failed', 'queued', 'running', 'succeeded']);
  assert.equal(contract.LAST_JOB_ID_KEY, 'studyhack.last_job_id');
  assert.equal(contract.VOICE_AUDIO_MAX_BYTES, 20971520);
  assert.equal(contract.VOICE_TEXT_MAX_CHARS, 500);
  assert.equal(contract.VOICE_NAME_MAX_CHARS, 40);
  const progressOf = timeline => timeline.map(step => [step.payload.stage, step.payload.percent]);
  assert.deepEqual(progressOf(demoData.demoSuccessTimeline()), [
    ['asr', 4], ['asr', 10], ['asr', 18], ['survey', 30], ['survey', 38],
    ['stage1', 46], ['stage1', 54], ['tts', 62], ['tts', 70], ['tts', 76],
    ['compress', 82], ['compress', 88], ['compress', 92], ['render', 96], ['render', 98],
    ['render', 100],
  ]);
  assert.deepEqual(progressOf(demoData.demoFailureTimeline()), [
    ['asr', 4], ['asr', 10], ['asr', 18], ['survey', 30], ['stage1', 46],
    ['tts', 62], ['tts', 70], ['tts', 70],
  ]);
  const text = '\uFEFF1\r\n00:00:00,000 --> 00:00:01,250\r\nHello world\r\n你好世界\r\n\r\n2\r\n00:00:02,000 --> 00:00:03,000\r\nSecond\r\n第二句\r\n';
  const cues = parseSrt(text);
  assert.equal(cues.length, 2);
  assert.deepEqual(cues[0].lines, ['Hello world', '你好世界']);
  assert.equal(shortTime(cues[0].start), '00:00.000');
  const subtitleHtml = components.subtitles(cues);
  assert(subtitleHtml.indexOf('Hello world') < subtitleHtml.indexOf('你好世界'));
  assert(components.video('/api/jobs/job-1/artifacts/video').includes('<video'));
  const artifacts = contract.ARTIFACT_ORDER.map(kind => ({ kind, url: `/api/jobs/job-1/artifacts/${kind}` }));
  const downloadHtml = components.downloads(artifacts);
  for (const kind of contract.ARTIFACT_ORDER) assert(downloadHtml.includes(`/artifacts/${kind}?disposition=attachment`));
  assert.equal(validateVideoFile(new File(['x'], 'lesson.mp4', { type: 'video/mp4' })), null);
  assert.equal(validateVideoFile(new File(['x'], 'lesson.MP4', { type: 'video/mp4' })), null);
  assert(validateVideoFile(new File([], 'empty.mp4', { type: 'video/mp4' })).includes('0 字节'));
  assert(validateVideoFile(new File(['x'], 'notes.txt', { type: 'text/plain' })).includes('不是 .mp4'));
  assert(validateVideoFile(new File(['x'], 'lesson.mov', { type: 'video/quicktime' })).includes('仅支持 .mp4'));
  assert.equal(MAX_UPLOAD_BYTES, 1073741824);
  assert.equal(validateVideoFile({ name: 'at-cap.mp4', size: 1073741824, type: 'video/mp4' }), null);
  const overCap = validateVideoFile({ name: 'over-cap.mp4', size: 1073741825, type: 'video/mp4' });
  assert(overCap.includes('超过上限 1 GiB') && overCap.includes('1073741824') && overCap.includes('over-cap.mp4') && overCap.includes('未发起上传'));
  console.log('frontend flow logic: PASS');
} else if (group === 'states') {
  const initial = components.cancel('running');
  assert(initial.includes('取消任务') && !initial.includes('确认取消当前任务'));
  assert(components.cancel('running', true).includes('取消中'));
  assert(!components.cancel('cancelled').includes('取消任务'));
  const failedHtml = components.progress({ ...base, status: 'failed', stage: 'tts', percent: 70, error: { code: 'tts_failed', message: 'long error '.repeat(100) } });
  assert(failedHtml.includes('tts_failed') && failedHtml.includes('long error'));
  assert(components.progress({ ...base, status: 'cancelled' }).includes('任务已取消'));
  assert(components.progress({ ...base, status: 'succeeded', percent: 100 }).includes('已完成'));
  assert(components.progress(base).includes('时间压缩') && components.progress(base).includes('compress'));
  const appSource = fs.readFileSync(path.join(web, 'src/App.tsx'), 'utf8');
  const cancelSource = fs.readFileSync(path.join(web, 'src/components/CancelButton.tsx'), 'utf8');
  assert(cancelSource.includes('setConfirming(true)'));
  assert(cancelSource.includes('role="alertdialog"'));
  assert(appSource.includes('status: result.status'));
  assert(appSource.includes('.then(applyPayload)'));
  assert(!/status:\s*['"]cancelled['"]/.test(appSource));
  const css = fs.readFileSync(path.join(web, 'src/styles.css'), 'utf8');
  assert(css.includes('@media (max-width: 560px)'));
  assert(css.includes('overflow-wrap: anywhere'));
  console.log('frontend state/cancel logic: PASS');
} else if (group === 'isolation') {
  for (const dir of ['api', 'demo']) {
    for (const file of fs.readdirSync(path.join(web, 'src', dir)).filter(name => /\.tsx?$/.test(name))) {
      const source = fs.readFileSync(path.join(web, 'src', dir, file), 'utf8');
      if (dir === 'api') assert(!/from\s+['"]\.\.\/demo\//.test(source), `${dir}/${file} imports demo`);
      else {
        assert(!/from\s+['"]\.\.\/api\//.test(source), `${dir}/${file} imports api`);
        assert(!/\bfetch\s*\(|new\s+EventSource|XMLHttpRequest/.test(source), `${dir}/${file} has production I/O`);
        assert(!/['"`]\/api\//.test(source), `${dir}/${file} uses production API path`);
      }
    }
  }
  const demoSrc = fs.readFileSync(path.join(web, 'src/demo/client.ts'), 'utf8');
  assert(!demoSrc.includes('apiClient'));
  const data = load('demoData');
  assert.equal(data.DEMO_JOB_ID, 'demo-local-job');
  assert.equal(data.DEMO_VOICES.default_voice_id, 'voice_odette');
  for (const file of ['sample.mp4', 'sample.wav', 'bilingual.srt', 'zh.srt']) {
    assert(fs.statSync(path.join(web, 'public/demo', file)).size > 0, `missing local demo asset ${file}`);
  }
  console.log('api/demo isolation: PASS');
} else if (group === 'demo') {
  await withFakeTimers(async flush => {
    const success = createDemoClient('success'); const seen = [];
    const created = await success.createJob(null, 'voice_odette');
    assert.deepEqual(created, { id: 'demo-local-job', status: 'queued' });
    success.subscribeJob(created.id, payload => seen.push(payload), error => { throw error; });
    flush();
    const stages = [...new Set(seen.map(item => item.stage).filter(Boolean))];
    assert.deepEqual(stages, [...contract.STAGE_ORDER]);
    const percents = seen.map(item => item.percent);
    assert.deepEqual(percents, [...percents].sort((a, b) => a - b));
    assert.equal(seen.at(-1).status, 'succeeded'); assert.equal(seen.at(-1).percent, 100);
    assert.deepEqual(seen.at(-1).artifacts.map(item => item.kind), [...contract.ARTIFACT_ORDER]);
    assert(success.artifactUrl(created.id, 'video').startsWith('/demo/'));

    const cancelling = createDemoClient('success'); const cancelSeen = [];
    await cancelling.createJob(null, 'voice_odette');
    cancelling.subscribeJob(created.id, payload => cancelSeen.push(payload), error => { throw error; });
    // Flush only the first timer by using a fresh scheduler horizon is unnecessary:
    // cancel immediately from queued; the client must emit cancelling before cancelled.
    const response = await cancelling.cancelJob(created.id);
    assert.equal(response.status, 'cancelling');
    assert.equal(cancelSeen.at(-1).status, 'cancelling');
    assert(!cancelSeen.some(item => item.status === 'cancelled'));
    flush(); assert.equal(cancelSeen.at(-1).status, 'cancelled');
    await assert.rejects(cancelling.cancelJob(created.id), error => error.code === 'conflict');

    const failure = createDemoClient('failure'); const failedSeen = [];
    await failure.createJob(null, 'voice_odette');
    failure.subscribeJob(created.id, payload => failedSeen.push(payload), error => { throw error; });
    flush(); const last = failedSeen.at(-1);
    assert.equal(last.status, 'failed'); assert.deepEqual(Object.keys(last.error).sort(), ['code', 'message']);
    assert.deepEqual(last.artifacts, []);
  });
  console.log('demo success/cancel/failure logic: PASS');
} else if (group === 'api') {
  const requests = [];
  globalThis.fetch = async (url, init) => {
    requests.push({ url, init });
    if (url === '/api/voices') return new Response(JSON.stringify({ default_voice_id: 'voice_odette', voices: [{ id: 'voice_odette', name: 'Odette', default: true, kind: 'builtin' }] }));
    if (url === '/api/jobs' && init.method === 'POST') return new Response(JSON.stringify({ id: 'job-1', status: 'queued' }), { status: 202 });
    if (url.endsWith('/cancel')) return new Response(JSON.stringify({ status: 'cancelling' }));
    if (url.includes('/artifacts/')) return new Response('English\n中文\n');
    return new Response(JSON.stringify(base));
  };
  assert.equal((await apiClient.listVoices()).default_voice_id, 'voice_odette');
  await apiClient.createJob(new File(['x'], 'lesson.mp4', { type: 'video/mp4' }), contract.DEFAULT_VOICE_ID);
  const upload = requests.find(item => item.url === '/api/jobs');
  assert.equal(upload.init.body.get('voice_id'), 'voice_odette');
  assert.equal(upload.init.body.get('video').name, 'lesson.mp4');
  assert.equal((await apiClient.cancelJob('job-1')).status, 'cancelling');
  assert.equal(await apiClient.getArtifactText('job-1', 'bilingual_srt'), 'English\n中文\n');
  assert.equal(apiClient.artifactUrl('job-1', 'wav', 'attachment'), '/api/jobs/job-1/artifacts/wav?disposition=attachment');

  class FakeEventSource {
    constructor(url) { this.url = url; this.closed = false; FakeEventSource.last = this; }
    close() { this.closed = true; }
  }
  globalThis.EventSource = FakeEventSource;
  const received = [], errors = [];
  const stop = apiClient.subscribeJob('job-1', payload => received.push(payload), error => errors.push(error));
  const es = FakeEventSource.last;
  const timeline = [
    ['asr', 4], ['survey', 30], ['stage1', 46], ['tts', 62], ['compress', 85], ['render', 96],
  ].map(([stage, percent]) => ({ ...base, stage, percent }));
  timeline.forEach((payload, index) => es.onmessage({ lastEventId: String(index + 1), data: JSON.stringify(payload) }));
  es.onmessage({ lastEventId: '2', data: JSON.stringify(timeline[0]) }); // stale seq ignored
  es.onmessage({ lastEventId: '7', data: JSON.stringify({ ...base, status: 'succeeded', stage: 'render', percent: 100 }) });
  assert.equal(received.length, 7); assert(received.some(item => item.stage === 'compress'));
  assert.deepEqual(received.map(item => item.percent), [...received.map(item => item.percent)].sort((a, b) => a - b));
  assert.equal(received.at(-1).status, 'succeeded'); assert(es.closed); assert.equal(errors.length, 0);
  stop();
  console.log('production API/SSE client logic: PASS');
} else if (group === 'voices') {
  assert.equal(voiceForm.countChars('😀a'), 2);
  assert.equal(voiceForm.validateVoiceAudio({ name: 'a.mp3', size: 10 }), '「a.mp3」不是 .wav 文件：参考音频仅支持 .wav 格式，请重新选择。');
  assert(voiceForm.validateVoiceAudio({ name: 'a.wav', size: 20 * 1024 * 1024 + 1 }).includes('未发起注册'));
  assert.equal(voiceForm.validateVoiceAudio({ name: 'a.wav', size: 20 * 1024 * 1024 }), null);
  assert(voiceForm.validateVoiceFields('x'.repeat(501), 'name').includes('未发起注册'));
  assert(voiceForm.validateVoiceFields('text', 'n'.repeat(41)).includes('未发起注册'));
  assert.equal(voiceForm.validateVoiceFields('text', 'name'), null);
  const voices = [
    { id: 'voice_odette', name: 'Odette', default: true, kind: 'builtin' },
    { id: 'voice_custom_abcd', name: 'Custom', default: false, kind: 'uploaded' },
  ];
  const html = components.voices(voices);
  assert(html.includes('内置') && html.includes('上传'));
  assert(html.includes('aria-label="删除音色 Custom"'));
  assert(!html.includes('aria-label="删除音色 Odette"'));
  const readonly = components.voices(voices, false);
  assert(!readonly.includes('aria-label="删除音色 Custom"'));
  const voiceSelectSource = fs.readFileSync(path.join(web, 'src/components/VoiceSelect.tsx'), 'utf8');
  assert(voiceSelectSource.includes('setConfirmId(voice.id)'));
  assert(voiceSelectSource.includes('role="alertdialog"'));
  const appSource = fs.readFileSync(path.join(web, 'src/App.tsx'), 'utf8');
  assert(appSource.includes("code === 'voice_in_use'"));
  assert(appSource.includes("code === 'voice_not_deletable'"));
  assert(appSource.includes('setSelectedVoiceId(created.id)'));
  console.log('frontend voice management logic: PASS');
} else if (group === 'history') {
  assert.equal(contract.LAST_JOB_ID_KEY, 'studyhack.last_job_id');
  const values = new Map();
  globalThis.window = { localStorage: {
    getItem: key => values.has(key) ? values.get(key) : null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  } };
  lastJob.writeLastJobId('job-42');
  assert.equal(lastJob.readLastJobId(), 'job-42');
  assert(values.has('studyhack.last_job_id'));
  lastJob.clearLastJobId();
  assert.equal(lastJob.readLastJobId(), null);
  const terminal = { ...base, id: 'job-terminal', status: 'succeeded', percent: 100 };
  const active = { ...base, id: 'job-active', status: 'running' };
  const html = components.history([terminal, active]);
  assert(html.includes('删除任务 job-terminal'));
  assert(html.includes('查看删除限制任务 job-active'));
  const historySource = fs.readFileSync(path.join(web, 'src/components/JobHistory.tsx'), 'utf8');
  assert(historySource.includes('409 job_not_deletable'));
  const appSource = fs.readFileSync(path.join(web, 'src/App.tsx'), 'utf8');
  assert(/client\s*\.getJob\(id\)/.test(appSource));
  assert(appSource.includes('openSubscription(id)'));
  assert(appSource.includes('clearLastJobId()'));
  assert(appSource.includes("navigate('library', null, true)"));
  assert(!/setInterval\s*\(/.test(appSource));
  console.log('frontend history/restore/delete logic: PASS');
} else if (group === 'progress') {
  const html = components.progress({ ...base, status: 'running', stage: 'tts', percent: 62.4 });
  assert(html.includes('role="progressbar"'));
  assert(html.includes('aria-valuemin="0"') && html.includes('aria-valuemax="100"'));
  assert(html.includes('aria-valuenow="62"') && html.includes('62%'));
  assert(html.includes('width:62.4%'));
  for (const label of ['语音识别', '画面调研', '语义切分', '中文配音', '时间压缩', '字幕烧录']) assert(html.includes(label));
  assert(!html.includes('class="percent-number"'));
  const statuses = ['queued', 'running', 'cancelling', 'succeeded', 'failed', 'cancelled'];
  const rendered = statuses.map(status => components.progress({ ...base, status, percent: status === 'succeeded' ? 100 : 70, error: status === 'failed' ? { code: 'tts_failed', message: 'synthetic failure' } : null }));
  assert.equal(new Set(rendered.map(item => item.match(/status-badge status-([a-z]+)/)[1])).size, 6);
  assert(rendered[3].includes('已完成'));
  assert(rendered[4].includes('tts_failed'));
  const data = load('demoData');
  assert.deepEqual(data.demoSuccessTimeline().at(-1).payload.artifacts.map(item => item.kind), [...contract.ARTIFACT_ORDER]);
  console.log('frontend progress/demo accessibility logic: PASS');
} else if (group === 'subtitles') {
  const cues = Array.from({ length: 5000 }, (_, i) => ({
    index: i + 1, start: `00:00:${String(Math.floor(i / 25)).padStart(2, '0')},${String((i % 25) * 40).padStart(3, '0')}`,
    end: `00:00:${String(Math.floor(i / 25)).padStart(2, '0')},${String((i % 25) * 40 + 20).padStart(3, '0')}`,
    lines: [`English cue ${i + 1} needle`, `中文字幕 ${i + 1} needle`],
  }));
  assert.equal(cues.length, 5000);
  const html = components.subtitles(cues);
  assert.equal((html.match(/data-cue-index=/g) || []).length, 5000);
  assert(html.includes('双语字幕对话区'));
  const storage = new Map();
  globalThis.window = { sessionStorage: {
    getItem: key => storage.has(key) ? storage.get(key) : null,
    setItem: (key, value) => storage.set(key, value),
  } };
  subtitleConversation.writeSubtitleConversation('job-1', { query: 'needle', currentCueIndex: 4321, follow: false });
  assert.deepEqual(subtitleConversation.readSubtitleConversation('job-1'), { query: 'needle', currentCueIndex: 4321, follow: false });
  const css = fs.readFileSync(path.join(web, 'src/styles.css'), 'utf8');
  assert(css.includes('height: clamp(240px, 48dvh, 560px)'));
  const source = fs.readFileSync(path.join(web, 'src/components/SubtitlePreview.tsx'), 'utf8');
  for (const token of ['isCurrent', 'isMatch', 'onSeekCue', 'pauseFollow', 'returnToCurrent', "event.key === 'ArrowUp'", "event.key === 'Enter'", "event.key === '/'", "event.key === 'Escape'"]) assert(source.includes(token), token);
  console.log('frontend 5000-cue subtitle logic: PASS');
} else {
  throw new Error(`unknown check group: ${group}`);
}
