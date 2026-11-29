/**
 * 上传面板：选择/拖入本地视频，展示文件信息与校验错误（DESIGN §8.1）。
 * 仅接受 .mp4（与后端 server/api/storage.py 一致，其它扩展名后端返回 400）；
 * 客户端上限 1 GiB = 1024^3 = 1073741824 字节（二进制口径，Lead 定值），超出直接拒绝不发请求。
 * 磁盘不足由后端 507 返回并在 App 层展示。
 * Demo 模式不上传任何文件，仅提示使用内置本地样片。
 */
import { useRef, useState } from 'react';
import type { ChangeEvent, DragEvent } from 'react';
import { IconFilmUpload, IconVideo } from './icons.tsx';

/** 1 GiB（二进制口径）：1024 * 1024 * 1024 = 1073741824 字节。 */
export const MAX_UPLOAD_BYTES = 1024 ** 3;

export function validateVideoFile(file: File): string | null {
  const lowerName = file.name.toLowerCase();
  if (!lowerName.endsWith('.mp4')) {
    return `「${file.name}」不是 .mp4 文件：仅支持 .mp4 格式（与后端一致，其它格式会被拒绝），请重新选择。`;
  }
  if (file.size === 0) {
    return '所选文件为空（0 字节），请重新选择视频。';
  }
  if (file.size > MAX_UPLOAD_BYTES) {
    return `「${file.name}」大小 ${formatBytes(file.size)} 超过上限 1 GiB（1073741824 字节），已拒绝，未发起上传。请选择更小的 .mp4 文件。`;
  }
  return null;
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let unit = 'B';
  for (const next of units) {
    if (value < 1024) break;
    value /= 1024;
    unit = next;
  }
  return `${value.toFixed(value >= 100 ? 0 : 1)} ${unit}`;
}

interface UploadPanelProps {
  file: File | null;
  disabled: boolean;
  demoMode: boolean;
  demoSample: { name: string; size: number; type: string } | null;
  onSelect: (file: File) => void;
  onReject: (message: string) => void;
  onClear: () => void;
}

export function UploadPanel({
  file,
  disabled,
  demoMode,
  demoSample,
  onSelect,
  onReject,
  onClear,
}: UploadPanelProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [dragging, setDragging] = useState(false);

  function handleFiles(files: FileList | null): void {
    if (disabled || !files || files.length === 0) return;
    const picked = files[0];
    const problem = validateVideoFile(picked);
    if (problem) {
      onReject(problem);
      return;
    }
    onSelect(picked);
  }

  function onInputChange(event: ChangeEvent<HTMLInputElement>): void {
    handleFiles(event.target.files);
    event.target.value = '';
  }

  function onDragOver(event: DragEvent<HTMLLabelElement>): void {
    event.preventDefault();
    if (!disabled) setDragging(true);
  }

  function onDragLeave(event: DragEvent<HTMLLabelElement>): void {
    event.preventDefault();
    setDragging(false);
  }

  function onDrop(event: DragEvent<HTMLLabelElement>): void {
    event.preventDefault();
    setDragging(false);
    handleFiles(event.dataTransfer.files);
  }

  const shown = file
    ? { name: file.name, size: file.size, type: file.type || '未知类型' }
    : demoMode && demoSample
      ? demoSample
      : null;
  const selected = Boolean(shown);

  return (
    <div className={selected ? 'upload-panel has-selection' : 'upload-panel'}>
      <label
        className={[
          'dropzone',
          selected ? 'has-file' : '',
          dragging ? 'dragging' : '',
          disabled ? 'disabled' : '',
        ]
          .filter(Boolean)
          .join(' ')}
        onDragOver={onDragOver}
        onDragLeave={onDragLeave}
        onDrop={onDrop}
      >
        <input
          ref={inputRef}
          className="sr-only"
          type="file"
          accept=".mp4,video/mp4"
          disabled={disabled}
          onChange={onInputChange}
          aria-label="选择本地视频文件"
        />
        {shown ? (
          <>
            <span className="dropzone-icon" aria-hidden="true"><IconVideo size={24} /></span>
            <span className="selected-file-copy">
              <span className="file-name" title={shown.name}>{shown.name}</span>
              <span className="file-meta">
                {formatBytes(shown.size)} · {shown.type}
                {demoMode && !file ? ' · 内置只读' : ''}
              </span>
            </span>
            <span className="dropzone-change">更换视频</span>
          </>
        ) : (
          <>
            <span className="dropzone-icon" aria-hidden="true"><IconFilmUpload size={30} /></span>
            <span className="dropzone-title">点击选择或拖入本地视频</span>
            <span className="dropzone-hint">仅支持 .mp4，单文件上限 1 GiB。磁盘不足会在上传时提示。</span>
          </>
        )}
      </label>

      {file ? (
        <div className="selected-file-actions">
          <span>文件已就绪</span>
          <button type="button" className="btn btn-link" onClick={onClear} disabled={disabled}>移除</button>
        </div>
      ) : null}
      {demoMode ? (
        <p className="demo-sample-note">Demo 不会上传文件，开始后使用内置本地样片。</p>
      ) : null}
    </div>
  );
}
