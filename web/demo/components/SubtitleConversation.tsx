import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import type { KeyboardEvent, ReactNode } from 'react';
import type { DemoCue } from '../lib/srt';
import { shortDemoTime } from '../lib/srt';
import { DemoIcon } from './Icon';

interface DemoSubtitleConversationProps {
  cues: readonly DemoCue[];
  mediaCueIndex: number | null;
  onSeek: (cue: DemoCue) => boolean;
}

function highlightText(text: string, query: string): ReactNode {
  const needle = query.trim().toLocaleLowerCase();
  if (!needle) return text;
  const haystack = text.toLocaleLowerCase();
  const nodes: ReactNode[] = [];
  let cursor = 0;
  let match = haystack.indexOf(needle);
  while (match >= 0) {
    if (match > cursor) nodes.push(text.slice(cursor, match));
    nodes.push(<mark key={`${match}-${text.slice(match, match + needle.length)}`}>{text.slice(match, match + needle.length)}</mark>);
    cursor = match + needle.length;
    match = haystack.indexOf(needle, cursor);
  }
  if (cursor < text.length) nodes.push(text.slice(cursor));
  return nodes;
}

export function DemoSubtitleConversation({
  cues,
  mediaCueIndex,
  onSeek,
}: DemoSubtitleConversationProps) {
  const searchId = useId();
  const regionRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLOListElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const programmaticTargetRef = useRef<number | null>(null);
  const [query, setQuery] = useState('');
  const [currentCueIndex, setCurrentCueIndex] = useState<number | null>(
    () => mediaCueIndex ?? cues[0]?.index ?? null,
  );
  const [follow, setFollow] = useState(true);
  const [locatedCueIndex, setLocatedCueIndex] = useState<number | null>(null);
  const [seekUnavailable, setSeekUnavailable] = useState(false);
  const [keyboardMode, setKeyboardMode] = useState(false);

  const trimmedQuery = query.trim();
  const cuePositions = useMemo(
    () => new Map(cues.map((cue, position) => [cue.index, position])),
    [cues],
  );
  const matchPositions = useMemo(() => {
    if (!trimmedQuery) return [];
    const needle = trimmedQuery.toLocaleLowerCase();
    return cues
      .map((cue, position) => ({ cue, position }))
      .filter(({ cue }) => cue.lines.join('\n').toLocaleLowerCase().includes(needle))
      .map(({ position }) => position);
  }, [cues, trimmedQuery]);
  const matchedCueIndexes = useMemo(
    () => new Set(matchPositions.map((position) => cues[position].index)),
    [cues, matchPositions],
  );
  const currentPosition = currentCueIndex === null ? -1 : cuePositions.get(currentCueIndex) ?? -1;
  const currentCue = currentPosition >= 0 ? cues[currentPosition] : null;
  const currentMatchPosition = currentCueIndex === null
    ? -1
    : matchPositions.indexOf(currentPosition);

  useEffect(() => {
    if (currentCueIndex !== null && cuePositions.has(currentCueIndex)) return;
    setCurrentCueIndex(cues[0]?.index ?? null);
  }, [cues, cuePositions, currentCueIndex]);

  useEffect(() => {
    if (mediaCueIndex === null || !follow) return;
    setCurrentCueIndex(mediaCueIndex);
  }, [mediaCueIndex, follow]);

  const revealCue = useCallback((cueIndex: number) => {
    const list = listRef.current;
    const cue = list?.querySelector<HTMLButtonElement>(`[data-cue-index="${cueIndex}"]`);
    if (!list || !cue) return;
    const desired = Math.max(0, Math.min(
      cue.offsetTop - (list.clientHeight - cue.offsetHeight) / 2,
      list.scrollHeight - list.clientHeight,
    ));
    programmaticTargetRef.current = desired;
    list.scrollTo({ top: desired, behavior: 'auto' });
  }, []);

  useEffect(() => {
    if (follow && currentCueIndex !== null) revealCue(currentCueIndex);
  }, [currentCueIndex, follow, revealCue]);

  function pauseFollow(): void {
    programmaticTargetRef.current = null;
    setFollow(false);
  }

  function handleListScroll(): void {
    const list = listRef.current;
    if (!list) return;
    const target = programmaticTargetRef.current;
    if (target !== null) {
      if (Math.abs(list.scrollTop - target) < 2) {
        programmaticTargetRef.current = null;
        return;
      }
      programmaticTargetRef.current = null;
    }
    setFollow(false);
  }

  function selectCue(cue: DemoCue): void {
    setFollow(false);
    setCurrentCueIndex(cue.index);
    const located = onSeek(cue);
    setLocatedCueIndex(located ? cue.index : null);
    setSeekUnavailable(!located);
    revealCue(cue.index);
  }

  function moveCue(direction: -1 | 1): void {
    if (cues.length === 0) return;
    const position = currentPosition < 0
      ? 0
      : Math.max(0, Math.min(cues.length - 1, currentPosition + direction));
    setFollow(false);
    setCurrentCueIndex(cues[position].index);
    setLocatedCueIndex(null);
    setSeekUnavailable(false);
    revealCue(cues[position].index);
  }

  function moveMatch(direction: -1 | 1): void {
    if (matchPositions.length === 0) return;
    const next = currentMatchPosition < 0
      ? (direction === 1 ? 0 : matchPositions.length - 1)
      : (currentMatchPosition + direction + matchPositions.length) % matchPositions.length;
    const position = matchPositions[next];
    setFollow(false);
    setCurrentCueIndex(cues[position].index);
    setLocatedCueIndex(null);
    setSeekUnavailable(false);
    revealCue(cues[position].index);
  }

  function locateCurrentCue(): void {
    if (!currentCue) return;
    const located = onSeek(currentCue);
    setLocatedCueIndex(located ? currentCue.index : null);
    setSeekUnavailable(!located);
  }

  function returnToCurrent(): void {
    if (mediaCueIndex !== null) setCurrentCueIndex(mediaCueIndex);
    setFollow(true);
    setLocatedCueIndex(null);
    setSeekUnavailable(false);
    if (mediaCueIndex !== null) revealCue(mediaCueIndex);
    else if (currentCueIndex !== null) revealCue(currentCueIndex);
  }

  function handleRegionKeys(event: KeyboardEvent<HTMLDivElement>): void {
    if (event.nativeEvent.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
    const target = event.target as HTMLElement;
    const editing = target.matches('input, textarea, select') || target.isContentEditable;

    if (event.key === 'Escape') {
      event.preventDefault();
      if (editing || document.activeElement === searchRef.current) {
        searchRef.current?.blur();
        regionRef.current?.focus({ preventScroll: true });
      } else {
        setKeyboardMode(false);
        target.blur();
      }
      return;
    }
    if (event.key === '/' && !editing) {
      event.preventDefault();
      searchRef.current?.focus();
      searchRef.current?.select();
      return;
    }
    if (!editing && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
      event.preventDefault();
      moveCue(event.key === 'ArrowUp' ? -1 : 1);
      return;
    }
    if (event.key === 'Enter' && !editing && (!target.closest('button') || target.closest('.demo-cue'))) {
      event.preventDefault();
      locateCurrentCue();
    }
  }

  return (
    <div
      ref={regionRef}
      className="demo-subtitle-conversation"
      role="region"
      aria-label="双语字幕对话区"
      aria-describedby={`${searchId}-help`}
      tabIndex={0}
      onKeyDown={handleRegionKeys}
      onFocusCapture={() => setKeyboardMode(true)}
      onBlurCapture={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setKeyboardMode(false);
      }}
    >
      <div className="demo-subtitle-toolbar">
        <div className="demo-subtitle-search">
          <label htmlFor={searchId}>搜索双语字幕</label>
          <div className="demo-search-control">
            <input
              ref={searchRef}
              id={searchId}
              type="search"
              value={query}
              placeholder="搜索英文或中文…"
              autoComplete="off"
              onChange={(event) => {
                setQuery(event.target.value);
                setLocatedCueIndex(null);
                setSeekUnavailable(false);
              }}
            />
            {query ? (
              <button
                type="button"
                className="demo-search-clear"
                aria-label="清除搜索"
                onClick={() => { setQuery(''); searchRef.current?.focus(); }}
              >
                <DemoIcon name="close" size={15} />
              </button>
            ) : null}
            <kbd aria-hidden="true">/</kbd>
          </div>
        </div>
        <div className="demo-match-tools">
          <span className="demo-match-count" role="status" aria-live="polite">
            {trimmedQuery ? `${matchPositions.length} 条命中` : `${cues.length} 条字幕`}
          </span>
          <button
            type="button"
            className="demo-icon-button"
            aria-label="上一个搜索命中"
            disabled={!trimmedQuery || matchPositions.length === 0}
            onClick={() => moveMatch(-1)}
          >
            <DemoIcon name="arrow-left" size={16} />
          </button>
          <button
            type="button"
            className="demo-icon-button"
            aria-label="下一个搜索命中"
            disabled={!trimmedQuery || matchPositions.length === 0}
            onClick={() => moveMatch(1)}
          >
            <DemoIcon name="arrow-right" size={16} />
          </button>
        </div>
        <button
          type="button"
          className="demo-button demo-button-secondary demo-return-current"
          onClick={returnToCurrent}
          disabled={follow}
        >
          回当前
        </button>
      </div>

      <div className="demo-subtitle-status" role="status" aria-live="polite">
        <span>
          {currentCue && currentPosition >= 0
            ? `第 ${currentPosition + 1} / ${cues.length} 条 · ${shortDemoTime(currentCue.start)}`
            : '暂无字幕'}
        </span>
        <span className={follow ? 'is-following' : ''}>
          {follow ? '正在跟随当前字幕' : '已暂停跟随'}
        </span>
        {seekUnavailable ? <span>媒体尚未就绪，无法定位</span> : null}
        {!seekUnavailable && locatedCueIndex === currentCueIndex ? <span>已定位到媒体</span> : null}
      </div>

      {trimmedQuery && matchPositions.length === 0 ? (
        <p className="demo-no-match">没有匹配项，请尝试其他英文或中文关键词。</p>
      ) : null}

      <ol
        ref={listRef}
        className="demo-cue-list"
        aria-label="双语字幕列表"
        onScroll={handleListScroll}
        onWheel={pauseFollow}
        onTouchMove={pauseFollow}
      >
        {cues.map((cue) => {
          const isCurrent = cue.index === currentCueIndex;
          const isMatch = matchedCueIndexes.has(cue.index);
          return (
            <li key={cue.index}>
              <button
                type="button"
                className={`demo-cue${isCurrent ? ' is-current' : ''}${isMatch ? ' is-match' : ''}`}
                data-cue-index={cue.index}
                aria-current={isCurrent ? 'true' : undefined}
                tabIndex={isCurrent ? 0 : -1}
                onClick={() => selectCue(cue)}
              >
                <span className="demo-cue-time">
                  <span className="demo-cue-time-start">{shortDemoTime(cue.start)}</span>
                  <span className="demo-cue-time-end">{shortDemoTime(cue.end)}</span>
                </span>
                <span className="demo-cue-body">
                  <span className="demo-cue-en">{highlightText(cue.lines[0] ?? '', isMatch ? trimmedQuery : '')}</span>
                  {cue.lines.length > 1 ? (
                    <span className="demo-cue-zh">{highlightText(cue.lines.slice(1).join(' '), isMatch ? trimmedQuery : '')}</span>
                  ) : null}
                </span>
              </button>
            </li>
          );
        })}
      </ol>
      <p id={`${searchId}-help`} className="demo-keyboard-help">
        {keyboardMode
          ? '键盘模式：↑↓ 切换字幕，Enter 定位媒体，/ 搜索，Esc 退出。'
          : '聚焦此区域后可使用 ↑↓、Enter、/ 与 Esc。'}
      </p>
    </div>
  );
}
