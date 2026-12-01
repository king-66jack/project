/**
 * 自制线性图标集（呈现层）：统一 24 viewBox、1.75 描边、圆头圆角、currentColor。
 * 仅装饰性图标一律 aria-hidden；语义由相邻文字承载。不引入任何图标库依赖。
 */
import type { SVGProps } from 'react';

type IconProps = SVGProps<SVGSVGElement> & { size?: number };

function Base({ size = 18, children, ...rest }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={1.75}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...rest}
    >
      {children}
    </svg>
  );
}

/** 胶片帧 + 向上箭头：上传入口。 */
export function IconFilmUpload(p: IconProps) {
  return (
    <Base {...p}>
      <rect x="3" y="4" width="18" height="16" rx="2" />
      <path d="M3 9h18M3 15h18M8 4v16M16 4v16" opacity="0.45" />
      <path d="M12 13.5V8.5M9.8 10.6 12 8.4l2.2 2.2" />
    </Base>
  );
}

/** 话筒：音色。 */
export function IconMic(p: IconProps) {
  return (
    <Base {...p}>
      <rect x="9" y="3" width="6" height="11" rx="3" />
      <path d="M5.5 11a6.5 6.5 0 0 0 13 0M12 17.5V21M8.5 21h7" />
    </Base>
  );
}

/** 波形：参考音频 / WAV。 */
export function IconWave(p: IconProps) {
  return (
    <Base {...p}>
      <path d="M3 12h2M7 8v8M11 4.5v15M15 7v10M19 10v4M21 12h0" />
    </Base>
  );
}

/** 双语字幕行：英上中下。 */
export function IconSubtitles(p: IconProps) {
  return (
    <Base {...p}>
      <rect x="3" y="5" width="18" height="14" rx="2" />
      <path d="M7 10h7M7 14h10" />
    </Base>
  );
}

/** 取景框 + 播放：成片视频。 */
export function IconVideo(p: IconProps) {
  return (
    <Base {...p}>
      <rect x="3" y="5" width="18" height="14" rx="2" />
      <path d="M10.2 9.3v5.4l4.6-2.7z" fill="currentColor" stroke="none" />
    </Base>
  );
}

/** 下载：入托盘箭头。 */
export function IconDownload(p: IconProps) {
  return (
    <Base {...p}>
      <path d="M12 4v10M8 10.5 12 14.5l4-4M4.5 17.5v1.5a1 1 0 0 0 1 1h13a1 1 0 0 0 1-1v-1.5" />
    </Base>
  );
}

/** 警告三角。 */
export function IconWarning(p: IconProps) {
  return (
    <Base {...p}>
      <path d="M12 4 21 19.5H3z" />
      <path d="M12 10v4M12 17h0" />
    </Base>
  );
}

export function IconCheck(p: IconProps) {
  return (
    <Base {...p}>
      <path d="m5 12.5 4.5 4.5L19 7.5" />
    </Base>
  );
}

export function IconClose(p: IconProps) {
  return (
    <Base {...p}>
      <path d="M6 6l12 12M18 6 6 18" />
    </Base>
  );
}

export function IconRefresh(p: IconProps) {
  return (
    <Base {...p}>
      <path d="M20 11a8 8 0 1 0-1.6 5.5M20 5v6h-6" />
    </Base>
  );
}

export function IconTrash(p: IconProps) {
  return (
    <Base {...p}>
      <path d="M4.5 7h15M9.5 7V5a1 1 0 0 1 1-1h3a1 1 0 0 1 1 1v2M6.5 7l1 12a1 1 0 0 0 1 1h7a1 1 0 0 0 1-1l1-12M10 11v5M14 11v5" />
    </Base>
  );
}

export function IconPlay(p: IconProps) {
  return (
    <Base {...p}>
      <path d="M7 5.5v13l11-6.5z" fill="currentColor" stroke="none" />
    </Base>
  );
}

export function IconArrowRight(p: IconProps) {
  return (
    <Base {...p}>
      <path d="M4 12h15M13 6l6 6-6 6" />
    </Base>
  );
}

export function IconArrowLeft(p: IconProps) {
  return (
    <Base {...p}>
      <path d="M20 12H5M11 6l-6 6 6 6" />
    </Base>
  );
}

/** 四角外扩：成片放大（全屏）。 */
export function IconExpand(p: IconProps) {
  return (
    <Base {...p}>
      <path d="M9.5 4H4v5.5M14.5 4H20v5.5M14.5 20H20v-5.5M9.5 20H4v-5.5" />
    </Base>
  );
}

/** 文档：SRT 文本。 */
export function IconDoc(p: IconProps) {
  return (
    <Base {...p}>
      <path d="M6 3h8l4 4v14H6z" />
      <path d="M14 3v4h4M9 12h6M9 16h6" />
    </Base>
  );
}

/** 文件夹：数据目录设置入口。 */
export function IconFolder(p: IconProps) {
  return (
    <Base {...p}>
      <path d="M3 7.5A1.5 1.5 0 0 1 4.5 6h4l2 2.5h7A1.5 1.5 0 0 1 19 10v7.5A1.5 1.5 0 0 1 17.5 19h-13A1.5 1.5 0 0 1 3 17.5z" />
    </Base>
  );
}