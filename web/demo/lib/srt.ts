export interface DemoCue {
  readonly index: number;
  readonly start: string;
  readonly end: string;
  readonly lines: readonly string[];
}

const TIMING = /(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})\s*-->\s*(\d{1,2}:\d{2}:\d{2}[,.]\d{1,3})/;

export function parseDemoSrt(text: string): DemoCue[] {
  const normalized = text.replace(/\r\n?/g, '\n').replace(/^\uFEFF/, '');
  const cues: DemoCue[] = [];
  for (const block of normalized.split(/\n{2,}/)) {
    const lines = block.split('\n').map((line) => line.trim()).filter(Boolean);
    const timingIndex = lines.findIndex((line) => TIMING.test(line));
    if (timingIndex < 0) continue;
    const match = lines[timingIndex].match(TIMING);
    if (!match) continue;
    const index = timingIndex > 0 && /^\d+$/.test(lines[0])
      ? Number.parseInt(lines[0], 10)
      : cues.length + 1;
    cues.push({
      index,
      start: match[1],
      end: match[2],
      lines: lines.slice(timingIndex + 1),
    });
  }
  return cues;
}

export function demoSrtTimeToSeconds(value: string): number | null {
  const match = value.match(/^(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})$/);
  if (!match) return null;
  const hours = Number.parseInt(match[1], 10);
  const minutes = Number.parseInt(match[2], 10);
  const seconds = Number.parseInt(match[3], 10);
  const milliseconds = Number.parseInt(match[4].padEnd(3, '0'), 10);
  if (minutes > 59 || seconds > 59) return null;
  return hours * 3600 + minutes * 60 + seconds + milliseconds / 1000;
}

export function findDemoCueAtTime(cues: readonly DemoCue[], time: number): number | null {
  if (cues.length === 0 || !Number.isFinite(time)) return null;
  let low = 0;
  let high = cues.length - 1;
  let found = 0;
  while (low <= high) {
    const middle = (low + high) >> 1;
    const start = demoSrtTimeToSeconds(cues[middle].start);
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

export function shortDemoTime(value: string): string {
  const match = value.match(/^(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})$/);
  if (!match) return value;
  const hours = Number.parseInt(match[1], 10);
  const base = `${match[2]}:${match[3]}.${match[4].padEnd(3, '0')}`;
  return hours > 0 ? `${hours}:${base}` : base;
}
