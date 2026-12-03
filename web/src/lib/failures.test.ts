/**
 * 失败单元清单的呈现口径（DESIGN §7.10 / §5.19）：容错读取审计结构，
 * 缺明细时给中性说明，不把「读不到」误报成「有失败」。
 */
import { describe, expect, it } from 'vitest';
import type { FailureUnit, JobFailures } from '../contract.ts';
import {
  describeFailureReason,
  describeFailureReasons,
  failureListCount,
  hasFailedUnits,
  previewFallbackText,
} from './failures.ts';

function unit(overrides: Partial<FailureUnit> = {}): FailureUnit {
  return {
    unit_id: 'unit_0156',
    status: 'failed',
    violations: [],
    retries: 2,
    fallback_text: 'Some English source text',
    ...overrides,
  };
}

function failures(overrides: Partial<JobFailures> = {}): JobFailures {
  return {
    schema_version: 1,
    status: 'completed_partial',
    failed_unit_count: 1,
    units: [unit()],
    video: 'lecture18.mp4',
    generated_at: '2026-12-05T00:00:00Z',
    ...overrides,
  };
}

describe('describeFailureReason', () => {
  it('读取服务端审计结构 {check,reason}', () => {
    expect(describeFailureReason({
      unit_id: 'unit_0156', check: 'zh_line_budget', reason: '中文行超预算', level: 'error',
    })).toEqual({ check: 'zh_line_budget', reason: '中文行超预算' });
  });

  it('字符串与 {code,message} 形态都接受', () => {
    expect(describeFailureReason('译文为空')).toEqual({ check: null, reason: '译文为空' });
    expect(describeFailureReason({ code: 'number_set', message: '数字多重集不一致' }))
      .toEqual({ check: 'number_set', reason: '数字多重集不一致' });
  });

  it('只有校验项没有原因时给中性说明，不暴露原始 JSON', () => {
    expect(describeFailureReason({ check: 'source_coverage' }))
      .toEqual({ check: 'source_coverage', reason: '未通过翻译校验（服务端未提供原因）' });
  });

  it('无法解析的条目一律中性说明', () => {
    expect(describeFailureReason(null).reason).toContain('未通过翻译校验');
    expect(describeFailureReason(42).reason).toContain('未通过翻译校验');
  });

  it('violations 非数组时按无明细处理', () => {
    expect(describeFailureReasons({ violations: undefined as unknown as unknown[] })).toEqual([]);
  });

  it('逐条读取全部原因', () => {
    expect(describeFailureReasons(unit({ violations: [
      { check: 'zh_line_budget', reason: '中文行超预算' },
      { check: 'number_set', reason: '数字多重集不一致' },
    ] }))).toHaveLength(2);
  });
});

describe('previewFallbackText', () => {
  it('压成一行并限长', () => {
    expect(previewFallbackText('  a\n b  ')).toBe('a b');
    expect(previewFallbackText('x'.repeat(200), 10)).toBe(`${'x'.repeat(10)}…`);
  });

  it('空占位文本可读呈现', () => {
    expect(previewFallbackText('   ')).toBe('（该单元原文为空）');
  });
});

describe('hasFailedUnits / failureListCount', () => {
  it('completed_partial 有单元即呈现清单', () => {
    expect(hasFailedUnits(failures())).toBe(true);
    expect(failureListCount(failures())).toBe(1);
  });

  it('status:"none" 空形状按「无失败单元」处理', () => {
    const empty = failures({ status: 'none', failed_unit_count: 0, units: [] });
    expect(hasFailedUnits(empty)).toBe(false);
    expect(failureListCount(empty)).toBe(0);
  });

  it('清单缺失或不可读时不当作失败', () => {
    expect(hasFailedUnits(null)).toBe(false);
    expect(failureListCount(null)).toBe(0);
  });

  it('units 为空但计数存在时用计数兜底', () => {
    expect(failureListCount(failures({ units: [], failed_unit_count: 3 }))).toBe(3);
  });
});
