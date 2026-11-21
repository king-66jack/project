"""翻译 runner（M12，ARCHITECTURE §10/§11）。

编排 M11 块构造/校验（translate_blocks/translate_validate，纯 CPU）与
ollama_client 结构化调用，产出最终双语产物：

- refine/<video>/translate/translation.json：cue_id -> zh 增量缓存
  （每块完成即落盘；断点续跑只跑未缓存块，全部缓存则 0 次 LLM 调用。
  阶梯走完仍缺译的 cue 缓存显式空串——同 seed 下重试确定性失败，
  缓存空串使块收敛；OllamaError 块不缓存，修复服务后真重试）；
- refine/<video>/translate/blocks/block_<no>.json：逐块审计
  {payload, raw_output, parsed, violations, retries, applied}；
  缓存命中块不重写审计文件（保留首跑记录）；
- refine/<video>/translate/metrics.json + 控制台摘要（块数/调用数/
  重试数/术语命中率/压缩重试率/超限率/漏译数/unresolved 数/
  双语 SRT 合并超字数/耗时）；
- refine/<video>/translate/spotcheck.json：均匀抽 translate.spotcheck_size
  条（en_lines + zh_lines + 命中术语）供人工抽检；
- resource/subtitle/<video>.srt 双语 SRT（srt.write_bilingual_srt）。

压缩阶梯（§10，禁止回退重切、禁止硬截断）：validate_response 的
violations 驱动 LLM 压缩重试 <= translate.compress_max_retries（反馈
模板 templates/translate_compress.md 指明哪个 cue 超了哪项预算）->
仍超且总行数允许（en 1 行 + zh 2 行 = 3）-> zh 机械折 2 行（不删字）->
仍超 -> 记 unresolved + 照常输出 + 警告。

R3：本模块从不写 en.srt；写双语 SRT 前后各取 en.srt SHA-256 并打印
比对，不一致视为英文层被污染，抛 RuntimeError。
§11/R9：所有 LLM 数值来自 config llm.*；块内全部缓存时连 check_ready
都不触发（无需 Ollama 在线）；结束显式卸载（unload=True，CLI 与
inference.py 均需——翻译是最后一个 Ollama 阶段）。

测试离线（§12）：HTTP 交互收敛在 ollama_client 薄函数（_generate/
_list_models/_unload），测试 monkeypatch 之；本模块自身无 HTTP。
"""

import argparse
import hashlib
import json
import shutil
import time
from pathlib import Path

from pipeline.config import REFINE_DIR, SUBTITLE_DIR, load_config
from pipeline.nlp_a import resolve_glossary
from pipeline.ollama_client import (
    OllamaClient,
    OllamaError,
    _llm_value,
    check_ready,
)
from pipeline.schema import Cue
from pipeline.srt import write_bilingual_srt
from pipeline.translate_blocks import TEMPLATES_DIR, build_blocks
from pipeline.translate_validate import ascii_only_cue_ids, validate_response

SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "translation.json"

# 行类超限（折行阶梯只对这些 check 生效；CPS/术语类折行无解）
_FOLDABLE_CHECKS = ("line_budget", "zh_line_chars")


def _load_translation_schema() -> dict:
    """读 pipeline/schemas/translation.json（format= 直传，R12）。"""
    with SCHEMA_PATH.open("r", encoding="utf-8") as f:
        return json.load(f)


def _read_cache(path: Path) -> dict[int, str]:
    """读 translation.json 缓存 -> {cue_id: zh}；文件缺失 -> {}。

    空串 zh 是**已走完压缩阶梯仍缺译**的显式标记（块级续跑收敛，不再
    重试）；OllamaError 块不缓存空串（修复服务后应真重试）。手改文件
    中的畸形条目跳过并警告，不静默。
    """
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    cache: dict[int, str] = {}
    for item in data.get("translations", []):
        if not isinstance(item, dict) or not isinstance(item.get("cue_id"), int):
            print(f"警告: translation.json 畸形条目跳过: {item!r}")
            continue
        zh = item.get("zh")
        if isinstance(zh, list):
            zh = "".join(str(part) for part in zh)
        elif not isinstance(zh, str):
            zh = str(zh)
        cache[item["cue_id"]] = zh
    return cache


