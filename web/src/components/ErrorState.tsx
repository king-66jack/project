/** 可读错误状态卡：覆盖上传失败/运行失败/SSE 异常等，长错误可换行不破坏布局。 */
import { IconWarning } from './icons.tsx';

interface ErrorStateProps {
  title: string;
  code?: string | null;
  message: string;
  onRetry?: () => void;
  retryLabel?: string;
}

export function ErrorState({ title, code, message, onRetry, retryLabel }: ErrorStateProps) {
  return (
    <div className="error-state" role="alert">
      <div className="error-state-head">
        <span className="error-state-icon" aria-hidden="true">
          <IconWarning size={18} />
        </span>
        <strong className="error-title">{title}</strong>
        {code ? <code className="error-code">{code}</code> : null}
      </div>
      <p className="error-message">{message}</p>
      {onRetry ? (
        <button type="button" className="btn btn-secondary" onClick={onRetry}>
          {retryLabel ?? '重试'}
        </button>
      ) : null}
    </div>
  );
}