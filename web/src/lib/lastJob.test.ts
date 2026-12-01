import { describe, expect, it } from 'vitest';
import { jobIdTimeLabel } from './lastJob.ts';

/**
 * 历史时间展示依赖 job id 的时间戳前缀（server new_job_id: YYYYMMDDHHMMSS-hex8）。
 * 该推导是纯函数、且是“历史列表时间列”的唯一来源，最容易在 id 格式变化时静默回归。
 */
describe('jobIdTimeLabel', () => {
  it('从 job id 前缀推导展示时间', () => {
    expect(jobIdTimeLabel('20261129161522-aa4bc421')).toBe('2026-11-29 16:15:22');
  });

  it('前缀不匹配时返回 null，由 UI 回落为仅展示 id', () => {
    expect(jobIdTimeLabel('legacy-job')).toBeNull();
    expect(jobIdTimeLabel('20261129161522aa4bc421')).toBeNull();
  });
});
