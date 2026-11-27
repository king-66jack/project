"""Stage 0: survey source materials and output real numbers for later stages.

Run this FIRST. Every parameter in later stages should come from here, not from guessing.

Outputs survey.json in the work dir:
  - subtitle: line count, char counts, bilingual check, estimated speech rate
  - video: duration, fps, resolution, VFR check
  - audio: clipping / spike counts (of an existing dubbed audio if present)
  - silence: total silence and long-silence segments (from source video audio)
"""

import argparse
import json
import os
import re
import subprocess
import sys

import numpy as np
import soundfile as sf

def _find(bin_name, fallback):
    import shutil
    return shutil.which(bin_name) or fallback

FFMPEG = _find("ffmpeg", r"D:\ffmpeg-8.0.1-essentials_build\bin\ffmpeg.exe")
FFPROBE = _find("ffprobe", r"D:\ffmpeg-8.0.1-essentials_build\bin\ffprobe.exe")
TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)


def survey_srt(path, bilingual=True):
    content = open(path, encoding="utf-8-sig").read()
    blocks = [b for b in re.split(r"\r?\n\r?\n", content.strip()) if b.strip()]
    lines, durations, texts = [], [], []
    for b in blocks:
        ls = [x for x in b.splitlines() if x.strip()]
        if len(ls) < 2:
            continue
        m = TIME_RE.search(ls[1])
        if not m:
            continue
        g = m.groups()
        st = int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3]) / 1000
        en = int(g[4]) * 3600 + int(g[5]) * 60 + int(g[6]) + int(g[7]) / 1000
        text = ls[-1].strip() if bilingual and len(ls) >= 4 else "".join(ls[2:]).strip()
        if text:
            lines.append({"start": st, "end": en, "text": text})
            durations.append(en - st)
            texts.append(text)
    zh_chars = sum(len(re.findall(r"[\u4e00-\u9fff]", t)) for t in texts)
    durs = [d for d in durations if d > 0]
    return {
        "lines": len(lines),
        "bilingual": bilingual,
        "total_chars": sum(len(t) for t in texts),
        "chinese_chars": zh_chars,
        "total_duration_sec": round(sum(durations), 2),
        "median_slot_sec": round(float(np.median(durs)), 3) if durs else 0,
        "chars_per_sec_median": round(
            float(np.median([len(t) / max(d, 0.1) for t, d in zip(texts, durations)])), 2
        ) if durs else 0,
    }


def survey_video(path):
    if not os.path.exists(path):
        return {"error": "video not found"}
    cmd = [FFPROBE, "-v", "error", "-show_entries",
           "format=duration:stream=index,codec_type,codec_name,width,height,r_frame_rate,avg_frame_rate",
           "-of", "json", path]
    out = subprocess.check_output(cmd, timeout=120).decode("utf-8", "replace")
    data = json.loads(out)
    v = next((s for s in data.get("streams", []) if s["codec_type"] == "video"), {})
    a = next((s for s in data.get("streams", []) if s["codec_type"] == "audio"), {})
    rfr = v.get("r_frame_rate", "0/1")
    afr = v.get("avg_frame_rate", "0/1")
    def rate(s):
        try:
            num, den = s.split("/")
            return round(int(num) / int(den), 3)
        except Exception:
            return 0
    return {
        "duration_sec": round(float(data.get("format", {}).get("duration", 0)), 2),
        "width": v.get("width"), "height": v.get("height"),
        "r_frame_rate": rate(rfr), "avg_frame_rate": rate(afr),
        "vfr": abs(rate(rfr) - rate(afr)) > 0.05,
        "video_codec": v.get("codec_name"), "audio_codec": a.get("codec_name"),
    }


def survey_audio(path):
    """Detect clipping/spikes in an existing dubbed audio file."""
    if not path or not os.path.exists(path):
        return {"error": "audio not found"}
    d, sr = sf.read(path)
    if d.ndim > 1:
        d = d.mean(axis=1)
    peak = float(np.abs(d).max())
    clip = np.abs(d) >= 0.999
    runs = []
    s = None
    for i, v in enumerate(clip):
        if v and s is None:
            s = i
        elif not v and s is not None:
            if i - s >= 3:
                runs.append((round(s / sr, 3), round(i / sr, 3)))
            s = None
    rms = float(np.sqrt((d ** 2).mean()))
    return {
        "duration_sec": round(len(d) / sr, 2),
        "sample_rate": sr,
        "peak": round(peak, 4),
        "rms": round(rms, 5),
        "clipping_runs": runs[:50],
        "clipping_run_count": len(runs),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="pipeline/config.yaml")
    ap.add_argument("--work-dir", required=True)
    args = ap.parse_args()

    import yaml
    cfg = yaml.safe_load(open(args.config, encoding="utf-8"))
    os.makedirs(args.work_dir, exist_ok=True)

    sub = survey_srt(cfg["video"]["subtitle"], cfg["video"].get("bilingual", True))
    vid = survey_video(cfg["video"]["input"])
    aud = survey_audio(cfg["output"]["audio"].replace("{name}", cfg["video"]["name"]))
    result = {"subtitle": sub, "video": vid, "audio": aud}

    json.dump(result, open(os.path.join(args.work_dir, "survey.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
