/** 单条双语字幕；memo 避免 5000 cue 下播放进度重渲染整列表。 */
import { memo } from 'react';
import type { ReactNode } from 'react';
import type { SrtCue } from '../lib/srt.ts';
import { shortTime } from '../lib/srt.ts';
import { escapeRegExp } from '../lib/subtitleConversation.ts';

interface CueRowProps {
  cue: SrtCue;
  isCurrent: boolean;
  isMatch: boolean;
  highlightQuery: string;
  tabIndex: number;
  onSelect: (cue: SrtCue) => void;
}

function highlightText(text: string, query: string): ReactNode {
  if (!query) return text;
  const parts = text.split(new RegExp(`(${escapeRegExp(query)})`, 'giu'));
  return parts.map((part, index) =>
    part.toLocaleLowerCase().includes(query.toLocaleLowerCase()) ? (
      <mark className="cue-match" key={`${index}-${part}`}>{part}</mark>
    ) : part,
  );
}

export const CueRow = memo(function CueRow({
  cue, isCurrent, isMatch, highlightQuery, tabIndex, onSelect,
}: CueRowProps) {
  return (
    <li role="presentation">
      <button
        type="button"
        className={`cue${isCurrent ? ' is-current' : ''}${isMatch ? ' is-match' : ''}`}
        data-cue-index={cue.index}
        data-current={isCurrent ? 'true' : undefined}
        data-match={isMatch ? 'true' : undefined}
        aria-current={isCurrent ? 'true' : undefined}
        tabIndex={tabIndex}
        onClick={() => onSelect(cue)}
      >
        <span className="cue-time">
          <span className="cue-time-start">{shortTime(cue.start)}</span>
          <span className="cue-time-end">{shortTime(cue.end)}</span>
        </span>
        <span className="cue-body">
          <span className="cue-en">{highlightText(cue.lines[0] ?? '', highlightQuery)}</span>
          {cue.lines.length > 1 ? (
            <span className="cue-zh">{highlightText(cue.lines.slice(1).join(' '), highlightQuery)}</span>
          ) : null}
        </span>
      </button>
    </li>
  );
});
