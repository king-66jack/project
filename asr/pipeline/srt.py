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


def write_bilingual_srt(cues: list[Cue], translations: dict, path: Path) -> None:
    """双语 SRT（M12 §10：先 en_lines 后 zh_lines）。

    - 索引与时间轴**逐字取自 cues**（与 write_en_srt 完全相同的表达式，
      英文层一字不动，R3）；
    - 每条总行数 <= 3：zh 行数超过 `3 - len(en_lines)` 预算时截显并打印
      警告（完整译文以 translation.json 为准，此处是显示格式上限，不属
      §10 的硬截断——译文本身未删改）；
    - zh 缺失/为空：该 cue 记漏译并打印警告（不得静默），仍写出英文行
      保证索引连续；
    - zh 内空行剔除（显示层修饰，不影响校验口径）；
    - 旧 write_en_srt / format_timestamp 保持不变。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    missing = 0
    capped = 0
    with path.open("w", encoding="utf-8") as f:
        for index, cue in enumerate(cues, start=1):
            zh_lines = [
                line.strip()
                for line in str(translations.get(cue.cue_id, "") or "").split("\n")
                if line.strip()
            ]
            budget = 3 - len(cue.en_lines)
            if not zh_lines:
                missing += 1
                print(f"警告: 双语 SRT cue {cue.cue_id} 缺译文（漏译，仅英文输出）")
            elif len(zh_lines) > budget:
                capped += 1
                print(
                    f"警告: 双语 SRT cue {cue.cue_id} 中文 {len(zh_lines)} 行超预算 "
                    f"（英 {len(cue.en_lines)} 行 + 中 <= 3），仅显示前 {budget} 行；"
                    f"完整译文见 translation.json"
                )
                zh_lines = zh_lines[:budget]
            f.write(f"{index}\n")
            f.write(f"{format_timestamp(cue.start)} --> {format_timestamp(cue.end)}\n")
            f.write("\n".join(cue.en_lines + zh_lines) + "\n\n")
    print(
        f"双语 SRT 保存完成: {path} (cue 数: {len(cues)}, "
        f"漏译: {missing}, 超限截显: {capped})"
    )
