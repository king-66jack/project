/**
 * 进度百分比呈现（T-067，DESIGN §8.1）：服务端 payload 是唯一事实来源，
 * 归零、跨阶段回落都必须照实显示；只挡非数字与越界（进度轨宽度不能出现 NaN/负值）。
 */
import { describe, expect, it } from 'vitest';
import { acceptDisplayPercent } from './progress.ts';

describe('acceptDisplayPercent', () => {
  it('前进照收', () => {
    expect(acceptDisplayPercent(0, 2)).toBe(2);
    expect(acceptDisplayPercent(35, 40)).toBe(40);
  });

  it('retry/重跑归零不被旧 100% 吞掉', () => {
    expect(acceptDisplayPercent(100, 0)).toBe(0);
    expect(acceptDisplayPercent(88, 0)).toBe(0);
  });

  it('跨阶段回落照实接受（T-067 不再单调钳制）', () => {
    expect(acceptDisplayPercent(40, 35)).toBe(35);
    expect(acceptDisplayPercent(100, 60)).toBe(60);
  });

  it('非法值保留当前显示，越界收敛到 0–100', () => {
    expect(acceptDisplayPercent(42, Number.NaN)).toBe(42);
    expect(acceptDisplayPercent(42, Number.POSITIVE_INFINITY)).toBe(42);
    expect(acceptDisplayPercent(42, -5)).toBe(0);
    expect(acceptDisplayPercent(42, 140)).toBe(100);
  });
});