def _write_cache(path: Path, cache: dict[int, str]) -> None:
    """写 translation.json 缓存（cue_id 升序，增量断点续跑支持）。"""
    data = {"translations": [
        {"cue_id": cid, "zh": cache[cid]} for cid in sorted(cache)]}
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")


def _sha256(path: Path) -> str | None:
    """文件 SHA-256（R3 en.srt 哈希比对）；缺失返回 None。"""
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fold_two_lines(zh: str) -> str:
    """zh 机械折 2 行（§10 阶梯第 2 步）：合并全部行后按字数对半拆。

    不删字（非硬截断），纯确定变换；单字文本不折（避免空行）。
    """
    text = "".join(line.strip() for line in zh.split("\n") if line.strip())
    if len(text) <= 1:
        return text
    mid = (len(text) + 1) // 2
    return text[:mid] + "\n" + text[mid:]


def _fold_block(block, obj, violations) -> dict | None:
    """§10 阶梯第 2 步：对允许折行的 cue 机械折 2 行（en 1 行才允许）。

    只处理行类超限（line_budget / zh_line_chars）——CPS 折行不变、
    术语折行无关，均交 LLM 重试或 unresolved。返回新 obj；无可折改动
    返回 None。
    """
    if not isinstance(obj, dict) or not isinstance(obj.get("translations"), list):
        return None
    en_lines = {cue.cue_id: len(cue.en_lines) for cue in block.cues}
    foldable = {v.get("cue_id") for v in violations
                if v.get("level") == "error"
                and v.get("check") in _FOLDABLE_CHECKS
                and v.get("cue_id") in en_lines
                and en_lines[v.get("cue_id")] == 1}
    if not foldable:
        return None
    out = []
    changed = False
    for item in obj["translations"]:
        if (isinstance(item, dict) and item.get("cue_id") in foldable
                and isinstance(item.get("zh"), str)):
            new_zh = _fold_two_lines(item["zh"])
            if new_zh != item["zh"]:
                changed = True
            out.append({"cue_id": item["cue_id"], "zh": new_zh})
        else:
            out.append(item)
    return {"translations": out} if changed else None


def _compress_feedback(prompt: str, violations: list[dict], block,
                       templates_dir: Path | None) -> str:
    """压缩重试 prompt：原块 prompt + 外置反馈模板（R10）。

    反馈指明哪个 cue 超了哪项预算（§10 阶梯第 1 步），仅列 error 级；
    术语违规 cue 追加"必须出现的译名"清单（B 修单：针对 Datacenters/
    Internet 类确定性漏用），仍失败记 unresolved（禁止硬塞）。
    """
    base = templates_dir if templates_dir is not None else TEMPLATES_DIR
    template = (base / "translate_compress.md").read_text(encoding="utf-8")
    lines = "\n".join(
        f"- cue {v.get('cue_id')} [{v.get('check')}] {v.get('reason')}"
        for v in violations if v.get("level") == "error")
    violated = {v.get("cue_id") for v in violations
                if v.get("level") == "error"
                and v.get("check") in ("term_zh", "term_keep")}
    terms_lines: list[str] = []
    for cid in sorted(cid for cid in violated if isinstance(cid, int)):
        for term in block.terms_by_cue.get(cid, []):
            policy = str(term.get("policy", ""))
            if policy == "translate":
                terms_lines.append(
                    f"- cue {cid}: 术语「{term.get('term')}」"
                    f"必须使用译名「{term.get('zh')}」")
            elif policy == "keep":
                terms_lines.append(
                    f"- cue {cid}: 术语「{term.get('term')}」"
                    f"必须保留英文原词")
    terms_required = ("\n".join(terms_lines) if terms_lines
                      else "（本轮无术语违规）")
    text = template.replace("{{violations}}", lines)
    return prompt + "\n\n" + text.replace("{{terms_required}}", terms_required)


