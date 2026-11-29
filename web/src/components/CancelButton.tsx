/**
 * 取消按钮：需二次确认；取消中状态只反映服务端真实状态（cancelling），
 * 终态 cancelled 一律来自后端 payload/SSE，前端不伪造取消结果（DESIGN §8.1）。
 */
import { useState } from 'react';
import type { JobStatus } from '../contract.ts';
import { IconClose } from './icons.tsx';

interface CancelButtonProps {
  status: JobStatus;
  requesting: boolean;
  error: string | null;
  onConfirmCancel: () => void;
}

export function CancelButton({ status, requesting, error, onConfirmCancel }: CancelButtonProps) {
  const [confirming, setConfirming] = useState(false);

  if (status === 'cancelling' || requesting) {
    return (
      <div className="cancel-pending" role="status">
        <span className="spinner" aria-hidden="true" />
        <span>取消中…已请求后端终止子进程，等待真实终态（不会伪造取消结果）。</span>
      </div>
    );
  }

  if (status !== 'queued' && status !== 'running') return null;

  return (
    <div className="cancel-box">
      {confirming ? (
        <div className="cancel-confirm" role="alertdialog" aria-label="确认取消任务">
          <p>确认取消当前任务？已完成的产物会保留，取消后任务不可恢复运行。</p>
          <div className="cancel-confirm-actions">
            <button
              type="button"
              className="btn btn-danger"
              onClick={() => {
                setConfirming(false);
                onConfirmCancel();
              }}
            >
              确认取消
            </button>
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => setConfirming(false)}
            >
              继续运行
            </button>
          </div>
        </div>
      ) : (
        <button
          type="button"
          className="btn btn-danger-outline"
          onClick={() => setConfirming(true)}
        >
          <IconClose size={15} />
          取消任务
        </button>
      )}
      {error ? <p className="cancel-error">{error}</p> : null}
    </div>
  );
}