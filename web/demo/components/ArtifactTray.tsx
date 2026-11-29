import { DEMO_ARTIFACTS } from '../data';
import type { DemoArtifactKind } from '../data';
import { DemoIcon } from './Icon';
import type { DemoIconName } from './Icon';

const ARTIFACT_ICONS: Record<DemoArtifactKind, DemoIconName> = {
  video: 'film',
  bilingual_srt: 'captions',
  zh_srt: 'captions',
  wav: 'wave',
};

export function DemoArtifactTray() {
  return (
    <section className="demo-artifacts" aria-labelledby="demo-artifacts-title">
      <header className="demo-artifacts-head">
        <div>
          <h2 id="demo-artifacts-title">产物文件</h2>
          <p>与上方预览来自同一份本地样片，可直接下载。</p>
        </div>
        <span>4 个文件</span>
      </header>
      <div className="demo-artifact-grid">
        {DEMO_ARTIFACTS.map((artifact) => (
          <a
            key={artifact.kind}
            className="demo-artifact-link"
            href={artifact.url}
            download={`demo-local-job_${artifact.file}`}
          >
            <span className="demo-artifact-icon" aria-hidden="true">
              <DemoIcon name={ARTIFACT_ICONS[artifact.kind]} size={21} />
            </span>
            <span className="demo-artifact-copy">
              <strong>{artifact.label}</strong>
              <span>{artifact.file} · {artifact.size}</span>
            </span>
            <span className="demo-artifact-action">
              <DemoIcon name="download" size={15} />
              下载
            </span>
          </a>
        ))}
      </div>
    </section>
  );
}
