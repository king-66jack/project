/**
 * 生产 API client —— 严格按 docs/DESIGN.md §7 冻结路径/字段对接，不自创接口。
 * 命名空间：web/src/api/（与 web/src/demo/ 完全隔离，DESIGN §8.2）。
 * 进度使用 SSE（GET /api/jobs/{id}/events），禁止长任务轮询。
 */
import type {
  CreateJobResult,
  DeleteGlossaryResult,
  DeleteJobResult,
  DeleteVoiceResult,
  Disposition,
  GlossariesPayload,
  ImportGlossaryResult,
  JobClient,
  JobFailures,
  JobPayload,
  JobsPayload,
  JobStatus,
  Voice,
  VoicesPayload,
} from '../contract.ts';
import { ClientError, isTerminal } from '../contract.ts';

async function toClientError(res: Response): Promise<ClientError> {
  let code = `http_${res.status}`;
  let message = `请求失败（HTTP ${res.status}）`;
  try {
    const body: unknown = await res.json();
    if (body && typeof body === 'object') {
      const record = body as Record<string, unknown>;
      if (typeof record.code === 'string' && typeof record.message === 'string') {
        code = record.code;
        message = record.message;
      }
    }
  } catch {
    // 响应体不是统一错误 JSON 时保留 HTTP 兜底信息
  }
  return new ClientError(code, message, res.status);
}

async function requestJson<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response;
  try {
    res = await fetch(path, init);
  } catch {
    throw new ClientError(
      'network_error',
      '无法连接后端服务。请确认 server 已启动；也可切换到 Demo 演示模式查看完整流程。',
      null,
    );
  }
  if (!res.ok) throw await toClientError(res);
  return (await res.json()) as T;
}

