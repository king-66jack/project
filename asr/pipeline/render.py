"""切片渲染器（M4a，ARCHITECTURE §9.5；显示单元的唯一正式构造者）。

显示文本 = ASR 原文切片（§9.5）：cue/单元覆盖词 i..j 时，
text = transcription[span_i.s : span_j.e] + punct_after_j；
空格、撇号、连字符、大小写全部由切片天然恢复，禁止实现拼词规则。
本模块是 scripts/preview_srt.py（M2 已验证）的正式化，行为规格：

A. 逐 chunk 读 transcription + words + 逐块标注（REFINE chunks/*.json），
   按全局词序构建单元：
   - 相邻词 asr_span 间隙不含空白 -> 合并为一个单元，
     text = transcription[首词 s : 末词 e]；间隙含空白 -> 断开新单元；
   - 单元文本末尾追加末词 punct_after（单元内部标点已在切片内，不重复追加）；
   - match=fallback 或 asr_span=null 的词：单独成单元，
     text = 对齐器原文（R5 宁缺勿错），不参与合并、不追加 punct_after；
   - 单元时间 = 组内词 global 时间的 min/max（零时长词文本保留在切片内，
     时间经 min/max 自然跳过）；全零时长单元 -> 继承相邻单元边界 + 警告。

B. 编辑处理（语义与 edits.apply_edits 一致）：
   - replace span -> 原子单元（text=edit.text，时间继承首末词，atomic=True），
     不与两侧做间隙合并；
   - delete span -> 不产生单元；
   - 编辑 span 之外的词走 A 的切片合并。

C. 单元序列 = 事实层词序，跨 chunk 拼接；返回 list[DisplayUnit]
   （schema 既有结构，禁止加字段）。chunk 词流必须与 full.json.words
   等长且逐词 text 对齐（M2 合并断言的复验），否则报错（R12）。

输入（只读，R2/R3）：ALIGNMENT_DIR/<video>/full.json 与 chunk_*.json、
REFINE_DIR/<video>/chunks/*.json、REFINE_DIR/<video>/edits.json。
缺逐块标注 -> 报错（先运行 python -m pipeline.mapping --video <video>）；
缺 edits.json -> 报错（先运行 python -m pipeline.nlp_a --video <video>）。
"""

import json
from pathlib import Path

from pipeline.config import ALIGNMENT_DIR, REFINE_DIR
from pipeline.schema import Annotation, DisplayUnit, Edit, Word


def _load_edit_coverage(edits: list[Edit], n_global: int) -> dict[int, Edit]:
    """构建 全局词索引 -> edit 覆盖表（语义与 apply_edits 一致）。"""
    coverage: dict[int, Edit] = {}
    for edit in sorted(edits, key=lambda e: (e.span[0], e.span[1])):
        i, j = edit.span
        if edit.op not in ("replace", "delete"):
            raise ValueError(
                f"render_units: 不支持的 op={edit.op!r}（v1 仅 replace|delete）")
        if not (0 <= i <= j < n_global):
            raise ValueError(
                f"render_units: span [{i}, {j}] 越界，词数 N={n_global}")
        for k in range(i, j + 1):
            if k in coverage:
                other = coverage[k]
                raise ValueError(
                    f"render_units: span [{i}, {j}] 与 "
                    f"[{other.span[0]}, {other.span[1]}] 在词 {k} 重叠")
            coverage[k] = edit
    return coverage


