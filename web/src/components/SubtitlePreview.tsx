/** 双语字幕对话区：限高滚动、全文搜索、媒体定位与跟随恢复。 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { KeyboardEvent } from 'react';
import type { SrtCue } from '../lib/srt.ts';
import { shortTime } from '../lib/srt.ts';
import {
  escapeRegExp,
  readSubtitleConversation,
  writeSubtitleConversation,
} from '../lib/subtitleConversation.ts';
import { CueRow } from './CueRow.tsx';
import { IconArrowLeft, IconArrowRight, IconClose } from './icons.tsx';

interface SubtitlePreviewProps {
  jobId: string;
  cues: SrtCue[] | null;
  loading: boolean;
  error: string | null;
  mediaCueIndex: number | null;
  onRetry: () => void;
  onSeekCue: (cue: SrtCue) => boolean;
}

export function SubtitlePreview({
  jobId, cues, loading, error, mediaCueIndex, onRetry, onSeekCue,
}: SubtitlePreviewProps) {
  const [initialState] = useState(() => readSubtitleConversation(jobId));
  const [query, setQuery] = useState(initialState.query);
  const [currentCueIndex, setCurrentCueIndex] = useState<number | null>(initialState.currentCueIndex);
  const [follow, setFollow] = useState(initialState.follow);
  const [keyboardMode, setKeyboardMode] = useState(false);
  const [searchFocused, setSearchFocused] = useState(false);
  const [locatedCueIndex, setLocatedCueIndex] = useState<number | null>(null);
  const [seekUnavailable, setSeekUnavailable] = useState(false);
  const regionRef = useRef<HTMLDivElement>(null);
  const listRef = useRef<HTMLOListElement>(null);
  const searchRef = useRef<HTMLInputElement>(null);
  const previousMediaCueRef = useRef(mediaCueIndex);
  const mediaBaselineReadyRef = useRef(false);
  const programmaticTargetRef = useRef<number | null>(null);
  const programmaticUntilRef = useRef(0);

  const trimmedQuery = query.trim();
  const queryMatcher = useMemo(
    () => (trimmedQuery ? new RegExp(escapeRegExp(trimmedQuery), 'iu') : null),
    [trimmedQuery],
  );
  const matchPositions = useMemo(() => {
    if (!cues || !queryMatcher) return [];
    const positions: number[] = [];
    cues.forEach((cue, position) => {
      if (queryMatcher.test(cue.lines.join('\n'))) positions.push(position);
    });
    return positions;
  }, [cues, queryMatcher]);
  const matchedCueIndexes = useMemo(() => {
    const indexes = new Set<number>();
    matchPositions.forEach((position) => {
      const cue = cues?.[position];
      if (cue) indexes.add(cue.index);
    });
    return indexes;
  }, [cues, matchPositions]);
  const cuePositions = useMemo(
    () => new Map((cues ?? []).map((cue, position) => [cue.index, position])),
    [cues],
  );
  const currentPosition = currentCueIndex === null ? -1 : cuePositions.get(currentCueIndex) ?? -1;
  const currentCue = currentPosition >= 0 ? cues?.[currentPosition] ?? null : null;
  const matchCount = matchPositions.length;
  const currentMatchPosition = currentCueIndex === null
    ? -1
    : matchPositions.indexOf(currentPosition);

  useEffect(() => {
    if (!cues?.length) return;
    setCurrentCueIndex((previous) =>
      previous !== null && cuePositions.has(previous) ? previous : cues[0].index,
    );
  }, [cues, cuePositions]);

  useEffect(() => {
    writeSubtitleConversation(jobId, { query, currentCueIndex, follow });
  }, [jobId, query, currentCueIndex, follow]);

  useEffect(() => {
    if (mediaCueIndex === null) return;
    const previous = previousMediaCueRef.current;
    previousMediaCueRef.current = mediaCueIndex;
    if (!mediaBaselineReadyRef.current) {
      mediaBaselineReadyRef.current = true;
      return;
    }
    if (mediaCueIndex === previous || !follow) return;
    setCurrentCueIndex(mediaCueIndex);
  }, [mediaCueIndex, follow]);

  const revealCue = useCallback((cueIndex: number) => {
    const list = listRef.current;
    if (!list) return;
    const cue = list.querySelector<HTMLButtonElement>(`[data-cue-index="${cueIndex}"]`);
    if (!cue) return;
    const desired = Math.max(0, Math.min(
      cue.offsetTop - (list.clientHeight - cue.offsetHeight) / 2,
      list.scrollHeight - list.clientHeight,
    ));
    programmaticTargetRef.current = desired;
    programmaticUntilRef.current = performance.now() + 250;
    list.scrollTo({ top: desired, behavior: 'auto' });
  }, []);

  useEffect(() => {
    if (follow && currentCueIndex !== null) revealCue(currentCueIndex);
  }, [currentCueIndex, cues, follow, revealCue]);

  const selectCue = useCallback((cue: SrtCue) => {
    setCurrentCueIndex(cue.index);
    const located = onSeekCue(cue);
    setLocatedCueIndex(located ? cue.index : null);
    setSeekUnavailable(!located);
  }, [onSeekCue]);

  function moveCue(direction: -1 | 1): void {
    if (!cues || cues.length === 0) return;
    const position = currentPosition < 0 ? 0 : Math.max(0, Math.min(cues.length - 1, currentPosition + direction));
    setFollow(false);
    setCurrentCueIndex(cues[position].index);
    setLocatedCueIndex(null);
    setSeekUnavailable(false);
    revealCue(cues[position].index);
  }

  function moveMatch(direction: -1 | 1): void {
    if (!cues || matchPositions.length === 0) return;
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

  function returnToCurrent(): void {
    if (mediaCueIndex !== null) setCurrentCueIndex(mediaCueIndex);
    setFollow(true);
    setLocatedCueIndex(null);
    setSeekUnavailable(false);
    if (mediaCueIndex !== null) revealCue(mediaCueIndex);
    else if (currentCueIndex !== null) revealCue(currentCueIndex);
  }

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
      if (performance.now() < programmaticUntilRef.current) return;
      programmaticTargetRef.current = null;
    }
    setFollow(false);
  }

  function locateCurrentCue(): void {
    if (!currentCue) return;
    const located = onSeekCue(currentCue);
    setLocatedCueIndex(located ? currentCue.index : null);
    setSeekUnavailable(!located);
  }

  function handleRegionKeys(event: KeyboardEvent<HTMLDivElement>): void {
    if (event.nativeEvent.isComposing || event.altKey || event.ctrlKey || event.metaKey) return;
    const target = event.target as HTMLElement;
    const editing = target.matches('input, textarea, select') || target.isContentEditable;

    if (event.key === 'Escape') {
      event.preventDefault();
      event.stopPropagation();
      if (searchFocused || document.activeElement === searchRef.current) {
        setSearchFocused(false);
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
    if (event.key === 'ArrowUp' || event.key === 'ArrowDown') {
      event.preventDefault();
      moveCue(event.key === 'ArrowUp' ? -1 : 1);
      return;
    }
    if (event.key === 'Enter' && (!target.closest('button') || target.closest('.cue'))) {
      event.preventDefault();
      locateCurrentCue();
    }
  }

  const statusText = follow ? '正在跟随当前字幕' : '已暂停跟随，可回当前';

  return (
    <div
      ref={regionRef}
      className="subtitle-conversation"
      role="region"
      aria-label="双语字幕对话区"
      aria-describedby="subtitle-keyboard-help"
      tabIndex={0}
      onKeyDown={handleRegionKeys}
      onFocusCapture={() => setKeyboardMode(true)}
      onBlurCapture={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) {
          setKeyboardMode(false);
          setSearchFocused(false);
        }
      }}
    >
      <div className="subtitle-toolbar">
        <div className="subtitle-search">
          <label htmlFor={`subtitle-search-${jobId}`}>搜索双语字幕</label>
          <div className="subtitle-search-control">
            <input
              ref={searchRef}
              id={`subtitle-search-${jobId}`}
              type="search"
              value={query}
              placeholder="搜索英文或中文…"
              autoComplete="off"
              onFocus={() => setSearchFocused(true)}
              onBlur={() => setSearchFocused(false)}
              onChange={(event) => {
                setQuery(event.target.value);
                setLocatedCueIndex(null);
                setSeekUnavailable(false);
              }}
            />
            {query ? (
              <button type="button" className="subtitle-clear" aria-label="清除搜索"
                onClick={() => { setQuery(''); searchRef.current?.focus(); }}>
                <IconClose size={15} />
              </button>
            ) : null}
            <kbd aria-hidden="true">/</kbd>
          </div>
        </div>
        <div className="subtitle-match-tools">
          <span className="subtitle-match-count" role="status" aria-live="polite">
            {trimmedQuery ? `${matchCount} 条命中` : `${cues?.length ?? 0} 条字幕`}
          </span>
          <button type="button" className="subtitle-icon-button" aria-label="上一个搜索命中"
            disabled={!trimmedQuery || matchCount === 0} onClick={() => moveMatch(-1)}>
            <IconArrowLeft size={16} />
          </button>
          <button type="button" className="subtitle-icon-button" aria-label="下一个搜索命中"
            disabled={!trimmedQuery || matchCount === 0} onClick={() => moveMatch(1)}>
            <IconArrowRight size={16} />
          </button>
        </div>
        <button type="button" className="btn btn-secondary btn-sm subtitle-return" onClick={returnToCurrent} disabled={follow}>
          回当前
        </button>
      </div>

      <div className="subtitle-status" role="status" aria-live="polite">
        <span>{currentCue && currentPosition >= 0 ? `第 ${currentPosition + 1} / ${cues?.length ?? 0} 条 · ${shortTime(currentCue.start)}` : '暂无当前字幕'}</span>
        <span className={follow ? 'is-following' : ''}>{statusText}</span>
        {seekUnavailable ? <span>成片尚未就绪，无法定位媒体</span> : null}
        {!seekUnavailable && locatedCueIndex === currentCueIndex ? <span>已定位到媒体</span> : null}
      </div>
      {trimmedQuery && matchCount === 0 ? <p className="subtitle-no-match">没有匹配项，请尝试其他英文或中文关键词。</p> : null}

      {loading ? <p className="voices-loading">字幕加载中…</p> : null}
      {error ? (
        <div className="voices-error" role="alert">
          <p className="error-message">字幕预览加载失败：{error}</p>
          <button type="button" className="btn btn-secondary" onClick={onRetry}>重新加载</button>
        </div>
      ) : null}
      {!loading && !error && cues && cues.length === 0 ? (
        <p className="voices-loading">SRT 中没有可解析的字幕条。</p>
      ) : null}
      {!loading && !error && cues && cues.length > 0 ? (
        <ol
          ref={listRef}
          className="cue-list"
          aria-label="双语字幕列表"
          onScroll={handleListScroll}
          onWheel={pauseFollow}
          onTouchMove={pauseFollow}
        >
          {cues.map((cue) => (
            <CueRow
              key={cue.index}
              cue={cue}
              isCurrent={cue.index === currentCueIndex}
              isMatch={matchedCueIndexes.has(cue.index)}
              highlightQuery={matchedCueIndexes.has(cue.index) ? trimmedQuery : ''}
              tabIndex={cue.index === currentCueIndex ? 0 : -1}
              onSelect={selectCue}
            />
          ))}
        </ol>
      ) : null}
      <p id="subtitle-keyboard-help" className="subtitle-keyboard-help">
        {keyboardMode ? '键盘模式：↑↓ 切换字幕，Enter 定位媒体，/ 搜索，Esc 退出。' : '聚焦此区域后可使用 ↑↓、Enter、/ 与 Esc。'}
      </p>
    </div>
  );
}
