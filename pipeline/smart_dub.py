"""Smart subtitle dubbing（历史入口，非生产；仅转发到唯一生产入口）。

C/A/B 塞槽、超槽回退与 `retimed-to-源槽` 已按 2026-11-28 修订冻结废弃
（SPEC §6 / DESIGN §5：音频为主、视频压缩）。唯一生产入口是
``pipeline/subtitle_to_audio.py``（Stage1 完整单元自然合成）。

本脚本不再包含任何 C/A/B 实现，只把旧命令参数翻译成新入口参数并转发，
避免仓库里出现第二套配音策略；模型加载/卸载由被转发的入口统一负责。

Usage（旧命令仍然可用，语义已变为自然合成）:
  python pipeline/smart_dub.py --srt resource/subtitle/lecture18_full.srt --bilingual \
      --output resource/audio/lecture18_full_dub.wav \
      --output-srt resource/subtitle/lecture18_full_dub.srt
"""

import argparse
import os
import sys

PIPELINE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(PIPELINE_DIR)
sys.path.insert(0, PIPELINE_DIR)

from subtitle_to_audio import main as tts_main  # noqa: E402  （唯一生产入口）


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        description="历史入口：转发到 pipeline/subtitle_to_audio.py 的完整单元自然合成（非生产）")
    ap.add_argument("--srt", required=True)
    ap.add_argument("--bilingual", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="已废弃：生产入口不按条数截断")
    ap.add_argument("--output", required=True)
    ap.add_argument("--output-srt", default=None, help="映射为新入口 --natural-srt")
    ap.add_argument("--model-dir", default=None)
    ap.add_argument("--work-dir", default=None, help="已废弃：产物路径由 --output 派生")
    ap.add_argument("--config", default=None)
    ap.add_argument("--max-ratio", type=float, default=None, help="已废弃：不再做时间拉伸")
    args, _unknown = ap.parse_known_args(argv)

    print("WARNING: smart_dub 已废弃（C/A/B 塞槽已移除），转发到 subtitle_to_audio 自然合成入口",
          file=sys.stderr, flush=True)
    if args.limit:
        print("WARNING: --limit 已废弃，完整单元全部自然合成（不截断）", file=sys.stderr, flush=True)
    if args.max_ratio is not None:
        print("WARNING: --max-ratio 已废弃，自然合成不做时间拉伸", file=sys.stderr, flush=True)

    forwarded = ["--srt", args.srt, "--output", args.output]
    if args.bilingual:
        forwarded.append("--bilingual")
    if args.output_srt:
        forwarded += ["--natural-srt", args.output_srt]
    if args.model_dir:
        forwarded += ["--model-dir", args.model_dir]
    if args.config:
        forwarded += ["--config", args.config]
    return tts_main(forwarded)


if __name__ == "__main__":
    sys.exit(main())