def _invalid_applied_ids(violations: list[dict]) -> set[int]:
    """从违规条目提取不得写入缓存的 cue_id。

    content_valid 是垃圾译文；cue_id_set 中的重复 cue_id 映射有歧义，
    两者均不得进入 translation.json / SRT。
    """
    bad: set[int] = set()
    for v in violations:
        cid = v.get("cue_id")
        if not isinstance(cid, int):
            continue
        if v.get("level") != "error":
            continue
        if v.get("check") == "content_valid":
            bad.add(cid)
        elif (v.get("check") == "cue_id_set"
              and "重复出现" in str(v.get("reason", ""))):
            bad.add(cid)
    return bad


def _translate_block(block, client, cfg, schema, num_predict,
                     templates_dir) -> dict:
    """跑一个未缓存块：调用 -> 校验 -> 压缩阶梯 -> 折行 -> 应用。

    返回 {status, applied, violations, retries, raw_output, parsed}；
    status ∈ ok / unresolved / error。不写缓存与审计（调用方负责）。
    """
    max_retries = int(cfg["translate"]["compress_max_retries"])
    raws: list[str] = []
    retries = 0
    try:
        obj, raw = client.chat_json(block.prompt, schema, num_predict=num_predict)
    except OllamaError as exc:
        # LLM 不可用：整块 unresolved（R12 不中断），无 applied
        return {"status": "error", "applied": {}, "violations": [
            {"cue_id": None, "check": "llm_error", "reason": str(exc),
             "level": "error"}],
            "retries": retries, "raw_output": raws, "parsed": None,
            "raw_output_unavailable_reason": (
                "all attempts failed before JSON parse; see llm_error reason")}
    raws.append(raw)
    ok, violations = validate_response(block, obj, cfg)
    while not ok and retries < max_retries:
        retries += 1
        feedback = _compress_feedback(block.prompt, violations, block,
                                      templates_dir)
        try:
            obj, raw = client.chat_json(feedback, schema, num_predict=num_predict)
        except OllamaError as exc:
            # 压缩重试调用失败：保留上一轮响应进入折行/未决（R12 不中断）
            print(f"警告: 块 {block.no} 压缩重试调用失败（R12 降级）: {exc}")
            break
        raws.append(raw)
        ok, violations = validate_response(block, obj, cfg)
    if not ok:  # §10 阶梯第 2 步：机械折 2 行（en 1 行 + zh 2 行 = 3）
        folded = _fold_block(block, obj, violations)
        if folded is not None:
            obj = folded
            ok, violations = validate_response(block, obj, cfg)
    applied: dict[int, str] = {}
    entries = obj.get("translations") if isinstance(obj, dict) else None
    if isinstance(entries, list):
        for item in entries:
            if (isinstance(item, dict) and isinstance(item.get("cue_id"), int)
                    and isinstance(item.get("zh"), str) and item["zh"].strip()):
                applied.setdefault(item["cue_id"], item["zh"])
    invalid_ids = _invalid_applied_ids(violations)
    applied = {
        cid: applied[cid] for cid in block.cue_ids
        if cid in applied and cid not in invalid_ids
    }
    # A3：ASCII-only 豁免 cue 中文行省略（仅英文），不写入任何 zh 译文。
    ascii_ids = ascii_only_cue_ids(block, cfg, applied)
    applied = {cid: zh for cid, zh in applied.items() if cid not in ascii_ids}
    status = "ok" if ok else "unresolved"
    if not ok:
        print(f"警告: 块 {block.no} 校验未通过，按 unresolved 处理"
              f"（有效译文照常输出）: "
              f"{sum(1 for v in violations if v.get('level') == 'error')} 项 error")
    return {"status": status, "applied": applied, "violations": violations,
            "retries": retries, "raw_output": raws, "parsed": obj,
            "invalid_applied_ids": sorted(invalid_ids),
            "ascii_only_ids": sorted(ascii_ids)}


