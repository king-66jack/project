/**
 * 产物下载区：四类白名单产物（video/bilingual_srt/zh_srt/wav），
 * 仅对已完整落盘（payload.artifacts 列出）的产物开放下载，disposition=attachment。
 */
import type { Artifact, ArtifactKind, Disposition } from '../contract.ts';
import { ARTIFACT_LABELS, ARTIFACT_ORDER } from '../contract.ts';
import { IconDoc, IconDownload, IconSubtitles, IconVideo, IconWave } from './icons.tsx';

const DOWNLOAD_FILE_NAMES: Record<ArtifactKind, string> = {
  video: 'dubbed.mp4',
  bilingual_srt: 'bilingual.srt',
  zh_srt: 'zh.srt',
  wav: 'dubbed.wav',
};

const ARTIFACT_ICONS: Record<ArtifactKind, typeof IconVideo> = {
  video: IconVideo,
  bilingual_srt: IconSubtitles,
  zh_srt: IconDoc,
  wav: IconWave,
};

interface ArtifactDownloadsProps {
  jobId: string;
  artifacts: Artifact[];
  resolveUrl: (kind: ArtifactKind, disposition: Disposition) => string;
}

export function ArtifactDownloads({ jobId, artifacts, resolveUrl }: ArtifactDownloadsProps) {
  return (
    <div className="download-strip">
      {ARTIFACT_ORDER.map((kind) => {
        const Icon = ARTIFACT_ICONS[kind];
        const present = artifacts.some((artifact) => artifact.kind === kind);
        if (!present) {
          return (
            <div key={kind} className="download-item disabled" aria-disabled="true">
              <Icon size={18} />
              <span className="download-label">{ARTIFACT_LABELS[kind]}</span>
              <span className="download-state">未生成</span>
            </div>
          );
        }
        return (
          <a
            key={kind}
            className="download-item"
            href={resolveUrl(kind, 'attachment')}
            download={`${jobId}_${DOWNLOAD_FILE_NAMES[kind]}`}
          >
            <Icon size={18} />
            <span className="download-label">{ARTIFACT_LABELS[kind]}</span>
            <span className="download-state"><IconDownload size={14} />下载</span>
          </a>
        );
      })}
    </div>
  );
}
