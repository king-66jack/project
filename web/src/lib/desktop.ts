/**
 * 桌面壳桥接探测。只有 Electron 主进程的 preload 会注入 window.studyHackDesktop，
 * 浏览器与 demo 静态站没有该对象；入口据此整体隐藏，不渲染也不抛错。
 * 通道名与契约见 web/desktop/src/protocol.ts（studyhack:*）。
 */
export type DeskCheckStatus = 'PASS' | 'WARN' | 'FAIL' | 'UNKNOWN';

export interface DeskCheckItem {
  id: string;
  label: string;
  status: DeskCheckStatus;
  required: boolean;
  detail: string;
  recovery: string;
}

export interface DeskCheckReport {
  schema_version: number;
  generated_at: string;
  ok: boolean;
  items: DeskCheckItem[];
}

export interface DesktopSetupBridge {
  /** 停止本地服务并回到数据目录设置页；不改数据目录、不迁移或删除任何文件。 */
  reopenSetup(): Promise<void>;
  /** 只读环境自检；与安装向导第②步共用同一份报告。 */
  runEnvironmentCheck?(): Promise<DeskCheckReport>;
}

export function readDesktopBridge(): DesktopSetupBridge | null {
  if (typeof window === 'undefined') return null;
  const candidate = (window as unknown as { studyHackDesktop?: Partial<DesktopSetupBridge> }).studyHackDesktop;
  return typeof candidate?.reopenSetup === 'function' ? (candidate as DesktopSetupBridge) : null;
}
