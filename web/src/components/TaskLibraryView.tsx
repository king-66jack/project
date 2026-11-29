/** 任务库：只负责定位、筛选和打开历史任务。 */
import type { JobPayload } from '../contract.ts';
import type { JobDeleteErrorInfo } from './JobHistory.tsx';
import { JobHistory } from './JobHistory.tsx';
import { IconFilmUpload } from './icons.tsx';

interface TaskLibraryViewProps {
  mode: 'api' | 'demo';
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
  mode, jobs, loading, error, activeJobId, deletingId, deleteError,
  onRefresh, onOpen, onDelete, onCreate,
}: TaskLibraryViewProps) {
  return (
    <div className="view view-library">
      <header className="view-heading view-heading-row">
        <div><h1>任务库</h1><p>按状态筛选，打开任务预览或下载。</p></div>
        <button type="button" className="btn btn-primary" onClick={onCreate}>
          <IconFilmUpload size={16} />创建任务
        </button>
      </header>

      {mode === 'demo' ? (
        <section className="library-readonly" aria-labelledby="demo-library-title">
          <h2 id="demo-library-title">Demo 不提供历史任务</h2>
          <p>Demo 使用内置只读任务，不读取生产任务列表。运行一次 Demo 后，可在任务详情中查看完整流程。</p>
          <button type="button" className="btn btn-secondary" onClick={onCreate}>返回工作台</button>
        </section>
      ) : (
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
      )}
    </div>
  );
}
