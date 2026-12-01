/** 工作台：只负责创建任务；运行中的任务交给独立详情视图。 */
import type { Voice } from '../contract.ts';
import type { DemoScenario } from '../demo/client.ts';
import { DEMO_SAMPLE_META } from '../demo/data.ts';
import { ErrorState } from './ErrorState.tsx';
import { UploadPanel } from './UploadPanel.tsx';
import { VoiceRegisterForm } from './VoiceRegisterForm.tsx';
import { VoiceSelect } from './VoiceSelect.tsx';
import { IconMic, IconPlay, IconSubtitles, IconVideo, IconWave } from './icons.tsx';

export interface UploadErrorInfo {
  title: string;
  code: string | null;
  message: string;
}

interface CreateTaskViewProps {
  mode: 'api' | 'demo';
  file: File | null;
  voices: Voice[] | null;
  voicesLoading: boolean;
  voicesError: string | null;
  selectedVoiceId: string;
  selectedVoiceName: string;
  uploading: boolean;
  uploadError: UploadErrorInfo | null;
  demoScenario: DemoScenario;
  canManageVoices: boolean;
  deletingVoiceId: string | null;
  voiceDeleteError: UploadErrorInfo | null;
  onSelectFile: (file: File) => void;
  onRejectFile: (message: string) => void;
  onClearFile: () => void;
  onSelectVoice: (id: string) => void;
  onRetryVoices: () => void;
  onDeleteVoice: (voice: Voice) => void;
  onRegisterVoice: (audio: File, text: string, name: string) => Promise<void>;
  onDemoScenario: (scenario: DemoScenario) => void;
  onStart: () => void;
}

export function CreateTaskView({
  mode, file, voices, voicesLoading, voicesError, selectedVoiceId, selectedVoiceName,
  uploading, uploadError, demoScenario, canManageVoices, deletingVoiceId, voiceDeleteError,
  onSelectFile, onRejectFile, onClearFile, onSelectVoice, onRetryVoices, onDeleteVoice,
  onRegisterVoice, onDemoScenario, onStart,
}: CreateTaskViewProps) {
  const canStart = mode === 'demo' ? !uploading : !!file && !uploading;

  return (
    <div className="view view-create">
      <header className="view-heading">
        <h1>创建配音任务</h1>
        <p>选择本地 MP4 与配音音色，生成双语字幕和中文配音成片。</p>
      </header>

      <div className="create-grid">
        <section className="create-source" aria-labelledby="source-title">
          <div className="section-heading"><h2 id="source-title">选择视频</h2></div>
          <UploadPanel
            file={file}
            disabled={uploading}
            demoMode={mode === 'demo'}
            demoSample={DEMO_SAMPLE_META}
            onSelect={onSelectFile}
            onReject={onRejectFile}
            onClear={onClearFile}
          />
          <div className="output-brief">
            <h3>本次输出</h3>
            <ul className="output-brief-list">
              <li><IconVideo size={18} />中文配音成片</li>
              <li><IconSubtitles size={18} />双语与中文字幕</li>
              <li><IconWave size={18} />独立中文音轨</li>
            </ul>
            <p>以音频为主轴压缩死时间，成片时长短于源视频属于预期。</p>
          </div>
        </section>

        <section className="create-voice" aria-labelledby="voice-title">
          <div className="section-heading"><h2 id="voice-title">选择音色</h2></div>
          <div className="field-tools">
            <span>{voicesLoading ? '正在读取音色…' : `${voices?.length ?? 0} 个可用音色`}</span>
            {canManageVoices ? <span className="manage-hint"><IconMic size={14} />上传音色可在此管理</span> : null}
          </div>
          <VoiceSelect
            voices={voices}
            loading={voicesLoading}
            error={voicesError}
            selectedId={selectedVoiceId}
            disabled={uploading}
            canManage={canManageVoices}
            deletingId={deletingVoiceId}
            onSelect={onSelectVoice}
            onRetry={onRetryVoices}
            onDelete={onDeleteVoice}
          />
          <div className="selection-summary"><span>当前选择</span><strong>{selectedVoiceName}</strong></div>

          {canManageVoices ? (
            <details className="voice-register-disclosure">
              <summary><IconMic size={16} />添加个人音色</summary>
              <VoiceRegisterForm disabled={uploading} onSubmit={onRegisterVoice} />
            </details>
          ) : null}
        </section>
      </div>

      {mode === 'demo' ? (
        <div className="demo-scenario" role="radiogroup" aria-label="Demo 场景">
          <span className="demo-scenario-label">Demo 场景</span>
          <label>
            <input type="radio" name="demo-scenario" checked={demoScenario === 'success'}
              disabled={uploading} onChange={() => onDemoScenario('success')} />
            成功流程（含时间压缩）
          </label>
          <label>
            <input type="radio" name="demo-scenario" checked={demoScenario === 'failure'}
              disabled={uploading} onChange={() => onDemoScenario('failure')} />
            翻译阶段失败（translation_failed）
          </label>
        </div>
      ) : null}

      {voiceDeleteError ? (
        <ErrorState title={voiceDeleteError.title} code={voiceDeleteError.code} message={voiceDeleteError.message} />
      ) : null}

      {uploadError ? (
        <div className="inline-error" role="alert">
          <div><strong>{uploadError.title}</strong><p>{uploadError.message}</p>{uploadError.code ? <code>{uploadError.code}</code> : null}</div>
          {canStart ? <button type="button" className="btn btn-secondary btn-sm" onClick={onStart}>重试</button> : null}
        </div>
      ) : null}

      <div className="create-actions">
        <div>
          <strong>{mode === 'demo' ? '运行本地演示' : '确认生成'}</strong>
          <p>{mode === 'demo' ? '使用内置样片运行本地模拟。' : file ? '视频与音色已就绪，可以开始生成。' : '请先选择一个本地视频文件。'}</p>
        </div>
        <button type="button" className="btn btn-primary btn-start" onClick={onStart} disabled={!canStart}>
          <IconPlay size={16} />{uploading ? '正在上传…' : mode === 'demo' ? '运行 Demo 流程' : '开始生成'}
        </button>
      </div>
    </div>
  );
}