def _recover_missing_cues(
    block,
    result: dict,
    *,
    client,
    cfg: dict,
    schema: dict,
    num_predict: int,
    templates_dir: Path | None,
    glossary: dict | None,
    cache: dict[int, str],
    courses_path: Path | None,
) -> None:
    """A4：主块阶梯后仍缺 cue_id 时，逐缺失 cue 定向重试（≤2 次）。

    只补主响应中完全没有译文的 cue；单 cue 块复用同一 build_blocks/
    translation schema/模型参数/压缩重试上限。成功写入 applied；仍失败
    留给调用方缓存空串并计入 unresolved。
    """
    if result.get("status") == "error":
        return
    applied = result.get("applied", {})
    ascii_ids = ascii_only_cue_ids(block, cfg, applied)
    missing = [cid for cid in block.cue_ids
               if cid not in ascii_ids
               and not str(applied.get(cid, "")).strip()]
    if not missing:
        return
    cue_by_id = {cue.cue_id: cue for cue in block.cues}
    for cid in missing:
        cue = cue_by_id.get(cid)
        if cue is None:
            continue
        one_blocks = build_blocks(
            [cue], glossary, cache, cfg,
            courses_path=courses_path, templates_dir=templates_dir)
        if not one_blocks:
            continue
        targeted = _translate_block(
            one_blocks[0], client, cfg, schema, num_predict, templates_dir)
        result.setdefault("raw_output", []).extend(targeted.get("raw_output", []))
        if targeted.get("status") == "error":
            break  # 服务异常：不再对剩余缺失 cue 连续发请求
        zh = targeted.get("applied", {}).get(cid)
        if not zh:
            continue
        # 定向补译成功：旧块对该 cue 的所有违规（content_valid / 行数 /
        # CPS / 术语 / 重复 id）全部替换为单 cue 结果，避免旧 error 残留。
        result.setdefault("applied", {})[cid] = zh
        result["violations"] = [
            v for v in result.get("violations", [])
            if v.get("cue_id") != cid
        ]
        result["violations"].extend(targeted.get("violations", []))
    result["status"] = (
        "ok" if not any(v.get("level") == "error"
                        for v in result.get("violations", []))
        else "unresolved")


