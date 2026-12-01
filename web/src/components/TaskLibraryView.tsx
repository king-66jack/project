/** 任务库：只负责定位、筛选和打开历史任务（真实端与静态演示共用同一列表）。 */
import type { JobPayload } from '../contract.ts';
import type { JobDeleteErrorInfo } from './JobHistory.tsx';
import { JobHistory } from './JobHistory.tsx';
import { IconFilmUpload } from './icons.tsx';

interface TaskLibraryViewProps {
  jobs: JobPayload[] | null;
  loading: boolean;
  error: string | null;
  activeJobId: string | null;
  deletingId: string | null;
  deleteError: JobDeleteErrorInfo | null;
  onRefresh: () => void;
  onOpen: (job: JobPayload) => void;
  onDelete: (job: JobPayload) => void;
  onCreate: () => void;
}

export function TaskLibraryView({
  jobs, loading, error, activeJobId, deletingId, deleteError,
  onRefresh, onOpen, onDelete, onCreate,
}: TaskLibraryViewProps) {
  return (
    <div className="view view-library">
      <header className="view-heading view-heading-row">
        <div><h1>任务库</h1><p>按状态或关键词筛选，打开任务预览或下载。</p></div>
        <button type="button" className="btn btn-primary" onClick={onCreate}>
          <IconFilmUpload size={16} />创建任务
        </button>
      </header>

      <JobHistory
        jobs={jobs}
        loading={loading}
        error={error}
        activeJobId={activeJobId}
        deletingId={deletingId}
        deleteError={deleteError}
        onRefresh={onRefresh}
        onOpen={onOpen}
        onDelete={onDelete}
      />
    </div>
  );
}
