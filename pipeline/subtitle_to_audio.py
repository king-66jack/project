"""Batch subtitle -> speech with Fun-CosyVoice3.

Usage examples:
  # SRT aligned to video timeline (for dubbing)
  python pipeline/subtitle_to_audio.py --srt input.srt --mode align --output out.wav

  # Simple concatenation with a pause between lines
  python pipeline/subtitle_to_audio.py --srt input.srt --mode concat --pause 0.3 --output out.wav

  # Plain text, one sentence per line
  python pipeline/subtitle_to_audio.py --txt lines.txt --mode concat --output out.wav
"""

import argparse
import logging
import os
import re
import sys

# librosa/numba emit verbose JIT debug logs during time_stretch; keep output clean.
logging.getLogger("numba").setLevel(logging.WARNING)
logging.getLogger("librosa").setLevel(logging.WARNING)
logging.getLogger("modelscope").setLevel(logging.WARNING)
logging.getLogger("urllib3").setLevel(logging.WARNING)
logging.getLogger("requests").setLevel(logging.WARNING)
logging.getLogger("httpx").setLevel(logging.WARNING)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COSYVOICE_DIR = os.path.join(ROOT, "server", "tts", "CosyVoice")
ODETTE_VOICE_DIR = os.path.join(ROOT, "server", "tts", "voice_odette")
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


def parse_timestamp(h, m, s, ms):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def parse_srt(path):
    """Return list of (start_sec, end_sec, text)."""
    with open(path, "r", encoding="utf-8-sig") as f:
        content = f.read()
    blocks = re.split(r"\r?\n\r?\n", content.strip())
    items = []
    for block in blocks:
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        m = TIME_RE.search(lines[1])
        if not m:
            continue
        start = parse_timestamp(*m.groups()[:4])
        end = parse_timestamp(*m.groups()[4:])
        text = "".join(lines[2:]).strip()
        if text:
            items.append((start, end, text))
    return items


def parse_txt(path):
    with open(path, "r", encoding="utf-8-sig") as f:
        lines = [ln.strip() for ln in f if ln.strip()]
    return lines


def to_mono(audio):
    """Normalize model output to a 1-D float tensor."""
    if isinstance(audio, torch.Tensor):
        a = audio.detach().cpu().float()
    else:
        a = torch.tensor(audio, dtype=torch.float32)
    if a.dim() == 2:
        a = a.mean(dim=0) if a.shape[0] < a.shape[1] else a.mean(dim=1)
    return a.flatten()


def collapse_long_silences(audio, sr, threshold_ratio=0.02, max_silence_ms=400, keep_ms=150):
    """Shorten unnatural long pauses *inside* one clip, keeping the voice continuous."""
    arr = audio.numpy()
    peak = float(np.abs(arr).max())
    if peak <= 1e-8:
        return audio
    thr = peak * threshold_ratio
    silent = np.abs(arr) <= thr
    padded = np.concatenate(([False], silent, [False]))
    changes = np.diff(padded.astype(np.int8))
    starts = np.where(changes == 1)[0]
    ends = np.where(changes == -1)[0]
    max_len = int(sr * max_silence_ms / 1000)
    keep_len = int(sr * keep_ms / 1000)
    pieces = []
    prev = 0
    for s, e in zip(starts, ends):
        if e - s > max_len:
            pieces.append(arr[prev:s])
            pieces.append(arr[e - keep_len:e])
            prev = e
    pieces.append(arr[prev:])
    out = np.concatenate(pieces)
    return torch.tensor(out, dtype=torch.float32)


def trim_silence(audio, sr, threshold_ratio=0.02, keep_ms=30, tail_ms=80):
    """Cut the long leading/trailing silence that CosyVoice tends to emit."""
    arr = audio.numpy()
    peak = float(np.abs(arr).max())
    if peak <= 1e-8:
        return audio
    idx = np.flatnonzero(np.abs(arr) > peak * threshold_ratio)
    if len(idx) == 0:
        return audio
    start = max(0, int(idx[0]) - int(sr * keep_ms / 1000))
    stop = min(len(arr), int(idx[-1]) + int(sr * tail_ms / 1000))
    return audio[start:stop]


def fit_duration(audio, target_samples, sr, mode):
    """Fit a synthesized clip exactly into its subtitle slot.

    mode='stretch': time-stretch (keeps pitch) when the clip is too long,
                    pad with silence when it is too short.
    mode='pad':     truncate when too long, pad when too short (no distortion).
    mode='off':     place verbatim; may overlap the next subtitle.
    """
    cur = audio.numel()
    if mode == "off" or cur == target_samples:
        return audio
    if cur < target_samples:
        return torch.cat([audio, torch.zeros(target_samples - cur, dtype=torch.float32)])
    if mode == "pad":
        return audio[:target_samples]
    rate = cur / target_samples
    if rate > 1.8:
        print(f"  WARNING: stretching speech by {rate:.2f}x may sound unnatural", flush=True)
    try:
        y = librosa.effects.time_stretch(audio.numpy(), rate=rate)
        if len(y) > target_samples:
            y = y[:target_samples]
        elif len(y) < target_samples:
            y = np.pad(y, (0, target_samples - len(y)))
        return torch.tensor(y, dtype=torch.float32)
    except Exception as e:
        print(f"  WARNING: time_stretch failed ({e}); truncating instead", flush=True)
        return audio[:target_samples]


