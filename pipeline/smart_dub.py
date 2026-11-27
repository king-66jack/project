"""Smart subtitle dubbing: C (conservative rewrite) -> A (retime SRT) -> B (<=1.1x).

Never hard-stretch >1.1x. Keeps voice identity fixed via a cached speaker.
Outputs: dubbed WAV + a retimed SRT that matches the generated audio.

Usage:
  python pipeline/smart_dub.py --srt resource/subtitle/lecture18_full.srt --bilingual \
      --limit 20 --output resource/audio/lecture18_full_dub.wav \
      --output-srt resource/subtitle/lecture18_full_dub.srt
"""

import argparse
import json
import logging
import os
import re
import sys

for name in ("numba", "librosa", "modelscope", "urllib3", "requests", "httpx"):
    logging.getLogger(name).setLevel(logging.WARNING)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COSYVOICE_DIR = os.path.join(ROOT, "server", "tts", "CosyVoice")
VOICE_DIR = os.path.join(ROOT, "server", "tts", "voice_odette")
sys.path.insert(0, COSYVOICE_DIR)
sys.path.insert(0, os.path.join(COSYVOICE_DIR, "third_party", "Matcha-TTS"))

import numpy as np
import torch
import torchaudio

from cosyvoice.cli.cosyvoice import AutoModel

TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)
# Chinese rewrite rules: remove redundant echoes and filler patterns.
REWRITE_RULES = [
    (r"你想什么时候开始就什么时候开始", "你想开始就开始"),
    (r"(.{2,4})什么时候开始就什么时候开始", r"\1开始就开始"),
    (r"然后然后", "然后"),
    (r"就是就是", "就是"),
]


def parse_srt(path, bilingual=False):
    """Return list of dicts: index, start, end, text."""
    with open(path, "r", encoding="utf-8-sig") as f:
        content = f.read()
    items = []
    for block in re.split(r"\r?\n\r?\n", content.strip()):
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        m = TIME_RE.search(lines[1])
        if not m:
            continue
        g = m.groups()
        start = int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3]) / 1000
        end = int(g[4]) * 3600 + int(g[5]) * 60 + int(g[6]) + int(g[7]) / 1000
        text = lines[-1].strip() if bilingual and len(lines) >= 4 else "".join(lines[2:]).strip()
        if text:
            items.append({"start": start, "end": end, "text": text})
    return items


def to_mono(audio):
    a = audio.detach().cpu().float()
    if a.dim() == 2:
        a = a.mean(dim=0) if a.shape[0] < a.shape[1] else a.mean(dim=1)
    return a.flatten()


def trim_silence(audio, sr, ratio=0.02, keep_ms=30, tail_ms=80):
    arr = audio.numpy()
    peak = float(np.abs(arr).max())
    if peak <= 1e-8:
        return audio
    idx = np.flatnonzero(np.abs(arr) > peak * ratio)
    if len(idx) == 0:
        return audio
    start = max(0, int(idx[0]) - int(sr * keep_ms / 1000))
    stop = min(len(arr), int(idx[-1]) + int(sr * tail_ms / 1000))
    return audio[start:stop]


def collapse_long_silences(audio, sr, ratio=0.02, max_ms=400, keep_ms=150):
    arr = audio.numpy()
    peak = float(np.abs(arr).max())
    if peak <= 1e-8:
        return audio
    silent = np.abs(arr) <= peak * ratio
    padded = np.concatenate(([False], silent, [False]))
    changes = np.diff(padded.astype(np.int8))
    starts = np.where(changes == 1)[0]
    ends = np.where(changes == -1)[0]
    max_len = int(sr * max_ms / 1000)
    keep = int(sr * keep_ms / 1000)
    pieces, prev = [], 0
    for s, e in zip(starts, ends):
        if e - s > max_len:
            pieces.append(arr[prev:s])
            pieces.append(arr[e - keep:e])
            prev = e
    pieces.append(arr[prev:])
    return torch.tensor(np.concatenate(pieces), dtype=torch.float32)


def conservative_rewrite(text):
    """Conservative: only drop clear redundancies; return text (possibly unchanged)."""
    out = text
    for pat, repl in REWRITE_RULES:
        new = re.sub(pat, repl, out)
        if new != out:
            out = new
    return out if out else text


def synthesize(model, text, spk_id, sr):
    chunks = []
    for r in model.inference_zero_shot(text, "", "", zero_shot_spk_id=spk_id, stream=False):
        chunks.append(to_mono(r["tts_speech"]))
    raw = torch.cat(chunks)
    return collapse_long_silences(trim_silence(raw, sr), sr), raw


