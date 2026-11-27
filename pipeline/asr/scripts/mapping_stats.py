"""M2 第一阶段测量：快路径命中率报告（先测量再建设）。

只读、只打印：chunk 总数 / 快路径 chunk 数与占比 / 词级 exact·fuzzy·fallback
计数与占比 / 逐块明细。不写任何文件。

命中率 = 快路径 chunk 占比；>= mapping.stats_stop_threshold 退出码 0，
否则退出码 2（M2 卡片流程门：< 95% 停止，等待用户）。

用法（在 asr/ 目录）：
    python scripts/mapping_stats.py --video <video>
"""

import argparse
import json
import sys
from pathlib import Path

# 让脚本可以从任意目录 import 同仓库的 pipeline 包
_SCRIPT_DIR = Path(__file__).resolve().parent
_PROJECT_DIR = _SCRIPT_DIR.parent
if str(_PROJECT_DIR) not in sys.path:
    sys.path.insert(0, str(_PROJECT_DIR))

from pipeline.config import ALIGNMENT_DIR, load_config
from pipeline.mapping import (
    build_asr_stream,
    build_word_stream,
    fast_path_spans,
    map_chunk_words,
)
from pipeline.schema import Word


def load_chunk_files(alignment_dir: Path) -> list[Path]:
    """按文件名排序取 chunk json 列表（只读）。"""
    return sorted(alignment_dir.glob("chunk_*.json"))


def measure_chunk(chunk_path: Path) -> dict:
    """单个 chunk 的测量结果（只读）。"""
    with chunk_path.open("r", encoding="utf-8") as f:
        data = json.load(f)

    transcription = data["transcription"]
    words = [Word.from_dict(item) for item in data.get("words", [])]

    a_str, a_orig = build_asr_stream(transcription)
    b_str, b_offsets = build_word_stream(words)
    fast_spans = fast_path_spans(a_str, a_orig, b_str, b_offsets)
    classified = map_chunk_words(transcription, words)

    counts = {"exact": 0, "fuzzy": 0, "fallback": 0}
    for match, _span in classified:
        counts[match] += 1

    return {
        "chunk_name": data.get("chunk_name", chunk_path.stem),
        "fast_path": fast_spans is not None,
        "word_count": len(words),
        **counts,
    }


def print_report(results: list[dict], threshold: float) -> bool:
    """打印测量报告，返回是否达标。"""
    chunk_total = len(results)
    fast_count = sum(1 for r in results if r["fast_path"])
    fast_ratio = fast_count / chunk_total if chunk_total else 0.0

    totals = {
        key: sum(r[key] for r in results)
        for key in ("exact", "fuzzy", "fallback")
    }
    word_total = sum(totals.values())

    print("=" * 64)
    print(f"chunk 总数: {chunk_total}")
    print(
        f"快路径 chunk: {fast_count}/{chunk_total} "
        f"({fast_ratio:.2%})"
    )
    if word_total:
        parts = "  ".join(
            f"{key}={totals[key]} ({totals[key] / word_total:.2%})"
            for key in ("exact", "fuzzy", "fallback")
        )
        print(f"词级 ({word_total} 词): {parts}")
    else:
        print("词级: 无词数据")
    print("-" * 64)
    print("逐块明细:")
    for r in results:
        print(
            f"  {r['chunk_name']}  fast={r['fast_path']!s:5}  "
            f"words={r['word_count']:4}  "
            f"exact={r['exact']:4}  fuzzy={r['fuzzy']:4}  "
            f"fallback={r['fallback']:4}"
        )
    print("=" * 64)

    ok = fast_ratio >= threshold
    verdict = ">= 阈值，继续完整实现" if ok else "< 阈值，停止并等待用户"
    print(f"结论: 命中率 {fast_ratio:.2%} {verdict}（stats_stop_threshold={threshold}）")
    return ok


def main() -> int:
    parser = argparse.ArgumentParser(
        description="M2 快路径命中率测量（只读，不写文件）")
    parser.add_argument("--video", required=True,
                        help="视频名（不含扩展名，即 alignment 子目录名）")
    args = parser.parse_args()

    cfg = load_config()
    threshold = float(cfg["mapping"]["stats_stop_threshold"])

    alignment_dir = ALIGNMENT_DIR / args.video
    chunk_files = load_chunk_files(alignment_dir)
    if not chunk_files:
        print(f"错误: 找不到 chunk json: {alignment_dir}")
        return 1

    results = [measure_chunk(path) for path in chunk_files]
    return 0 if print_report(results, threshold) else 2


if __name__ == "__main__":
    sys.exit(main())