def _render_chunk_units(
    words: list[Word],
    annotations: list[Annotation],
    transcription: str,
    coverage: dict[int, Edit],
    base_idx: int,
) -> list[DisplayUnit]:
    """渲染一个 chunk 的单元（全局索引 = base_idx + chunk 内局部索引）。"""
    units: list[DisplayUnit] = []
    n = len(words)
    i = 0
    while i < n:
        g = base_idx + i
        edit = coverage.get(g)
        if edit is not None:
            si, sj = edit.span
            if sj >= base_idx + n:
                raise ValueError(
                    f"render_units: edit span [{si}, {sj}] 跨越 chunk 边界"
                    f"（本 chunk 覆盖词 {base_idx}..{base_idx + n - 1}）")
            if edit.op == "replace":
                # 原子单元：text=edit.text，时间继承首末词，不与两侧间隙合并
                unit = DisplayUnit(
                    text=edit.text,
                    start=float(words[si - base_idx].global_start_time),
                    end=float(words[sj - base_idx].global_end_time),
                    word_span=(si, sj),
                    atomic=True,
                )
                unit.validate()
                units.append(unit)
            # delete：不产生单元
            i = sj - base_idx + 1
            continue

        ann = annotations[i]
        if ann.match == "fallback" or ann.asr_span is None:
            # fallback 词：单独成单元，对齐器原文（R5 宁缺勿错）
            unit = DisplayUnit(
                text=words[i].text,
                start=float(words[i].global_start_time),
                end=float(words[i].global_end_time),
                word_span=(g, g),
                atomic=False,
            )
            unit.validate()
            units.append(unit)
            i += 1
            continue

        # 未编辑可映射词：gap-aware 合并组（间隙不含空白 -> 同一单元）
        first = i
        last = i
        while last + 1 < n:
            nxt_ann = annotations[last + 1]
            if coverage.get(base_idx + last + 1) is not None:
                break  # 下一词属编辑 span：不与编辑单元合并
            if nxt_ann.match == "fallback" or nxt_ann.asr_span is None:
                break  # fallback 词单独成单元（R5）
            gap = transcription[annotations[last].asr_span[1]:nxt_ann.asr_span[0]]
            if any(ch.isspace() for ch in gap):
                break  # 间隙含空白 -> 断开新单元
            last += 1

        s_first = annotations[first].asr_span[0]
        e_last = annotations[last].asr_span[1]
        group = words[first:last + 1]
        unit = DisplayUnit(
            text=transcription[s_first:e_last] + annotations[last].punct_after,
            start=min(w.global_start_time for w in group),
            end=max(w.global_end_time for w in group),
            word_span=(base_idx + first, base_idx + last),
            atomic=False,
        )
        unit.validate()
        units.append(unit)
        i = last + 1
    return units


def _inherit_zero_duration_units(units: list[DisplayUnit]) -> int:
    """全零时长（或倒置）单元继承相邻单元边界 + 警告；返回修正条数。"""
    fixed = 0
    for idx, unit in enumerate(units):
        if unit.end > unit.start:
            continue
        if idx > 0:
            unit.start = units[idx - 1].end
        if idx + 1 < len(units):
            unit.end = units[idx + 1].start
        if unit.end < unit.start:
            unit.end = unit.start  # 邻界异常兜底：保持非倒置
        fixed += 1
        print(f"警告: 全零时长单元继承相邻边界: idx={idx} text={unit.text!r} "
              f"-> [{unit.start}, {unit.end}]")
    return fixed


def render_units(
    video_name: str,
    *,
    alignment_dir: Path | None = None,
    refine_dir: Path | None = None,
) -> list[DisplayUnit]:
    """把标注恢复成显示单元流（全局词序，跨 chunk 拼接）。

    alignment_dir / refine_dir 缺省用模块常量（测试注入临时目录用）。
    """
    base_alignment = alignment_dir if alignment_dir is not None else ALIGNMENT_DIR
    base_refine = refine_dir if refine_dir is not None else REFINE_DIR
    video_alignment_dir = base_alignment / video_name
    video_refine_dir = base_refine / video_name

    full_path = video_alignment_dir / "full.json"
    with full_path.open("r", encoding="utf-8") as f:
        full_words = [Word.from_dict(item) for item in json.load(f)["words"]]
    n_global = len(full_words)

    edits_path = video_refine_dir / "edits.json"
    with edits_path.open("r", encoding="utf-8") as f:
        edits = [Edit.from_dict(item) for item in json.load(f)]
    coverage = _load_edit_coverage(edits, n_global)

    units: list[DisplayUnit] = []
    base_idx = 0
    for chunk_file in sorted(video_alignment_dir.glob("chunk_*.json")):
        with chunk_file.open("r", encoding="utf-8") as f:
            data = json.load(f)
        chunk_ann_path = video_refine_dir / "chunks" / chunk_file.name
        if not chunk_ann_path.exists():
            raise FileNotFoundError(
                f"缺少逐块标注（先运行 python -m pipeline.mapping --video）: "
                f"{chunk_ann_path}")
        with chunk_ann_path.open("r", encoding="utf-8") as f:
            chunk_anns = [Annotation.from_dict(item)
                          for item in json.load(f)["annotations"]]

        words = [Word.from_dict(item) for item in data["words"]]
        if len(chunk_anns) != len(words):
            raise ValueError(
                f"{chunk_file.name}: 标注数 {len(chunk_anns)} != 词数 {len(words)}")
        if base_idx + len(words) > n_global or any(
                full_words[base_idx + k].text != words[k].text
                for k in range(len(words))):
            raise ValueError(
                f"{chunk_file.name}: 词流与 full.json.words 全局词序不一致"
                f"（偏移 {base_idx}，M2 合并断言被破坏）")

        units.extend(_render_chunk_units(
            words, chunk_anns, data["transcription"], coverage, base_idx))
        base_idx += len(words)

    if base_idx != n_global:
        raise ValueError(
            f"chunk 词数合计 {base_idx} != full.json.words {n_global}")
    _inherit_zero_duration_units(units)
    return units