export const apiClient: JobClient = {
  mode: 'api',

  /** GET /api/voices → {default_voice_id, voices:[{id,name,default,kind}]}（§7.4） */
  listVoices() {
    return requestJson<VoicesPayload>('/api/voices');
  },

  /**
   * POST /api/voices multipart：audio(.wav≤20MiB)+text(≤500)+name(1–40) → 201 新建项（§7.4）。
   * 前端预校验在 VoiceRegisterForm 完成（超限不发请求）；时长 3–30s 由服务端校验，
   * 400/409/507 统一错误体 {code,message} 经 ClientError 透出。
   */
  createVoice(audio: File, text: string, name: string) {
    const form = new FormData();
    form.append('audio', audio, audio.name);
    form.append('text', text);
    form.append('name', name);
    return requestJson<Voice>('/api/voices', { method: 'POST', body: form });
  },

  /** DELETE /api/voices/{id} → 200 {id,deleted:true}；仅 uploaded 可删，409/404 透出（§7.4）。 */
  deleteVoice(id: string) {
    return requestJson<DeleteVoiceResult>(`/api/voices/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    });
  },

  /**
   * GET /api/glossaries → {glossaries:[{course,term_count,videos,updated_at,kind}]}（§7.9）。
   * 术语表是可选资源：空数组表示未配置，翻译照常运行、不启用术语约束（SPEC §8）。
   */
  listGlossaries() {
    return requestJson<GlossariesPayload>('/api/glossaries');
  },

  /**
   * POST /api/glossaries/{course} multipart：file(.json ≤5MiB) + 可选 videos（逗号分隔的
   * 视频 stem，服务端写回 courses.yaml）→ 201 {course,term_count,skipped,kind:"imported"}（§7.9）。
   * 前端预校验在 GlossaryManagerView 完成（超限/非 .json 不发请求）；
   * 400 glossary_invalid / 507 统一错误体 {code,message} 经 ClientError 透出。
   */
  importGlossary(course: string, file: File, videos?: string[]) {
    const form = new FormData();
    form.append('file', file, file.name);
    if (videos && videos.length > 0) form.append('videos', videos.join(','));
    return requestJson<ImportGlossaryResult>(
      `/api/glossaries/${encodeURIComponent(course)}`,
      { method: 'POST', body: form },
    );
  },

  /** DELETE /api/glossaries/{course} → 200 {course,deleted:true}；不存在 404（§7.9）。 */
  deleteGlossary(course: string) {
    return requestJson<DeleteGlossaryResult>(
      `/api/glossaries/${encodeURIComponent(course)}`,
      { method: 'DELETE' },
    );
  },

  /** POST /api/jobs multipart：video 必填、voice_id 可选默认 voice_odette；202/400/507（§7.1） */
  async createJob(file, voiceId) {
    if (!file) {
      throw new ClientError('missing_video', '请先选择要上传的视频文件。', 400);
    }
    const form = new FormData();
    form.append('video', file, file.name);
    form.append('voice_id', voiceId);
    return requestJson<CreateJobResult>('/api/jobs', { method: 'POST', body: form });
  },

  /** GET /api/jobs → {jobs:[§7.2 payload]}，id 降序（§7.7 历史列表，目录扫描非数据库）。 */
  listJobs() {
    return requestJson<JobsPayload>('/api/jobs');
  },

  /**
   * DELETE /api/jobs/{id} → 200 {id,deleted:true}（§7.7）。
   * 仅终态可删；queued/running/cancelling 拒删 409 job_not_deletable，404 job_not_found，
   * 统一错误体经 ClientError 透出，由 UI 做可读提示。
   */
  deleteJob(id: string) {
    return requestJson<DeleteJobResult>(`/api/jobs/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    });
  },

  /**
   * POST /api/jobs/{id}/retry → 200 完整 payload（§7.8）：status=queued、stage=null、
   * percent=0、error=null，artifacts 保留旧产物。仅 failed/cancelled 可重跑，
   * 其余状态 409 job_not_retryable，不存在 404 job_not_found，统一错误体经 ClientError 透出。
   */
  retryJob(id) {
    return requestJson<JobPayload>(`/api/jobs/${encodeURIComponent(id)}/retry`, {
      method: 'POST',
    });
  },

  /**
   * GET /api/jobs/{id}/failures（§7.10）→ 200 三形状；
   * `failures.json` 缺失/损坏由服务端兜底成 `status:"none"` 空形状（不是错误），
   * 只有任务不存在才 404 `job_not_found`，统一错误体经 ClientError 透出。
   */
  getJobFailures(id) {
    return requestJson<JobFailures>(`/api/jobs/${encodeURIComponent(id)}/failures`);
  },

  /** GET /api/jobs/{id}（§7.2）；404 由统一错误体透出。 */
  getJob(id) {
    return requestJson<JobPayload>(`/api/jobs/${encodeURIComponent(id)}`);
  },

  /** POST /api/jobs/{id}/cancel → {status}；404/409 透出，终态以服务端为准（§7.3）。 */
  cancelJob(id) {
    return requestJson<{ status: JobStatus }>(`/api/jobs/${encodeURIComponent(id)}/cancel`, {
      method: 'POST',
    });
  },

  /**
   * GET /api/jobs/{id}/events（§7.5）：text/event-stream，
   * 事件 id 为递增 seq，data 与 GET /api/jobs/{id} payload 完全同构。
   * 新建 EventSource 不带 Last-Event-ID → 服务端从首条事件全量幂等回放（刷新恢复契约）；
   * 会话内断线由浏览器 EventSource 自动重连并携带 Last-Event-ID 续传，无需前端处理。
   * 终态（succeeded/failed/cancelled/completed_partial）后关闭连接；异常经 onError 上报，不轮询。
   */
  subscribeJob(id, onPayload, onError) {
    const es = new EventSource(`/api/jobs/${encodeURIComponent(id)}/events`);
    let lastSeq = -1;
    let closed = false;
    es.onmessage = (ev: MessageEvent<string>) => {
      if (closed) return;
      try {
        if (ev.lastEventId !== '') {
          const seq = Number(ev.lastEventId);
          if (Number.isFinite(seq)) {
            if (seq <= lastSeq) return; // seq 递增，忽略重复/乱序事件
            lastSeq = seq;
          }
        }
        const payload = JSON.parse(ev.data) as JobPayload;
        onPayload(payload);
        if (isTerminal(payload.status)) {
          closed = true;
          es.close();
        }
      } catch {
        onError(new ClientError('sse_payload_error', 'SSE 事件数据解析失败。', null));
      }
    };
    es.onerror = () => {
      if (!closed) {
        onError(
          new ClientError('sse_error', '进度事件流（SSE）连接异常，正在尝试重连…', null),
        );
      }
    };
    return () => {
      closed = true;
      es.close();
    };
  },

  /** GET /api/jobs/{id}/artifacts/{kind}?disposition=inline|attachment（§7.6，白名单四类） */
  artifactUrl(id, kind, disposition: Disposition = 'inline') {
    return `/api/jobs/${encodeURIComponent(id)}/artifacts/${kind}?disposition=${disposition}`;
  },

  /** 以 inline 方式读取 SRT 文本用于双语字幕预览。 */
  async getArtifactText(id, kind) {
    const url = `/api/jobs/${encodeURIComponent(id)}/artifacts/${kind}?disposition=inline`;
    let res: Response;
    try {
      res = await fetch(url);
    } catch {
      throw new ClientError('network_error', '无法连接后端服务，字幕预览加载失败。', null);
    }
    if (!res.ok) throw await toClientError(res);
    return res.text();
  },
};