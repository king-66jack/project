/** 字幕对话区的会话级恢复状态；不读写既有 localStorage 键。 */
export interface SubtitleConversationState {
  query: string;
  currentCueIndex: number | null;
  follow: boolean;
}

const STORAGE_PREFIX = 'studyhack.subtitleConversation.v1:';

export function readSubtitleConversation(jobId: string): SubtitleConversationState {
  const fallback: SubtitleConversationState = { query: '', currentCueIndex: null, follow: true };
  if (!jobId) return fallback;
  try {
    const raw = sessionStorage.getItem(`${STORAGE_PREFIX}${encodeURIComponent(jobId)}`);
    if (!raw) return fallback;
    const value = JSON.parse(raw) as Partial<SubtitleConversationState>;
    return {
      query: typeof value.query === 'string' ? value.query : '',
      currentCueIndex:
        typeof value.currentCueIndex === 'number' && Number.isInteger(value.currentCueIndex)
          ? value.currentCueIndex
          : null,
      follow: typeof value.follow === 'boolean' ? value.follow : true,
    };
  } catch {
    return fallback;
  }
}

export function writeSubtitleConversation(jobId: string, state: SubtitleConversationState): void {
  if (!jobId) return;
  try {
    sessionStorage.setItem(`${STORAGE_PREFIX}${encodeURIComponent(jobId)}`, JSON.stringify(state));
  } catch {
    // 隐私模式或存储不可用时，不阻断本次字幕校对。
  }
}

export function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}
