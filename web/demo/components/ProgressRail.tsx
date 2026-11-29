import { DEMO_JOB, DEMO_STAGES } from '../data';
import { DemoIcon } from './Icon';

export function DemoProgressRail() {
  return (
    <section className="demo-progress" aria-labelledby="demo-progress-title">
      <header className="demo-rail-head">
        <div><h2 id="demo-progress-title">处理记录</h2><p>六个阶段全部完成，四类产物已就绪。</p></div>
        <span className="demo-status-badge"><DemoIcon name="check" size={14} />已完成</span>
      </header>

      <ol className="demo-stage-ledger" aria-label="处理阶段">
        {DEMO_STAGES.map((stage) => (
          <li key={stage.id} className="demo-stage-row" title={stage.detail}>
            <span className="demo-stage-check" aria-hidden="true"><DemoIcon name="check" size={13} /></span>
            <span className="demo-stage-copy"><strong>{stage.label}</strong><span>{stage.detail}</span></span>
          </li>
        ))}
      </ol>

      <p className="demo-compress-note">时间压缩已完成：成片 {DEMO_JOB.duration}，音频为主轴，时长短于源视频属预期。</p>
    </section>
  );
}
