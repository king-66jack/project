/**
 * 状态提示行（T-068）：复用详情页既有 `translation-notice` 说明行样式族（绿=成功色系），
 * 不新造视觉。与 `ErrorState` 的报错形状区分——「已重新排队」不是错误。
 */
import type { StatusNote } from '../lib/jobFeedback.ts';

export function InlineNotice({ note }: { note: StatusNote }) {
  return (
    <div className="translation-notice" role="status">
      <div className="translation-notice-text">
        <strong>{note.title}</strong>
        <p>{note.message}</p>
      </div>
    </div>
  );
}