def process_video(
    video: str,
    *,
    force: bool = False,
    unload: bool = False,
    cfg: dict | None = None,
    refine_dir: Path | None = None,
    subtitle_dir: Path | None = None,
    courses_path: Path | None = None,
    glossary_dir: Path | None = None,
    templates_dir: Path | None = None,
    client: OllamaClient | None = None,
) -> dict:
    """翻译一个视频：块构造 -> LLM -> 校验/阶梯 -> 缓存/审计/指标 -> 双语 SRT。

    refine_dir / subtitle_dir / courses_path / glossary_dir / templates_dir /
    client / cfg 仅测试注入用（镜像 split.process_video 与
    arbitrate.build_task 的可测性约定）。CLI 与 inference.py 结束时
    unload=True 显式卸载（§11）。
    """
    cfg = cfg if cfg is not None else load_config()
    base_refine = refine_dir if refine_dir is not None else REFINE_DIR
    base_subtitle = subtitle_dir if subtitle_dir is not None else SUBTITLE_DIR
    video_refine_dir = base_refine / video
    translate_dir = video_refine_dir / "translate"
    blocks_dir = translate_dir / "blocks"
    cache_path = translate_dir / "translation.json"
    metrics_path = translate_dir / "metrics.json"
    spotcheck_path = translate_dir / "spotcheck.json"
    cues_path = video_refine_dir / "cues.json"
    en_srt_path = base_subtitle / f"{video}.en.srt"
    bilingual_path = base_subtitle / f"{video}.srt"

    with cues_path.open("r", encoding="utf-8") as f:
        cues = [Cue.from_dict(item) for item in json.load(f)]

    if force:  # 清空 translate/ 旧产物（缓存/审计/指标/抽检）后全量重译
        if translate_dir.exists():
            shutil.rmtree(translate_dir)
        cache = {}
    else:
        cache = _read_cache(cache_path)

    glossary = resolve_glossary(
        video, courses_path=courses_path, glossary_dir=glossary_dir)
    block_stats: dict = {}
    blocks = build_blocks(cues, glossary, cache, cfg,
                          courses_path=courses_path,
                          templates_dir=templates_dir, stats=block_stats)
    pending = [block for block in blocks
               if not all(cid in cache for cid in block.cue_ids)]
    print(f"[translate] {video}: {len(cues)} cue / {len(blocks)} 块"
          f"（待翻译 {len(pending)}，已缓存 {len(blocks) - len(pending)}）")
    if client is None and pending:
        check_ready(cfg)  # 仅在有未缓存块时要求 Ollama 在线（缓存复跑零依赖）
        client = OllamaClient(cfg)

    en_hash_before = _sha256(en_srt_path)  # R3：翻译不动英文层，前后哈希比对
    schema = _load_translation_schema()
    num_predict = int(_llm_value(cfg, "num_predict_translate"))
    calls_before = client.calls if client is not None else 0
    retries_before = client.retries if client is not None else 0
    t0 = time.perf_counter()

    blocks_cached = 0
    compress_retry_blocks = 0
    unresolved: set[int] = set()
    missing_empty: set[int] = set()
    invalid_content: set[int] = set()
    ascii_only: set[int] = set()
    term_cues: set[int] = set()
    term_bad: set[int] = set()
    cue_terms: dict[int, list[dict]] = {}
    for block in blocks:
        for cid, terms in block.terms_by_cue.items():
            cue_terms[cid] = terms
        term_cues.update(block.terms_by_cue)
        if all(cid in cache for cid in block.cue_ids):
            blocks_cached += 1  # 断点续跑：整块缓存跳过（0 次调用，审计不重写）
            resp = {"translations": [
                {"cue_id": cid, "zh": cache[cid]} for cid in block.cue_ids]}
            ok, violations = validate_response(block, resp, cfg)
            invalid_cached = _invalid_applied_ids(violations)
            applied = {
                cid: cache[cid] for cid in block.cue_ids
                if cid not in invalid_cached
            }
            block_ascii_ids = ascii_only_cue_ids(block, cfg, applied)
            ascii_only.update(block_ascii_ids)
            applied = {
                cid: zh for cid, zh in applied.items()
                if cid not in block_ascii_ids
            }
            # 旧缓存中的垃圾串不得继续进入 SRT；清空后按缺译显示英文，
            # 并把空串写回 translation.json（A2：垃圾串不得留在缓存）。
            if invalid_cached or block_ascii_ids:
                for cid in invalid_cached | block_ascii_ids:
                    cache[cid] = ""
                _write_cache(cache_path, cache)
        else:
            result = _translate_block(block, client, cfg, schema, num_predict,
                                      templates_dir)
            _recover_missing_cues(
                block, result, client=client, cfg=cfg, schema=schema,
                num_predict=num_predict, templates_dir=templates_dir,
                glossary=glossary, cache=cache, courses_path=courses_path)
            ok = result["status"] == "ok"
            violations = result["violations"]
            applied = result["applied"]
            block_ascii_ids = set(result.get("ascii_only_ids", []))
            ascii_only.update(block_ascii_ids)
            for cid, zh in applied.items():
                cache[cid] = zh
            if result["status"] != "error":
                # 阶梯已走完仍缺译的 cue 显式缓存空串：块级续跑收敛
                # （重试在同 seed 下确定性失败，无意义）；OllamaError 块
                # 不缓存（修复服务后应真重试）
                for cid in block.cue_ids:
                    if cid not in applied:
                        cache[cid] = ""
            _write_cache(cache_path, cache)  # 每块完成即落盘（增量续跑）
            audit = {"block_no": block.no, "cue_ids": block.cue_ids,
                     "status": result["status"], "payload": block.payload,
                     "raw_output": result["raw_output"],
                     "raw_output_unavailable_reason": result.get(
                         "raw_output_unavailable_reason"),
                     "parsed": result["parsed"],
                     "violations": violations,
                     "retries": result["retries"],
                     "invalid_applied_ids": result.get(
                         "invalid_applied_ids", []),
                     "applied": [{"cue_id": cid, "zh": zh}
                                 for cid, zh in applied.items()]}
            blocks_dir.mkdir(parents=True, exist_ok=True)
            audit_path = blocks_dir / f"block_{block.no}.json"
            with audit_path.open("w", encoding="utf-8") as f:
                json.dump(audit, f, ensure_ascii=False, indent=2)
                f.write("\n")
            if result["retries"]:
                compress_retry_blocks += 1
        if not ok:
            unresolved.update(
                v.get("cue_id") for v in violations
                if v.get("level") == "error" and isinstance(v.get("cue_id"), int))
            unresolved.update(
                cid for cid in block.cue_ids
                if cid not in block_ascii_ids
                and not str(applied.get(cid, "")).strip())
        term_bad.update(
            v.get("cue_id") for v in violations
            if v.get("level") == "error"
            and v.get("check") in ("term_zh", "term_keep"))
        invalid_content.update(
            v.get("cue_id") for v in violations
            if v.get("level") == "error"
            and v.get("check") == "content_valid"
            and isinstance(v.get("cue_id"), int))
        missing_empty.update(
            cid for cid in block.cue_ids
            if cid not in block_ascii_ids
            and not str(applied.get(cid, "")).strip())

    # A4：未豁免但定向补译仍失败的 cue -> 英文-only + 警告（仍按缺译/无效计数）。
    for cid in sorted(missing_empty | invalid_content):
        print(f"警告: cue {cid} 中文行省略（仅英文输出，A4 兜底）")

    seconds = time.perf_counter() - t0
    llm_calls = (client.calls if client is not None else 0) - calls_before
    llm_retries = (client.retries if client is not None else 0) - retries_before
    unresolved_list = sorted(unresolved)
    missing_empty_list = sorted(missing_empty)
    invalid_content_list = sorted(invalid_content)
    invalid_union = missing_empty | invalid_content
    invalid_list = sorted(invalid_union)
    term_ok = len(term_cues - term_bad)
    # A：双语 SRT 行预算超限时合并 zh 行（不丢内容），计数入 metrics。
    srt_stats = write_bilingual_srt(cues, cache, bilingual_path, cfg=cfg)
    metrics = {
        "video": video,
        "run_id": time.strftime("%Y%m%dT%H%M%S", time.localtime()),
        "blocks_total": len(blocks),
        "blocks_cached": blocks_cached,
        "blocks_translated": len(blocks) - blocks_cached,
        "sentence_group_split": block_stats.get("sentence_group_split", 0),
        "llm_calls": llm_calls,
        "llm_retries": llm_retries,
        "compress_retry_blocks": compress_retry_blocks,
        "compress_retry_rate": round(
            compress_retry_blocks / len(blocks), 4) if blocks else 0.0,
        "overrun_cues": len(unresolved_list),
        "overrun_rate": round(len(unresolved_list) / len(cues), 4) if cues else 0.0,
        "unresolved_cues": len(unresolved_list),
        "unresolved_list": unresolved_list,
        "missing_empty": len(missing_empty_list),
        "invalid_content": len(invalid_content_list),
        "invalid_cues": len(invalid_list),
        "missing_cues": len(invalid_list),  # A3：口径改为 invalid_cues
        "ascii_only_cues": len(ascii_only),
        "ascii_only_list": sorted(ascii_only),
        "zh_merged_over_budget": srt_stats["zh_merged_over_budget"],
        "term_cues": len(term_cues),
        "term_ok_cues": term_ok,
        "term_hit_rate": round(term_ok / len(term_cues), 4) if term_cues else 1.0,
        "seconds": round(seconds, 2),
    }
    translate_dir.mkdir(parents=True, exist_ok=True)
    with metrics_path.open("w", encoding="utf-8") as f:
        json.dump(metrics, f, ensure_ascii=False, indent=2)
        f.write("\n")
    with spotcheck_path.open("w", encoding="utf-8") as f:
        json.dump([_spotcheck_item(cues[i], cache, cue_terms) for i in
                   _spotcheck_indices(len(cues), cfg)], f,
                  ensure_ascii=False, indent=2)
        f.write("\n")
    print(
        f"[translate] 指标: 块 {metrics['blocks_total']}"
        f"（缓存 {blocks_cached}/翻译 {metrics['blocks_translated']}），"
        f"LLM 调用 {llm_calls}（HTTP 重试 {llm_retries}），"
        f"压缩重试块 {compress_retry_blocks}（{metrics['compress_retry_rate']:.0%}），"
        f"术语命中率 {metrics['term_hit_rate']:.0%}"
        f"（{term_ok}/{len(term_cues)} cue），"
        f"unresolved {len(unresolved_list)}，invalid_cues {len(invalid_list)}"
        f"（missing_empty {len(missing_empty_list)} / "
        f"invalid_content {len(invalid_content_list)}），"
        f"ascii_only_cues {len(ascii_only)}，"
        f"耗时 {seconds:.1f}s")
    if unresolved_list:
        print(f"[translate] unresolved cue 清单: {unresolved_list}")

    en_hash_after = _sha256(en_srt_path)
    if en_hash_before is None:
        print(f"警告: en.srt 不存在，跳过 R3 哈希比对: {en_srt_path}")
    elif en_hash_before != en_hash_after:
        raise RuntimeError(
            f"R3 违规：en.srt 在翻译过程中被修改（哈希不一致）: {en_srt_path}")
    else:
        print(f"R3 en.srt 哈希比对一致: sha256={en_hash_after[:16]}…")

    if unload:
        (client if client is not None else OllamaClient(cfg)).unload()
    return metrics


