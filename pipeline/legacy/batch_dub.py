"""Batch subtitle dubbing for long videos (tens of thousands of lines).

Fixed voice: one cleaned reference audio for the whole film.
No per-line reference selection, no per-line parameter tuning.

Usage:
  python pipeline/batch_dub.py --srt input.srt --output out.wav
  python pipeline/batch_dub.py --srt input.srt --output out.wav --resume
"""

import argparse
import json
import logging
import os
import re
import sys

for name in ("numba", "librosa", "modelscope", "urllib3", "requests", "httpx"):
    logging.getLogger(name).setLevel(logging.WARNING)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
COSYVOICE_DIR = os.path.join(ROOT, "server", "tts", "CosyVoice")
VOICE_DIR = os.path.join(ROOT, "server", "tts", "voice_odette")
sys.path.insert(0, COSYVOICE_DIR)
sys.path.insert(0, os.path.join(COSYVOICE_DIR, "third_party", "Matcha-TTS"))

import librosa
import numpy as np
import torch
import torchaudio

from cosyvoice.cli.cosyvoice import AutoModel

TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)


def parse_srt(path, bilingual=False):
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
        if bilingual and len(lines) >= 4:
            # bilingual block: index / time / one-or-more English lines / Chinese
            # Chinese translation is always the last line.
            text = lines[-1].strip()
        else:
            text = "".join(lines[2:]).strip()
        if text:
            items.append((start, end, text))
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


def fit_slot(audio, target, sr):
    """Place audio into a fixed subtitle slot. Returns (audio, action, ratio)."""
    cur = audio.numel()
    if cur <= target:
        return (
            torch.cat([audio, torch.zeros(target - cur, dtype=torch.float32)]),
            "pad",
            cur / max(target, 1),
        )
    rate = cur / target
    y = np.asarray(audio.numpy(), dtype=np.float32)
    stretched = librosa.effects.time_stretch(y, rate=rate)
    if len(stretched) > target:
        stretched = stretched[:target]
    elif len(stretched) < target:
        stretched = np.pad(stretched, (0, target - len(stretched)))
    return torch.tensor(stretched, dtype=torch.float32), "stretch", rate


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--srt", required=True)
    ap.add_argument("--output", default=os.path.join(ROOT, "server", "tts", "output.wav"))
    ap.add_argument("--model-dir", default=os.path.join(ROOT, "models", "Fun-CosyVoice3-0.5B-2512"))
    ap.add_argument("--work-dir", default=os.path.join(ROOT, "server", "tts", "batch_work"))
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--bilingual", action="store_true", help="SRT has English line + Chinese translation; dub Chinese only")
    ap.add_argument("--limit", type=int, default=0, help="process only the first N lines (0 = all)")
    args = ap.parse_args()

    clips_dir = os.path.join(args.work_dir, "clips")
    os.makedirs(clips_dir, exist_ok=True)
    meta_path = os.path.join(args.work_dir, "meta.json")
    report_path = os.path.join(args.work_dir, "alignment_report.json")

    items = parse_srt(args.srt, bilingual=args.bilingual)
    if args.limit > 0:
        items = items[: args.limit]
    total = len(items)
    print(f"Loaded {total} subtitle lines", flush=True)

    prompt_wav = os.path.join(VOICE_DIR, "prompt.wav")
    with open(os.path.join(VOICE_DIR, "prompt.lab"), "r", encoding="utf-8-sig") as f:
        prompt_text = "You are a helpful assistant.<|endofprompt|>" + f.read().strip()

    meta = []
    if args.resume and os.path.exists(meta_path):
        with open(meta_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        print(f"Resuming from line {len(meta)}", flush=True)

    model = AutoModel(model_dir=args.model_dir)
    sr = model.sample_rate
    print(f"Model ready, sample_rate={sr}", flush=True)

    # Register the voice ONCE. Every line then reuses the same cached embedding,
    # so the speaker identity is identical across the whole film.
    SPK_ID = "odette"
    model.add_zero_shot_spk(prompt_text, prompt_wav, SPK_ID)
    model.save_spkinfo()
    print(f"Voice registered and cached: {SPK_ID}", flush=True)

    extreme = []
    for idx in range(len(meta), total):
        start, end, text = items[idx]
        slot_samples = max(1, int((end - start) * sr))
        chunks = []
        for result in model.inference_zero_shot(
            text, "", "", zero_shot_spk_id=SPK_ID, stream=False
        ):
            chunks.append(to_mono(result["tts_speech"]))
        raw = torch.cat(chunks)
        clip = collapse_long_silences(trim_silence(raw, sr), sr)
        fitted, action, ratio = fit_slot(clip, slot_samples, sr)
        clip_path = os.path.join(clips_dir, f"{idx:06d}.wav")
        torchaudio.save(clip_path, fitted.unsqueeze(0), sr)
        meta.append({
            "start": start,
            "end": end,
            "text": text,
            "clip": os.path.basename(clip_path),
            "slot": round(end - start, 2),
            "synth": round(clip.numel() / sr, 2),
            "action": action,
            "ratio": round(ratio, 3),
        })
        if action == "stretch" and ratio > 1.35:
            extreme.append({"line": idx + 1, "text": text,
                            "slot": round(end - start, 2),
                            "synth": round(clip.numel() / sr, 2),
                            "ratio": round(ratio, 3)})
        if (idx + 1) % 100 == 0 or idx + 1 == total:
            print(f"[{idx + 1}/{total}] saved", flush=True)
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False)

    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False)
    with open(report_path, "w", encoding="utf-8") as f:
        json.dump({"total": total, "extreme_lines": extreme}, f, ensure_ascii=False, indent=2)

    final_len = max(int(items[-1][1] * sr) + sr, 1)
    output = torch.zeros(final_len, dtype=torch.float32)
    for c in meta:
        audio, _ = torchaudio.load(os.path.join(clips_dir, c["clip"]))
        pos = int(c["start"] * sr)
        a = audio[0]
        stop = min(pos + a.numel(), output.numel())
        output[pos:stop] = a[:stop - pos]
    torchaudio.save(args.output, output.unsqueeze(0), sr)
    print(f"Saved {args.output} ({output.numel() / sr:.1f}s)", flush=True)
    print(f"Extreme alignment lines: {len(extreme)} (see alignment_report.json)", flush=True)


if __name__ == "__main__":
    main()
