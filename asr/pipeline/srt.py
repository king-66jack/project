"""SRT 写出（M5：英文 en.srt；M12 扩展双语写出）。

纯标准库实现（M5 卡片硬约束）：禁止 import inference / torch / transformers，
3.5 是纯 CPU 阶段，不得拖入模型依赖。
时间戳格式 HH:MM:SS,mmm 与 inference.py 的 format_timestamp 同语义；
此处本地实现，避免字幕写出依赖推理模块。
"""

from pathlib import Path

from pipeline.schema import Cue


def format_timestamp(seconds: float) -> str:
    """秒 -> "HH:MM:SS,mmm"。毫秒四舍五入，负值按 0 处理。"""
    total_ms = max(0, round(float(seconds) * 1000))
    hours, remainder = divmod(total_ms, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def write_en_srt(cues: list[Cue], path: Path) -> None:
    """写出英文 SRT：序号从 1 起，文本 = "\\n".join(en_lines)，UTF-8（Windows 纪律）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        for index, cue in enumerate(cues, start=1):
            f.write(f"{index}\n")
            f.write(f"{format_timestamp(cue.start)} --> {format_timestamp(cue.end)}\n")
            f.write("\n".join(cue.en_lines) + "\n\n")
    print(f"en.srt 保存完成: {path} (cue 数: {len(cues)})")