def _spotcheck_indices(n: int, cfg: dict) -> list[int]:
    """均匀抽样下标（确定性）：spotcheck_size 条覆盖全视频。"""
    size = int(cfg["translate"]["spotcheck_size"])
    if size <= 0 or n == 0:
        return []
    if size >= n:
        return list(range(n))
    if size == 1:
        return [n // 2]
    return sorted({round(i * (n - 1) / (size - 1)) for i in range(size)})


def _spotcheck_item(cue: Cue, cache: dict[int, str],
                    cue_terms: dict[int, list[dict]]) -> dict:
    """一条抽检样本：en_lines + zh_lines + 命中术语（人工核对用）。"""
    zh = cache.get(cue.cue_id, "")
    return {"cue_id": cue.cue_id, "en_lines": cue.en_lines,
            "zh_lines": zh.split("\n") if zh else [],
            "terms": cue_terms.get(cue.cue_id, [])}


def write_bilingual_srt_for_video(
    video: str,
    *,
    cfg: dict | None = None,
    refine_dir: Path | None = None,
    subtitle_dir: Path | None = None,
) -> Path:
    """Stage 4 双语分支：读 cues.json + translation.json 缓存写 <video>.srt。

    供 inference.py 接线（R11 只增不改）；translation.json 缺失抛
    FileNotFoundError（R12 降级由调用方处理），部分 cue 缺译文由
    write_bilingual_srt 记漏译警告。
    """
    cfg = cfg if cfg is not None else load_config()
    base_refine = refine_dir if refine_dir is not None else REFINE_DIR
    base_subtitle = subtitle_dir if subtitle_dir is not None else SUBTITLE_DIR
    cache_path = base_refine / video / "translate" / "translation.json"
    if not cache_path.exists():
        raise FileNotFoundError(
            f"translation.json 不存在（3.6 未运行或已降级）: {cache_path}")
    cues_path = base_refine / video / "cues.json"
    with cues_path.open("r", encoding="utf-8") as f:
        cues = [Cue.from_dict(item) for item in json.load(f)]
    cache = _read_cache(cache_path)
    bilingual_path = base_subtitle / f"{video}.srt"
    write_bilingual_srt(cues, cache, bilingual_path, cfg=cfg)
    return bilingual_path


def unload_model(cfg: dict | None = None) -> None:
    """显式卸载翻译模型（§11：翻译是最后一个 Ollama 阶段）。"""
    cfg = cfg if cfg is not None else load_config()
    OllamaClient(cfg).unload()


def main() -> None:
    """CLI：python -m pipeline.translate --video <v> [--force]。"""
    parser = argparse.ArgumentParser(
        description="翻译 runner（M12）：cues.json -> 双语 SRT")
    parser.add_argument("--video", required=True,
                        help="视频名（refine/<video>/cues.json）")
    parser.add_argument("--force", action="store_true",
                        help="清空 translate/ 旧产物后全量重译")
    args = parser.parse_args()
    try:
        process_video(args.video, force=args.force, unload=True)
    except (RuntimeError, FileNotFoundError, ValueError) as exc:
        print(f"错误: {exc}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()