def main():
    ap = argparse.ArgumentParser()
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--srt", help="input SRT subtitle file")
    src.add_argument("--txt", help="plain text file, one sentence per line")
    ap.add_argument(
        "--model-dir",
        default=os.path.join(ROOT, "models", "Fun-CosyVoice3-0.5B-2512"),
    )
    ap.add_argument(
        "--voice",
        choices=["odette", "default"],
        default="odette",
        help="odette = cloned game voice (default); default = built-in demo voice",
    )
    ap.add_argument(
        "--prompt-wav",
        default=None,
        help="custom reference wav (with a matching .lab file); overrides --voice",
    )
    ap.add_argument(
        "--instruct",
        default="You are a helpful assistant. 请用自然清晰的语气说。<|endofprompt|>",
        help="voice direction for CosyVoice3; use Chinese for Chinese dialects, e.g. 请用广东话说",
    )
    ap.add_argument("--mode", choices=["align", "concat"], default="align")
    ap.add_argument(
        "--align-mode",
        choices=["stretch", "pad", "off"],
        default="stretch",
        help="fit audio to subtitle slot: stretch (default), pad/truncate, or off",
    )
    ap.add_argument("--pause", type=float, default=0.3, help="silence between lines in concat mode")
    ap.add_argument("--output", default="tts_output.wav")
    args = ap.parse_args()

    sr_expected = None
    if args.srt:
        items = parse_srt(args.srt)
        texts = [t for _, _, t in items]
    else:
        items = None
        texts = parse_txt(args.txt)
    print(f"Loaded {len(texts)} lines", flush=True)
    if not texts:
        raise SystemExit("No subtitle lines found")

    # Resolve reference audio + its transcript for voice cloning.
    if args.prompt_wav:
        prompt_wav = args.prompt_wav
        lab = prompt_wav[:-4] + ".lab"
        if os.path.exists(lab):
            with open(lab, "r", encoding="utf-8-sig") as f:
                prompt_text = "You are a helpful assistant.<|endofprompt|>" + f.read().strip()
        else:
            prompt_text = None
    elif args.voice == "odette":
        prompt_wav = os.path.join(ODETTE_VOICE_DIR, "prompt.wav")
        with open(os.path.join(ODETTE_VOICE_DIR, "prompt.lab"), "r", encoding="utf-8-sig") as f:
            prompt_text = "You are a helpful assistant.<|endofprompt|>" + f.read().strip()
    else:
        prompt_wav = os.path.join(COSYVOICE_DIR, "asset", "zero_shot_prompt.wav")
        prompt_text = None
    use_zero_shot = prompt_text is not None
    print(f"Voice mode: {'zero-shot clone' if use_zero_shot else 'instruct'} -> {prompt_wav}", flush=True)

    print(f"Loading model from {args.model_dir} ...", flush=True)
    model = AutoModel(model_dir=args.model_dir)
    sr = model.sample_rate
    print(f"Model ready, sample_rate={sr}", flush=True)

    audios = []
    for idx, text in enumerate(texts, 1):
        print(f"[{idx}/{len(texts)}] {text[:40]}", flush=True)
        chunks = []
        if use_zero_shot:
            gen = model.inference_zero_shot(text, prompt_text, prompt_wav, stream=False)
        else:
            gen = model.inference_instruct2(text, args.instruct, prompt_wav, stream=False)
        for result in gen:
            chunks.append(to_mono(result["tts_speech"]))
        if not chunks:
            raise RuntimeError(f"No audio produced for line {idx}")
        raw = torch.cat(chunks)
        trimmed = trim_silence(raw, sr)
        collapsed = collapse_long_silences(trimmed, sr)
        print(
            f"  raw {raw.numel() / sr:.2f}s -> trimmed {trimmed.numel() / sr:.2f}s"
            f" -> unpaused {collapsed.numel() / sr:.2f}s",
            flush=True,
        )
        audios.append(collapsed)

    if args.mode == "concat":
        pieces = []
        silence = torch.zeros(int(args.pause * sr), dtype=torch.float32)
        for i, a in enumerate(audios):
            if i:
                pieces.append(silence)
            pieces.append(a)
        output = torch.cat(pieces)
    else:
        total = int(items[-1][1] * sr) + sr
        output = torch.zeros(total, dtype=torch.float32)
        for (start, stop, _), a in zip(items, audios):
            pos = int(start * sr)
            target = max(1, int((stop - start) * sr))
            a_fit = fit_duration(a, target, sr, args.align_mode)
            action = "pad" if a.numel() < target else ("stretch" if a.numel() > target else "exact")
            print(
                f"  slot {stop - start:.2f}s / synth {a.numel() / sr:.2f}s"
                f" -> {a_fit.numel() / sr:.2f}s [{action}]",
                flush=True,
            )
            finish = pos + target
            if finish > output.numel():
                output = torch.cat([output, torch.zeros(finish - output.numel())])
            output[pos:finish] = a_fit

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    torchaudio.save(args.output, output.unsqueeze(0), sr)
    print(f"Saved {args.output} ({output.numel() / sr:.1f}s)", flush=True)


if __name__ == "__main__":
    main()
