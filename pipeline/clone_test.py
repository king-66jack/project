"""One-shot voice-cloning test with CosyVoice3.

Example:
  python pipeline/clone_test.py --wav "C:/Users/18390/Downloads/奥黛塔/vo_QCCZWQ001_1_odette_12.wav"
"""

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
COSYVOICE_DIR = os.path.join(ROOT, "server", "tts", "CosyVoice")
sys.path.insert(0, COSYVOICE_DIR)
sys.path.insert(0, os.path.join(COSYVOICE_DIR, "third_party", "Matcha-TTS"))

import torchaudio
from cosyvoice.cli.cosyvoice import AutoModel

DEFAULT_WAV = os.path.join(
    os.environ["USERPROFILE"], "Downloads", "奥黛塔", "奥黛塔", "vo_QCCZWQ001_1_odette_12.wav"
)
DEFAULT_TEXT = "你好，我是奥黛塔。这是一段声音克隆测试，希望听起来自然清晰。"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--wav", default=DEFAULT_WAV, help="reference audio (prompt wav)")
    ap.add_argument("--text", default=DEFAULT_TEXT, help="text to synthesize")
    ap.add_argument("--output", default=os.path.join(ROOT, "server", "tts", "clone_test_output.wav"))
    args = ap.parse_args()

    lab = args.wav[:-4] + ".lab"
    if not os.path.exists(lab):
        raise SystemExit(f"Missing .lab text file: {lab}")
    with open(lab, "r", encoding="utf-8-sig") as f:
        prompt_text = "You are a helpful assistant.<|endofprompt|>" + f.read().strip()
    print("Reference text:", prompt_text, flush=True)

    model = AutoModel(model_dir=os.path.join(ROOT, "models", "Fun-CosyVoice3-0.5B-2512"))
    print("Model ready, sample_rate =", model.sample_rate, flush=True)

    for i, result in enumerate(
        model.inference_zero_shot(args.text, prompt_text, args.wav, stream=False)
    ):
        torchaudio.save(args.output, result["tts_speech"], model.sample_rate)
        print(f"Saved {args.output} (chunk {i})", flush=True)


if __name__ == "__main__":
    main()
