/** 成片预览：烧录双语字幕的成片；demo 模式播放本地样片（DESIGN §8.1）。 */
import type { RefObject } from 'react';

interface VideoPreviewProps {
  src: string;
  demoMode: boolean;
  videoRef: RefObject<HTMLVideoElement>;
  onTimeUpdate: () => void;
  onLoadedMetadata: () => void;
}

export function VideoPreview({
  src, demoMode, videoRef, onTimeUpdate, onLoadedMetadata,
}: VideoPreviewProps) {
  return (
    <div className="video-preview">
      <div className="monitor-frame">
        <video
          ref={videoRef}
          controls
          preload="metadata"
          src={src}
          aria-label={demoMode ? '本地 Demo 中文配音成片' : '中文配音成片预览'}
          onTimeUpdate={onTimeUpdate}
          onLoadedMetadata={onLoadedMetadata}
        >
          当前浏览器不支持内嵌视频播放，请使用下方下载按钮获取成片。
        </video>
      </div>
      <p className="preview-note">
        成片已烧录双语字幕（英上中下）；时长短于源视频为预期行为（压缩死时间）。
        {demoMode ? '当前播放的是内置本地 Demo 样片。' : ''}
      </p>
    </div>
  );
}