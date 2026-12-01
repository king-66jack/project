/**
 * 媒体放大：把视频容器切进/切出浏览器全屏的最小封装。
 * 权限被拒、缺少用户手势、宿主不支持 Fullscreen API 都归为“什么都没发生”：
 * 不抛错、不弹提示、不改布局，用户仍可用原生控件照常播放成片。
 */

type FullscreenRequest = () => Promise<void>;

export function isFullscreenActive(): boolean {
  return document.fullscreenElement !== null;
}

export function enterFullscreen(element: Element | null | undefined): void {
  if (!element || isFullscreenActive()) return;
  const request = (element as Element & { requestFullscreen?: FullscreenRequest }).requestFullscreen;
  if (typeof request !== 'function') return;
  try {
    void Promise.resolve(request.call(element)).catch(ignoreFullscreenRefusal);
  } catch {
    // 同步抛错（元素已脱离文档等）同样静默降级。
  }
}

export function exitFullscreen(): void {
  if (!isFullscreenActive()) return;
  try {
    void Promise.resolve(document.exitFullscreen()).catch(ignoreFullscreenRefusal);
  } catch {
    // 同上。
  }
}

/** 原生控制栏已把视频切进全屏时，双击画面按“退出”处理。 */
export function toggleFullscreen(element: Element | null | undefined): void {
  if (isFullscreenActive()) exitFullscreen();
  else enterFullscreen(element);
}

function ignoreFullscreenRefusal(): void {
  // 浏览器拒绝全屏时保持页面现状，不写日志也不提示。
}
