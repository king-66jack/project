"""M2 预览 SRT（一次性验证脚本，仅验证用，正式渲染器在 M5）。

gap-aware 合并 + 复用旧 group_words_into_subtitles / write_srt：
  - 可映射词：显示文本 = transcription[asr_span 切片] + punct_after
    （标点、大小写、撇号、连字符由切片天然恢复，间隙标点取 punct_after）
  - fallback 词：显示回退对齐器文本（R5）
  - 词级时间戳与分组逻辑完全复用现有 Stage 4 实现，不重新发明

产物: resource/subtitle/<video>.preview.srt（不覆盖旧版 <video>.srt）
结束前对比词数（验收要求: 预览词数不少于旧版）。

用法（在 asr/ 目录）:
    python scripts/preview_srt.py --video <video>
"""

import argparse
import json
import re
import sys
from pathlib import Path

# 让脚本可以从任意目录 import 同仓库的 pipeline 包与 inference 模块
_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_DIR = _SCRIPT_DIR.parent
if str(_PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(_PROJECT_DIR))

from pipeline.config import ALIGNMENT_DIR, REFINE_DIR, SUBTITLE_DIR

# 与 inference.generate_srt_files 相同的词数统计口径
_WORD_RE = re.compile(r"[a-z0-9]+(?:'[a-z0-9]+)*")


def count_words(text: str) -> int:
    """与旧管线一致的词数口径。"""
    return len(_WORD_RE.findall(text.lower()))


def read_srt_texts(path: Path) -> str:
    """从 SRT 文件提取文本行（跳过序号行与时间轴行）。"""
    lines = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.isdigit() or "-->" in line:
            continue
        lines.append(line)
    return "\n".join(lines)


def build_display_words(video_alignment_dir: Path, video_refine_dir: Path) -> list[dict]:
    """逐块把标注恢复成显示词流（gap-aware 合并）。"""
    display_words: list[dict] = []

    for chunk_file in sorted(video_alignment_dir.glob("chunk_*.json")):
        with chunk_file.open("r", encoding="utf-8") as f:
            data = json.load(f)
        chunk_ann_path = video_refine_dir / "chunks" / chunk_file.name
        if not chunk_ann_path.exists():
            raise FileNotFoundError(
                f"缺少逐块标注（先运行 python -m pipeline.mapping --video）: "
                f"{chunk_ann_path}")
        with chunk_ann_path.open("r", encoding="utf-8") as f:
            annotations = json.load(f)["annotations"]

        words = data["words"]
        transcription = data["transcription"]
        if len(annotations) != len(words):
            raise ValueError(
                f"{chunk_file.name}: 标注数 {len(annotations)} != 词数 {len(words)}")

        for word, ann in zip(words, annotations):
            asr_span = ann["asr_span"]
            if asr_span is None:
                display = word["text"]  # fallback：显示回退对齐器文本（R5）
            else:
                display = transcription[asr_span[0]:asr_span[1]] + ann["punct_after"]
            display_words.append({
                "text": display,
                "global_start_time": word["global_start_time"],
                "global_end_time": word["global_end_time"],
            })

    return display_words


def main() -> int:
    parser = argparse.ArgumentParser(
        description="M2 预览 SRT（一次性验证脚本，复用旧分组/写出逻辑）")
    parser.add_argument("--video", required=True,
                        help="视频名（不含扩展名，即 alignment 子目录名）")
    args = parser.parse_args()

    video_alignment_dir = ALIGNMENT_DIR / args.video
    video_refine_dir = REFINE_DIR / args.video
    full_path = video_alignment_dir / "full.json"
    if not full_path.exists():
        print(f"错误: 找不到 {full_path}")
        return 1

    with full_path.open("r", encoding="utf-8") as f:
        language = json.load(f)["language"]

    display_words = build_display_words(video_alignment_dir, video_refine_dir)

    # 复用旧 Stage 4 的分组与写出（正式渲染器在 M5，不得提前实现）
    from inference import group_words_into_subtitles, write_srt

    subtitles = group_words_into_subtitles(display_words, language)
    output_path = SUBTITLE_DIR / f"{args.video}.preview.srt"
    write_srt(subtitles, output_path)

    new_count = count_words(read_srt_texts(output_path))
    old_path = SUBTITLE_DIR / f"{args.video}.srt"
    if old_path.exists():
        old_count = count_words(read_srt_texts(old_path))
        print(f"词数对比: 旧版 {old_count} -> 预览 {new_count}")
        if new_count < old_count:
            print("警告: 预览词数少于旧版（应不少于旧版）")
            return 2
    else:
        print(f"词数（预览）: {new_count}（无旧版 SRT 可对比）")
    print(f"预览完成: {output_path}（{len(subtitles)} 条字幕）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
