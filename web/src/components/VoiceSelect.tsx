/**
 * 音色选择与管理（DESIGN §7.4 / §8.1）：
 * - 加载 GET /api/voices，默认选中 Odette；builtin 在前、uploaded 按服务端创建序分组呈现。
 * - kind 徽标区分内置/上传；删除仅限 uploaded 且需二次确认（沿用 CancelButton 确认模式）。
 * - 内置音色无删除入口；409（voice_in_use/voice_not_deletable）等错误由 App 层 ErrorState 可读呈现。
 * - canManage=false（demo 只读模式）时不渲染任何删除入口。
 */
import { useState } from 'react';
import type { Voice } from '../contract.ts';

interface VoiceSelectProps {
  voices: Voice[] | null;
  loading: boolean;
  error: string | null;
  selectedId: string;
  disabled: boolean;
  /** 仅 api 模式且 client 具备 deleteVoice 时为 true；demo 恒 false。 */
  canManage: boolean;
  deletingId: string | null;
  onSelect: (id: string) => void;
  onRetry: () => void;
  onDelete: (voice: Voice) => void;
}

const KIND_LABELS: Record<Voice['kind'], string> = {
  builtin: '内置',
  uploaded: '上传',
};

export function VoiceSelect({
  voices,
  loading,
  error,
  selectedId,
  disabled,
  canManage,
  deletingId,
  onSelect,
  onRetry,
  onDelete,
}: VoiceSelectProps) {
  const [confirmId, setConfirmId] = useState<string | null>(null);

  // builtin 在前；uploaded 保持服务端返回顺序（创建序），组内不做重排。
  const builtin = voices?.filter((v) => v.kind !== 'uploaded') ?? [];
  const uploaded = voices?.filter((v) => v.kind === 'uploaded') ?? [];

  function renderCard(voice: Voice) {
    const deletable = canManage && voice.kind === 'uploaded';
    const deleting = deletingId === voice.id;
    const confirming = confirmId === voice.id;
    return (
      <div
        key={voice.id}
        className={voice.id === selectedId ? 'voice-card selected' : 'voice-card'}
      >
        <label className="voice-card-main">
          <input
            type="radio"
            name="voice_id"
            value={voice.id}
            checked={voice.id === selectedId}
            onChange={() => onSelect(voice.id)}
          />
          <span className="voice-name">{voice.name}</span>
          <span className={`voice-kind-badge ${voice.kind}`}>{KIND_LABELS[voice.kind]}</span>
          {voice.default ? <span className="voice-default-badge">默认</span> : null}
          <code className="voice-id">{voice.id}</code>
        </label>
        {deletable ? (
          deleting ? (
            <span className="voice-delete-pending" role="status">
              删除中…
            </span>
          ) : confirming ? (
            <span className="voice-delete-confirm" role="alertdialog" aria-label="确认删除音色">
              <span className="voice-delete-confirm-text">确认删除该上传音色？</span>
              <button
                type="button"
                className="btn btn-danger btn-sm"
                onClick={() => {
                  setConfirmId(null);
                  onDelete(voice);
                }}
              >
                确认删除
              </button>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => setConfirmId(null)}
              >
                取消
              </button>
            </span>
          ) : (
            <button
              type="button"
              className="btn btn-danger-outline btn-sm"
              onClick={() => setConfirmId(voice.id)}
              aria-label={`删除音色 ${voice.name}`}
            >
              删除
            </button>
          )
        ) : null}
      </div>
    );
  }

  return (
    <fieldset className="voice-fieldset" disabled={disabled}>
      <legend>选择配音音色</legend>
      {loading ? <p className="voices-loading">音色加载中…</p> : null}
      {error ? (
        <div className="voices-error" role="alert">
          <p className="error-message">音色加载失败：{error}</p>
          <button type="button" className="btn btn-secondary" onClick={onRetry}>
            重新加载
          </button>
        </div>
      ) : null}
      {!loading && !error && voices && voices.length === 0 ? (
        <p className="voices-loading">后端未返回可用音色。</p>
      ) : null}
      {!loading && !error && voices && voices.length > 0 ? (
        <div className="voice-list" role="radiogroup" aria-label="配音音色">
          {builtin.length > 0 ? (
            <div className="voice-group">
              <p className="voice-group-title">内置音色</p>
              {builtin.map(renderCard)}
            </div>
          ) : null}
          {uploaded.length > 0 ? (
            <div className="voice-group">
              <p className="voice-group-title">上传音色（按创建顺序）</p>
              {uploaded.map(renderCard)}
            </div>
          ) : null}
        </div>
      ) : null}
    </fieldset>
  );
}