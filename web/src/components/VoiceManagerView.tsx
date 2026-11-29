/** 音色管理：选择、上传和删除音色，不占据任务创建页。 */
import type { Voice } from '../contract.ts';
import type { UploadErrorInfo } from './CreateTaskView.tsx';
import { ErrorState } from './ErrorState.tsx';
import { VoiceRegisterForm } from './VoiceRegisterForm.tsx';
import { VoiceSelect } from './VoiceSelect.tsx';
import { IconMic } from './icons.tsx';

interface VoiceManagerViewProps {
  mode: 'api' | 'demo';
  voices: Voice[] | null;
  voicesLoading: boolean;
  voicesError: string | null;
  selectedVoiceId: string;
  canManage: boolean;
  deletingId: string | null;
  deleteError: UploadErrorInfo | null;
  onSelect: (id: string) => void;
  onRetry: () => void;
  onDelete: (voice: Voice) => void;
  onRegister: (audio: File, text: string, name: string) => Promise<void>;
}

export function VoiceManagerView({
  mode, voices, voicesLoading, voicesError, selectedVoiceId, canManage, deletingId,
  deleteError, onSelect, onRetry, onDelete, onRegister,
}: VoiceManagerViewProps) {
  return (
    <div className="view view-voices" data-mode={mode}>
      <header className="view-heading"><h1>音色管理</h1><p>管理中文配音使用的内置音色与个人参考音频。</p></header>
      {deleteError ? <ErrorState title={deleteError.title} code={deleteError.code} message={deleteError.message} /> : null}
      <div className="voice-manager-grid">
        <section className="voice-library" aria-labelledby="voice-library-title">
          <div className="detail-section-head"><h2 id="voice-library-title">可用音色</h2><span>{voices?.length ?? 0} 个</span></div>
          <VoiceSelect
            voices={voices}
            loading={voicesLoading}
            error={voicesError}
            selectedId={selectedVoiceId}
            disabled={false}
            canManage={canManage}
            deletingId={deletingId}
            onSelect={onSelect}
            onRetry={onRetry}
            onDelete={onDelete}
          />
        </section>
        <section className="voice-register-panel" aria-labelledby="voice-register-title">
          <div className="detail-section-head"><h2 id="voice-register-title">添加个人音色</h2><IconMic size={19} /></div>
          {canManage ? (
            <VoiceRegisterForm disabled={false} onSubmit={onRegister} />
          ) : (
            <div className="voice-readonly"><IconMic size={28} /><h3>Demo 仅展示内置音色</h3><p>Demo 不会上传参考音频，也不会删除任何音色。切换到生产模式后可管理个人音色。</p></div>
          )}
        </section>
      </div>
    </div>
  );
}
