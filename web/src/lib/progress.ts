/**
 * 进度百分比呈现口径（T-067，DESIGN §8.1）。
 * 服务端 payload 是唯一事实来源：retry/重跑归零、跨阶段回落都必须照实显示，
 * 因此不再做单调钳制；这里只挡住非数字与越界值，避免进度轨宽度出现 NaN/负值。
 */
export function acceptDisplayPercent(prev: number, next: number): number {
  if (!Number.isFinite(next)) return prev;
  if (next <= 0) return 0;
  if (next >= 100) return 100;
  return next;
}
