import { useCallback, useMemo, useRef, useState } from 'react';
import { DemoArtifactTray } from './components/ArtifactTray';
import { DemoProgressRail } from './components/ProgressRail';
import { DemoSubtitleConversation } from './components/SubtitleConversation';
import { DEMO_BILINGUAL_SRT, DEMO_JOB } from './data';
import type { DemoCue } from './lib/srt';
import { demoSrtTimeToSeconds, findDemoCueAtTime, parseDemoSrt } from './lib/srt';

export default function DemoApp() {
  const [mediaCueIndex, setMediaCueIndex] = useState<number | null>(null);
  const [mediaError, setMediaError] = useState(false);
  const videoRef = useRef<HTMLVideoElement>(null);
  const mediaRef = useRef<HTMLElement>(null);
  const cues = useMemo(() => parseDemoSrt(DEMO_BILINGUAL_SRT), []);

  const syncMediaCue = useCallback(() => {
    const video = videoRef.current;
    if (!video) return;
    setMediaCueIndex(findDemoCueAtTime(cues, video.currentTime));
  }, [cues]);

  const revealMediaOnNarrow = useCallback(() => {
    if (window.matchMedia('(max-width: 899px)').matches) {
      mediaRef.current?.scrollIntoView({
        behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
        block: 'start',
      });
    }
  }, []);

  const seekCue = useCallback((cue: DemoCue): boolean => {
    const video = videoRef.current;
    const target = demoSrtTimeToSeconds(cue.start);
    if (!video || target === null || mediaError) return false;
    try {
      video.currentTime = target;
      setMediaCueIndex(cue.index);
      revealMediaOnNarrow();
      return true;
    } catch {
      return false;
    }
  }, [mediaError, revealMediaOnNarrow]);

  return (
    <div className="demo-shell">
      <a className="demo-skip-link" href="#demo-main">跳到主要内容</a>
      <div className="demo-frame">
        <header className="demo-masthead">
          <a className="demo-brand" href="./" aria-label="studyHack 静态演示首页">
            <span className="demo-brand-mark" aria-hidden="true">sH</span>
            <span><strong>studyHack</strong><span>中文配音工作台</span></span>
          </a>
          <div className="demo-proof">
            <span className="demo-static-badge">独立静态演示</span>
            <span>本地样片，不连接后端</span>
          </div>
        </header>

        <main id="demo-main" className="demo-main" tabIndex={-1}>
          <section className="demo-intro" aria-labelledby="demo-title">
            <div className="demo-intro-copy">
              <h1 id="demo-title">静态演示任务</h1>
              <p>预览、字幕与下载均来自同一份内置样片。</p>
            </div>
            <dl className="demo-job-meta">
              <div><dt>任务</dt><dd>{DEMO_JOB.id}</dd></div>
              <div><dt>音色</dt><dd>{DEMO_JOB.voice}</dd></div>
              <div><dt>成片时长</dt><dd>{DEMO_JOB.duration}</dd></div>
            </dl>
          </section>

          <div className="demo-workspace">
            <section ref={mediaRef} className="demo-monitor" aria-labelledby="demo-monitor-title">
              <header className="demo-pane-heading">
                <div><h2 id="demo-monitor-title">成片预览</h2><p>英上中下双语字幕已烧录</p></div>
                <span className="demo-ready-label"><span className="demo-ready-dot" aria-hidden="true" />本地样片</span>
              </header>
              <div className="demo-monitor-frame">
                <video
                  ref={videoRef}
                  controls
                  playsInline
                  preload="auto"
                  src="./sample.mp4"
                  aria-label="本地中文配音成片样片"
                  onTimeUpdate={syncMediaCue}
                  onLoadedMetadata={syncMediaCue}
                  onError={() => setMediaError(true)}
                >
                  当前浏览器不支持内嵌视频，请使用下方产物区下载成片。
                </video>
              </div>
              {mediaError ? (
                <div className="demo-media-error" role="alert">
                  <strong>成片样片无法播放</strong>
                  <p>请确认静态服务能访问 sample.mp4，或直接下载文件。</p>
                  <a href="./sample.mp4" download="demo-local-job_sample.mp4">下载成片样片</a>
                </div>
              ) : null}
              <div className="demo-monitor-caption">
                <span>1280 × 720 · 25 fps</span>
                <span>{DEMO_JOB.duration}</span>
              </div>
            </section>

            <section className="demo-subtitles" aria-labelledby="demo-subtitles-title">
              <header className="demo-pane-heading">
                <div><h2 id="demo-subtitles-title">双语字幕</h2><p>点击任意字幕定位成片</p></div>
                <span>{cues.length} 条</span>
              </header>
              <DemoSubtitleConversation cues={cues} mediaCueIndex={mediaCueIndex} onSeek={seekCue} />
            </section>
          </div>

          <DemoProgressRail />
          <DemoArtifactTray />
        </main>

        <footer className="demo-footer">
          <span>本页只读：不上传文件、不创建任务、不写生产事件。</span>
          <span>静态资源全部相对引用</span>
        </footer>
      </div>
    </div>
  );
}
