/**
 * 音色注册面板（DESIGN §7.4 / §8.1，仅 api 模式渲染）：
 * 选择 .wav 参考音频 + 对应参考文本 + 命名，POST /api/voices。
 * 前端预校验：仅 .wav、≤20 MiB（20971520 字节）、文本 ≤500 字、名称 1–40 字，
 * 任一不合规本地提示、不发请求；时长 3–30s 以服务端校验为准（400 可读展示）。
 * 400/409/507 统一错误体 {code,message} 经 ErrorState 呈现；成功后由 App 刷新列表并选中新音色。
 */
import { useRef, useState } from 'react';
import type { ChangeEvent, FormEvent } from 'react';
import {
  ClientError,
  VOICE_AUDIO_MAX_BYTES,
  VOICE_NAME_MAX_CHARS,
  VOICE_TEXT_MAX_CHARS,
} from '../contract.ts';
import { ErrorState } from './ErrorState.tsx';
import { formatBytes } from './UploadPanel.tsx';

/** 按 Unicode 码点计“字”数（与后端字符口径一致，避免代理对截断误判）。 */
export function countChars(value: string): number {
  return Array.from(value).length;
}

export function validateVoiceAudio(file: File): string | null {
  if (!file.name.toLowerCase().endsWith('.wav')) {
    return `「${file.name}」不是 .wav 文件：参考音频仅支持 .wav 格式，请重新选择。`;
  }
  if (file.size === 0) {
    return '所选参考音频为空（0 字节），请重新选择 .wav 文件。';
  }
  if (file.size > VOICE_AUDIO_MAX_BYTES) {
    return `「${file.name}」大小 ${formatBytes(file.size)} 超过上限 20 MiB（20971520 字节），已拒绝，未发起注册。请选择更小的 .wav 文件。`;
  }
  return null;
}

export function validateVoiceFields(text: string, name: string): string | null {
  const trimmedName = name.trim();
  const nameLen = countChars(trimmedName);
  if (nameLen < 1 || nameLen > VOICE_NAME_MAX_CHARS) {
    return `音色名称须为 1–${VOICE_NAME_MAX_CHARS} 字（当前 ${nameLen} 字），未发起注册。`;
  }
  if (countChars(text.trim()) === 0) {
    return '参考文本不能为空：请填写与参考音频内容一致的文本，未发起注册。';
  }
  const textLen = countChars(text);
  if (textLen > VOICE_TEXT_MAX_CHARS) {
    return `参考文本 ${textLen} 字超过上限 ${VOICE_TEXT_MAX_CHARS} 字，未发起注册。请精简后重试。`;
  }
  return null;
}

interface VoiceRegisterFormProps {
  disabled: boolean;
  /** 由 App 调 client.createVoice；成功后 App 刷新列表并选中新音色；失败抛 ClientError。 */
  onSubmit: (audio: File, text: string, name: string) => Promise<void>;
}

interface SubmitErrorInfo {
  title: string;
  code: string;
  message: string;
}

function toSubmitError(error: unknown): SubmitErrorInfo {
  const clientError = error instanceof ClientError ? error : null;
  const status = clientError?.httpStatus ?? null;
  const message =
    clientError?.message ?? (error instanceof Error ? error.message : String(error));
  if (status === 507) {
    return { title: '磁盘空间不足（507）', code: clientError?.code ?? 'insufficient_storage', message };
  }
  if (status === 409) {
    return {
      title: '音色名称冲突（409）',
      code: clientError?.code ?? 'conflict',
      message: `已存在同名或同 id 音色，请换一个名称。${message}`,
    };
  }
  if (status === 400) {
    return {
      title: '注册校验失败（400）',
      code: clientError?.code ?? 'invalid_voice',
      message: `服务端校验未通过（参考音频时长须为 3–30 秒，且与文本对应）。${message}`,
    };
  }
  return { title: '注册音色失败', code: clientError?.code ?? 'unknown_error', message };
}

