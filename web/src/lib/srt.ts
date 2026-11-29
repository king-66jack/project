/** SRT 解析（中立工具，无副作用）。双语 SRT 约定：每条字幕英文在上、中文在下。 */

export interface SrtCue {
  index: number;
  start: string;
  end: string;
  lines: string[];
}

const TIMING = /(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})/;

export function parseSrt(text: string): SrtCue[] {
  const normalized = text.replace(/\r\n?/g, '\n').replace(/^\uFEFF/, '');
  const blocks = normalized.split(/\n{2,}/);
  const cues: SrtCue[] = [];
  for (const block of blocks) {
    const lines = block
      .split('\n')
      .map((line) => line.trim())
      .filter((line) => line.length > 0);
    if (lines.length === 0) continue;
    const timingIdx = lines.findIndex((line) => TIMING.test(line));
    if (timingIdx === -1) continue;
    const match = lines[timingIdx].match(TIMING);
    if (!match) continue;
    const index =
      timingIdx > 0 && /^\d+$/.test(lines[0]) ? parseInt(lines[0], 10) : cues.length + 1;
    cues.push({
      index,
      start: match[1],
      end: match[2],
      lines: lines.slice(timingIdx + 1),
    });
  }
  return cues;
}

/** SRT 时间码转秒数；非法值返回 null，交由调用层保留原状态。 */
export function srtTimeToSeconds(value: string): number | null {
  const match = value.match(/^(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})$/);
  if (!match) return null;
  const hours = parseInt(match[1], 10);
  const minutes = parseInt(match[2], 10);
  const seconds = parseInt(match[3], 10);
  const milliseconds = parseInt(match[4].padEnd(3, '0'), 10);
  if (minutes > 59 || seconds > 59) return null;
  return hours * 3600 + minutes * 60 + seconds + milliseconds / 1000;
}

/** 二分定位当前 cue；间隙保留上一条，视频起点之前定位首条。 */
export function findCueIndexAtTime(cues: readonly SrtCue[], time: number): number | null {
  if (cues.length === 0 || !Number.isFinite(time)) return null;
  let low = 0;
  let high = cues.length - 1;
  let found = 0;
  while (low <= high) {
    const middle = (low + high) >> 1;
    const start = srtTimeToSeconds(cues[middle].start);
    if (start === null) return null;
    if (start <= time) {
      found = middle;
      low = middle + 1;
    } else {
      high = middle - 1;
    }
  }
  return cues[found].index;
}

/** 展示用短时间格式：00:00:11,689 → 00:11.689（小时非零时保留小时）。 */
export function shortTime(value: string): string {
  const match = value.match(/^(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})$/);
  if (!match) return value;
  const hours = parseInt(match[1], 10);
  const base = `${match[2]}:${match[3]}.${match[4].padEnd(3, '0')}`;
  return hours > 0 ? `${hours}:${base}` : base;
}