def fmt_ts(t):
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    ms = int(round((t - int(t)) * 1000))
    if ms == 1000:
        s += 1
        ms = 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--srt", required=True)
    ap.add_argument("--bilingual", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--output", required=True)
    ap.add_argument("--output-srt", default=None, help="retimed SRT to write")
    ap.add_argument("--model-dir", default=os.path.join(ROOT, "models", "Fun-CosyVoice3-0.5B-2512"))
    ap.add_argument("--work-dir", default=os.path.join(ROOT, "workspace", "smart_work"))
    ap.add_argument("--max-ratio", type=float, default=1.1, help="never stretch beyond this")
    ap.add_argument("--tail-pad", type=float, default=0.12, help="silence after speech before slot end")
    args = ap.parse_args()

    os.makedirs(args.work_dir, exist_ok=True)
    items = parse_srt(args.srt, args.bilingual)
    if args.limit > 0:
        items = items[: args.limit]
    total = len(items)
    print(f"Loaded {total} lines", flush=True)

    prompt_wav = os.path.join(VOICE_DIR, "prompt.wav")
    with open(os.path.join(VOICE_DIR, "prompt.lab"), "r", encoding="utf-8-sig") as f:
        prompt_text = "You are a helpful assistant.<|endofprompt|>" + f.read().strip()

    model = AutoModel(model_dir=args.model_dir)
    sr = model.sample_rate
    SPK = "odette"
    model.add_zero_shot_spk(prompt_text, prompt_wav, SPK)
    model.save_spkinfo()
    print(f"Model ready sr={sr}, voice={SPK}", flush=True)

    clips_dir = os.path.join(args.work_dir, "clips")
    os.makedirs(clips_dir, exist_ok=True)
    decisions = []
    audio_out = []
    retimed = []

    for idx, item in enumerate(items):
        start, end, text = item["start"], item["end"], item["text"]
        slot = end - start
        slot_samples = max(1, int(slot * sr))

        clip, raw = synthesize(model, text, SPK, sr)
        used_text = text
        method = "as-is"

        # C: conservative rewrite when natural speech overflows the slot
        if clip.numel() > slot_samples:
            rewritten = conservative_rewrite(text)
            if rewritten != text:
                new_clip, new_raw = synthesize(model, rewritten, SPK, sr)
                if new_clip.numel() <= slot_samples:
                    clip, raw, used_text, method = new_clip, new_raw, rewritten, "rewrite"

        ratio = clip.numel() / max(slot_samples, 1)
        tail = int(args.tail_pad * sr)
        # C-short: if speech is much shorter than the slot, shrink the slot in the
        # new SRT so no big unnatural silence is baked in.
        if ratio < 0.6:
            method = "shorten"
            target = clip.numel() + tail
        elif ratio > args.max_ratio:
            # A: keep natural duration, extend slot in new SRT (never hard-stretch)
            method = "retime"
            target = clip.numel() + tail
        else:
            method = "as-is" if method == "as-is" else method
            target = slot_samples

        # place speech at the beginning of the slot, fill the rest with silence
        fitted = torch.zeros(target, dtype=torch.float32)
        n = min(clip.numel(), target)
        fitted[:n] = clip[:n]

        clip_path = os.path.join(clips_dir, f"{idx:06d}.wav")
        torchaudio.save(clip_path, fitted.unsqueeze(0), sr)
        audio_out.append((start, fitted, method, clip_path))

        decisions.append({
            "line": idx + 1,
            "original": text,
            "used": used_text,
            "slot": round(slot, 2),
            "natural": round(raw.numel() / sr, 2),
            "ratio": round(ratio, 3),
            "method": method,
        })

        if method in ("retime", "shorten"):
            new_start = start
            new_end = start + fitted.numel() / sr
        else:
            new_start, new_end = start, end
        retimed.append({"start": new_start, "end": new_end, "text": used_text})

        if (idx + 1) % 50 == 0 or idx + 1 == total:
            print(f"[{idx + 1}/{total}]", flush=True)

    # Resolve overlaps in retimed SRT by pushing later lines forward if needed
    for i in range(1, len(retimed)):
        if retimed[i]["start"] < retimed[i - 1]["end"]:
            retimed[i]["start"] = retimed[i - 1]["end"]

    # Build final audio on the (possibly retimed) timeline
    final_len = int(max(r["end"] for r in retimed) * sr) + sr
    output = torch.zeros(final_len, dtype=torch.float32)
    for (old_start, audio, method, clip_path), r in zip(audio_out, retimed):
        pos = int(r["start"] * sr)
        if method in ("retime", "shorten"):
            a, _ = torchaudio.load(clip_path)
            audio = a[0]
        stop = min(pos + audio.numel(), output.numel())
        output[pos:stop] = audio[: stop - pos]

    torchaudio.save(args.output, output.unsqueeze(0), sr)

    if args.output_srt:
        with open(args.output_srt, "w", encoding="utf-8") as f:
            for i, r in enumerate(retimed, 1):
                f.write(f"{i}\n{fmt_ts(r['start'])} --> {fmt_ts(r['end'])}\n{r['text']}\n\n")

    with open(os.path.join(args.work_dir, "decisions.json"), "w", encoding="utf-8") as f:
        json.dump(decisions, f, ensure_ascii=False, indent=2)

    from collections import Counter
    print(f"Saved {args.output} ({output.numel()/sr:.1f}s)", flush=True)
    if args.output_srt:
        print(f"Saved SRT {args.output_srt}", flush=True)
    print("Methods:", dict(Counter(d["method"] for d in decisions)), flush=True)
    print(f"Rewrites: {sum(1 for d in decisions if d['method']=='rewrite')}", flush=True)


if __name__ == "__main__":
    main()