export function VoiceRegisterForm({ disabled, onSubmit }: VoiceRegisterFormProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const [audio, setAudio] = useState<File | null>(null);
  const [text, setText] = useState('');
  const [name, setName] = useState('');
  const [localError, setLocalError] = useState<string | null>(null);
  const [submitError, setSubmitError] = useState<SubmitErrorInfo | null>(null);
  const [submitting, setSubmitting] = useState(false);

  const textLen = countChars(text);
  const nameLen = countChars(name.trim());

  function onFileChange(event: ChangeEvent<HTMLInputElement>): void {
    const picked = event.target.files?.[0] ?? null;
    event.target.value = '';
    if (!picked) return;
    const problem = validateVoiceAudio(picked);
    if (problem) {
      setAudio(null);
      setLocalError(problem);
      return;
    }
    setAudio(picked);
    setLocalError(null);
    setSubmitError(null);
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>): Promise<void> {
    event.preventDefault();
    if (disabled || submitting) return;
    setSubmitError(null);
    if (!audio) {
      setLocalError('请先选择 .wav 参考音频文件，未发起注册。');
      return;
    }
    const problem = validateVoiceAudio(audio) ?? validateVoiceFields(text, name);
    if (problem) {
      setLocalError(problem);
      return;
    }
    setLocalError(null);
    setSubmitting(true);
    try {
      await onSubmit(audio, text.trim(), name.trim());
      // 成功：清空表单；列表刷新与选中新音色由 App 完成。
      setAudio(null);
      setText('');
      setName('');
      if (inputRef.current) inputRef.current.value = '';
    } catch (error) {
      setSubmitError(toSubmitError(error));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <form className="voice-fieldset voice-register" onSubmit={handleSubmit} noValidate>
      <fieldset className="voice-register-fields" disabled={disabled || submitting}>
        <legend>注册新音色（上传参考音频）</legend>
        <p className="voice-register-hint">
          仅 .wav、≤20 MiB（20971520 字节）、时长 3–30 秒（以服务端校验为准）；参考文本 ≤500
          字且须与音频内容一致；名称 1–40 字。超限将在本地拒绝，不发请求。
        </p>

        <div className="voice-form-row">
          <label className="voice-form-label" htmlFor="voice-audio-input">
            参考音频（.wav）
          </label>
          <input
            ref={inputRef}
            id="voice-audio-input"
            type="file"
            accept=".wav,audio/wav,audio/x-wav"
            onChange={onFileChange}
          />
        </div>
        {audio ? (
          <div className="file-info">
            <span className="file-name" title={audio.name}>
              {audio.name}
            </span>
            <span className="file-meta">{formatBytes(audio.size)}</span>
            <button
              type="button"
              className="btn btn-link"
              onClick={() => {
                setAudio(null);
                if (inputRef.current) inputRef.current.value = '';
              }}
            >
              移除
            </button>
          </div>
        ) : null}

        <div className="voice-form-row">
          <label className="voice-form-label" htmlFor="voice-text-input">
            参考文本（与音频内容一致，≤{VOICE_TEXT_MAX_CHARS} 字）
          </label>
          <textarea
            id="voice-text-input"
            className="voice-textarea"
            rows={3}
            value={text}
            onChange={(e) => setText(e.target.value)}
            placeholder="逐字填写参考音频中说的内容"
          />
          <span className={textLen > VOICE_TEXT_MAX_CHARS ? 'voice-char-count over' : 'voice-char-count'}>
            {textLen}/{VOICE_TEXT_MAX_CHARS}
          </span>
        </div>

        <div className="voice-form-row">
          <label className="voice-form-label" htmlFor="voice-name-input">
            音色名称（1–{VOICE_NAME_MAX_CHARS} 字）
          </label>
          <input
            id="voice-name-input"
            className="voice-input"
            type="text"
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder="例如：讲师男声"
          />
          <span className={nameLen > VOICE_NAME_MAX_CHARS ? 'voice-char-count over' : 'voice-char-count'}>
            {nameLen}/{VOICE_NAME_MAX_CHARS}
          </span>
        </div>

        <div className="voice-form-actions">
          <button type="submit" className="btn btn-primary" disabled={disabled || submitting}>
            {submitting ? '正在注册…' : '注册音色'}
          </button>
          {submitting ? <span className="start-hint">正在上传参考音频，请稍候。</span> : null}
        </div>
      </fieldset>

      {localError ? (
        <ErrorState title="本地校验未通过" code="local_validation" message={localError} />
      ) : null}
      {submitError ? (
        <ErrorState title={submitError.title} code={submitError.code} message={submitError.message} />
      ) : null}
    </form>
  );
}