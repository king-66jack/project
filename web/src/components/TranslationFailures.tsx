/**
 * 失败翻译单元清单（DESIGN §7.10）：详情页按需展开，逐条列出单元、失败原因与英文占位文本。
 * 只读呈现，不提供逐单元操作——重跑入口在详情顶部，缓存保证只重译这些单元。
 */
import type { JobFailures } from '../contract.ts';
import {
  describeFailureReasons,
  failureListCount,
  hasFailedUnits,
  previewFallbackText,
} from '../lib/failures.ts';
import { ErrorState } from './ErrorState.tsx';

interface TranslationFailuresProps {
  failures: JobFailures | null;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  onClose: () => void;
}

export function TranslationFailures({
  failures,
  loading,
  error,
  onRetry,
  onClose,
}: TranslationFailuresProps) {
  const count = failureListCount(failures);

  return (
    <section className="failure-panel" aria-labelledby="failure-panel-title">
      <div className="failure-panel-head">
        <h2 id="failure-panel-title">失败单元</h2>
        <span className="failure-panel-count">{count > 0 ? `${count} 个` : '清单'}</span>
        <button type="button" className="btn btn-quiet btn-sm" onClick={onClose}>收起</button>
      </div>

      {loading ? (
        <p className="failure-panel-empty" role="status">
          <span className="spinner" aria-hidden="true" />正在读取失败单元清单…
        </p>
      ) : error ? (
        <ErrorState
          title="读取失败单元失败"
          code="failures_load_failed"
          message={`${error} 可重试读取；成片与字幕下载不受影响。`}
          onRetry={onRetry}
          retryLabel="重试读取"
        />
      ) : hasFailedUnits(failures) ? (
        <ul className="failure-list">
          {failures?.units.map((unit) => {
            const reasons = describeFailureReasons(unit);
            return (
              <li key={unit.unit_id} className="failure-item">
                <div className="failure-item-head">
                  <code className="failure-unit" title={unit.unit_id}>{unit.unit_id}</code>
                  <span className="failure-retries">
                    {unit.retries > 0 ? `重试 ${unit.retries} 次` : '未重试'}
                  </span>
                </div>
                {reasons.length > 0 ? (
                  <ul className="failure-reasons">
                    {reasons.map((reason, index) => (
                      <li key={`${reason.check ?? 'reason'}-${index}`}>
                        {reason.check ? <code className="failure-check">{reason.check}</code> : null}
                        <span>{reason.reason}</span>
                      </li>
                    ))}
                  </ul>
                ) : (
                  <p className="failure-reason-fallback">未通过翻译校验（服务端未提供原因明细）。</p>
                )}
                <p className="failure-fallback" title={unit.fallback_text}>
                  <span>成片占位文本</span>：{previewFallbackText(unit.fallback_text)}
                </p>
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="failure-panel-empty">无失败单元</p>
      )}

      <p className="failure-panel-note">
        这些单元的中文行暂用英文原文占位，其余单元与成片不受影响；重跑只会重译这些单元，已通过的单元直接命中缓存。
      </p>
    </section>
  );
}
