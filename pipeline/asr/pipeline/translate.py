"""T-027 完整语义单元翻译 runner（单元失败粒度见 T-059）。

一个连续 sentence_id 游程（不可拆分）作为一个 LLM 请求；响应只允许
``unit_id/zh_text``。数字与术语在单元层硬校验后，以确定性锚回映射到源
cue。旧 cue 粒度缓存不会被静默复用。

T-059 失败粒度：单元重试用尽（``compress_max_retries`` + C 档宽容带 1 次）
只写 ``translate/failures.json`` 并继续后续单元，不再上抛中断整作业；未达
systemic 阈值（连续 5 个，或失败 ≥5 个且失败率 >30%）时按 completed_partial
发布（失败单元中文行落该单元 ``en_text`` 英文原文占位）。``failures.json``
的 ``status`` 只在作业跑完时写（``completed_partial``/``systemic``）；单元
失败的中途增量落盘不写该键，避免取消/被杀后的快照宣称终态。非单元级失败
（``srt_missing``/``llm_error`` 前置检查/R3 哈希/最终覆盖/缓存重校验）仍整作业
``translation_failed``；systemic 走 ``translation_systemic``。

T-066 门降级：单元级 ``output_budget``/``prompt_budget`` 不再判失败 ——
``warning`` + ``record_only`` 后跳过该单元（en_text 占位），只记
``translate/degraded.json`` 与 ``metrics.degraded_unit_count``，不进
``failures.json``、不进重试驱动集、不触发 systemic。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

from pipeline.config import REFINE_DIR, SUBTITLE_DIR, load_config
from pipeline.nlp_a import last_glossary_status, resolve_glossary
from pipeline.ollama_client import OllamaClient, OllamaError, check_ready
from pipeline.payload import estimate_tokens
from pipeline.schema import Cue
from pipeline.semantic_units import (
    SEMANTIC_SCHEMA_VERSION,
    SemanticUnit,
    TranslationError,
    build_semantic_units,
    build_source_tokens,
    contract_fingerprint,
    glossary_build_status,
    number_warning_record,
    semantic_coverage,
    unit_line_budget,
    write_number_warnings,
)
from pipeline.srt import write_bilingual_srt
from pipeline.translate_validate import validate_semantic_response

SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "translation.json"

# T-059：unit-failure granularity thresholds (Lead 冻结，不得放宽)。
# K=5 连续失败，或失败单元 ≥5 且失败率 >30% → translation_systemic。
SYSTEMIC_CONSECUTIVE_FAILURES = 5
SYSTEMIC_MIN_FAILED_UNITS = 5
SYSTEMIC_FAILURE_RATE = 0.30


class TranslationSystemicError(TranslationError):
    """T-059：单元失败达 systemic 阈值时的受控失败（不进 TTS/Compress/Render）。

    ``TranslationError.code`` 仍是 ``translation_failed``；本子类只承载
    ``error.code=translation_systemic`` 与同型 marker 文案，供 Runner 在
    ``stage1`` 落失败态。
    """

    code = "translation_systemic"

    def __str__(self) -> str:
        return f"translation_systemic: {Exception.__str__(self)}"


class UnitDegradedError(TranslationError):
    """T-066：单元级预算门降级（``output_budget``/``prompt_budget``）。

    不是失败：``degraded=True`` 且 violations 全为 ``level="warning"`` +
    ``record_only``。单元循环捕获后跳过该单元（en_text 占位），**不进**
    ``failures.json`` 的 ``units[]``/``failed_unit_count``、不进重试驱动集，
    只记 ``units/{id}.json`` 审计、``degraded.json`` 与
    ``metrics.degraded_unit_count``。
    """

    code = "translation_degraded"
    degraded = True


def _load_translation_schema() -> dict:
    with SCHEMA_PATH.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _atomic_json(path: Path, data) -> None:
    """临时文件 + ``os.replace`` 原子发布；异常不残留半截 JSON 或 ``.tmp``。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _fallback_fragment(cue: Cue) -> str:
    """T-059 占位：该 cue 自己的英文原文（用空格 join 后与 ``unit.en_text`` 等价）。"""
    return " ".join(line.strip() for line in cue.en_lines if line.strip())


def _fallback_applied(unit: SemanticUnit) -> dict[int, str]:
    """单元失败时的 ``applied`` 映射：每个源 cue 落该 cue 的英文原文。"""
    return {cue.cue_id: _fallback_fragment(cue) for cue in unit.cues}


def _failure_record(unit: SemanticUnit, error: TranslationError) -> dict:
    """``failures.json`` 单条失败单元记录（DESIGN §5.19 schema）。"""
    retries = error.diagnostics.get("retries")
    return {
        "unit_id": unit.unit_id,
        "status": "failed",
        "violations": list(error.violations),
        "retries": retries if isinstance(retries, int) else 0,
        "fallback_text": unit.en_text,
    }


def _write_failures(path: Path, *, video: str, records: list[dict],
                    status: str | None = None) -> Path:
    """原子落盘 ``translate/failures.json``（仅审计 + §7.10 数据源）。

    ``status`` 只在作业真跑完时写（终态 ``completed_partial``/``systemic``）；
    单元失败中途增量落盘传 ``None``，此时**不写** ``status`` 键 —— 中途取消/
    被杀留下的快照不得宣称终态，服务端以 job.json 状态兜底。
    """
    payload = {
        "schema_version": SEMANTIC_SCHEMA_VERSION,
        "video": video,
        "failed_unit_count": len(records),
        "units": records,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if status is not None:
        payload["status"] = status
    _atomic_json(path, payload)
    return path


def _degrade_unit(unit: SemanticUnit, error: TranslationError, *,
                  units_dir: Path, degraded: list[dict]) -> dict:
    """T-066：预算类门降级 —— 跳过该单元并用 en_text 占位，不判失败。

    复用 T-059 隔离路径的出片语义（单元循环继续、中文行落 ``en_text``、
    ``fallback="en_text"``），但**不写** ``failures.json`` 的 ``units[]``/
    ``failed_unit_count``、不触发 systemic 判定、不进重试驱动集；只落
    ``units/{id}.json`` 审计（``status="degraded"``）与 ``degraded.json``。
    """
    violations = list(error.violations)
    _atomic_json(units_dir / f"{unit.unit_id}.json", {
        **unit.audit_dict(), "status": "degraded",
        "prompt": unit.prompt,
        "raw_output": list(error.diagnostics.get("raw_output") or []),
        "parsed": error.diagnostics.get("parsed"),
        "violations": violations, "retries": 0, "mapping": None,
        # T-056（B）：构建期 term_conflict 消解 warning 只审计。
        "term_warnings": list(unit.term_warnings),
    })
    degraded.append({"unit_id": unit.unit_id, "status": "degraded",
                     "violations": violations, "retries": 0,
                     "fallback_text": unit.en_text})
    return {"status": "degraded", "zh_text": unit.en_text,
            "mapping": {"applied": _fallback_applied(unit),
                        "fallback": "en_text"},
            "violations": violations, "retries": 0,
            "number_warnings": [], "raw_output": [], "parsed": None}


def _read_failures(path: Path) -> dict[str, dict]:
    """只读读取失败单元清单；缺失/损坏一律按空处理，不判失败。"""
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    units = data.get("units") if isinstance(data, dict) else None
    if not isinstance(units, list):
        return {}
    out: dict[str, dict] = {}
    for item in units:
        if isinstance(item, dict) and isinstance(item.get("unit_id"), str):
            out[item["unit_id"]] = item
    return out


def _write_degraded(path: Path, *, video: str, records: list[dict]) -> Path:
    """T-066：原子落盘 ``translate/degraded.json``（降级单元审计，非失败清单）。

    与 ``failures.json`` 分开落盘：降级单元不进 ``units[]``/``failed_unit_count``
    （T-059 契约不变），只供出片重发布按 ``fallback="en_text"`` 占位。
    """
    _atomic_json(path, {
        "schema_version": SEMANTIC_SCHEMA_VERSION,
        "status": "degraded",
        "video": video,
        "degraded_unit_count": len(records),
        "units": records,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    })
    return path


def _read_degraded(path: Path) -> dict[str, dict]:
    """T-066：只读读取降级单元清单（与 ``_read_failures`` 同一容错口径）。"""
    return _read_failures(path)


def _sha256(path: Path) -> str | None:
    if not path.exists():
        return None
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _unit_fingerprint(unit: SemanticUnit) -> str:
    raw = json.dumps(unit.audit_dict(), ensure_ascii=False,
                     sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _persist_number_warnings(translate_dir: Path, records: list[dict]) -> None:
    """T-033：唯一新增审计文件 ``translate/warnings.json``；无告警不落盘。"""
    if not records:
        return
    write_number_warnings(translate_dir / "warnings.json", records=records)


def _read_cache(path: Path) -> tuple[dict, str]:
    if not path.exists():
        return {}, "missing"
    try:
        with path.open("r", encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        return {}, f"invalid:{exc}"
    if not isinstance(data, dict):
        return {}, "invalid:top_level"
    if data.get("schema_version") != SEMANTIC_SCHEMA_VERSION:
        return {}, "legacy_or_incompatible"
    return data, "semantic"


def _cached_results(data: dict, units: list[SemanticUnit], fingerprint: str,
                    cfg: dict) -> tuple[dict[str, dict], list[dict]]:
    """仅重校验同契约的完整单元缓存；旧 cue 缓存永远不进此路径。"""
    if not data:
        return {}, []
    if data.get("contract_fingerprint") != fingerprint:
        return {}, [{"check": "cache_contract",
                     "reason": "缓存契约指纹不匹配，整批重译"}]
    records = data.get("units")
    if not isinstance(records, list):
        return {}, [{"check": "cache_shape", "reason": "units 缓存不是数组"}]
    invalid: list[dict] = []
    by_id: dict[str, dict] = {}
    duplicates: set[str] = set()
    for record in records:
        if not isinstance(record, dict) or not isinstance(record.get("unit_id"), str):
            invalid.append({"check": "cache_shape", "reason": "缓存条目形态非法"})
            continue
        unit_id = record["unit_id"]
        if unit_id in by_id:
            duplicates.add(unit_id)
        by_id[unit_id] = record
    for unit_id in sorted(duplicates):
        invalid.append({"unit_id": unit_id, "check": "cache_duplicate_id",
                        "reason": "缓存 unit_id 重复"})
        by_id.pop(unit_id, None)
    results: dict[str, dict] = {}
    for unit in units:
        record = by_id.get(unit.unit_id)
        if not isinstance(record, dict) or record.get("status") != "ok":
            continue
        if record.get("unit_fingerprint") != _unit_fingerprint(unit):
            invalid.append({"unit_id": unit.unit_id, "check": "cache_unit_fingerprint",
                            "reason": "单元指纹不匹配"})
            continue
        zh_text = record.get("zh_text")
        if not isinstance(zh_text, str) or not zh_text.strip():
            invalid.append({"unit_id": unit.unit_id, "check": "cache_empty",
                            "reason": "缓存译文为空"})
            continue
        response = {"translations": [{"unit_id": unit.unit_id, "zh_text": zh_text}]}
        ok, violations, checked = validate_semantic_response(unit, response, cfg)
        if not ok:
            invalid.append({"unit_id": unit.unit_id, "check": "cache_revalidation",
                            "reason": "缓存未通过 T-027 硬门", "violations": violations})
            continue
        results[unit.unit_id] = {
            "status": "cached", "zh_text": zh_text, "mapping": checked,
            # T-051：重校验得到的 warning 也要留痕，与成功路径同口径。
            "violations": [item for item in violations
                           if item.get("level") == "warning"],
            "retries": 0,
            "number_warnings": [{**warning, "attempt": 1}
                                for warning in (checked.get("number_warnings") or [])],
            "raw_output": [], "parsed": response,
        }
    return results, invalid


# T-052 A4：每成功 N 个单元增量原子落盘一次，避免单单元失败丢全部已过单元。
CACHE_FLUSH_UNITS = 10


def _cache_records(units: list[SemanticUnit],
                   results: dict[str, dict]) -> list[dict]:
    """只收本运行 ``ok`` 与已重校验的 ``cached`` 单元；失败单元永不入缓存。"""
    records: list[dict] = []
    for unit in units:
        result = results.get(unit.unit_id)
        if not isinstance(result, dict) or result.get("status") not in {"ok",
                                                                       "cached"}:
            continue
        zh_text = result.get("zh_text")
        if not isinstance(zh_text, str) or not zh_text.strip():
            continue
        mapping = result.get("mapping")
        if not isinstance(mapping, dict) or not mapping.get("applied"):
            continue
        records.append({
            **unit.audit_dict(), "unit_fingerprint": _unit_fingerprint(unit),
            "zh_text": zh_text, "mapping": mapping, "status": "ok",
        })
    return records


def _write_cache(cache_path: Path, units: list[SemanticUnit],
                 results: dict[str, dict], fingerprint: str) -> int:
    """T-052 A4：把已过单元写成 ``translation.json``（schema 不变、不 bump）。

    条目形状与全量成功路径完全一致（``schema_version`` /
    ``contract_fingerprint`` / ``word_span_convention`` / 每单元
    ``unit_fingerprint`` + ``zh_text`` + ``mapping`` + ``status=ok``）。写入是
    临时文件 + ``os.replace`` 原子替换，不会产生半截 JSON。返回写入条数。
    T-059：另记 ``failed_unit_count``（失败单元永不进缓存，只留计数）。
    """
    if not fingerprint:
        return 0
    records = _cache_records(units, results)
    if not records:
        return 0
    failed = sum(1 for result in results.values()
                 if isinstance(result, dict) and result.get("status") == "failed")
    _atomic_json(cache_path, {
        "schema_version": SEMANTIC_SCHEMA_VERSION,
        "contract_fingerprint": fingerprint,
        "word_span_convention": "half_open",
        "failed_unit_count": failed,
        "units": records,
    })
    return len(records)


def _compress_feedback(unit: SemanticUnit, violations: list[dict],
                       templates_dir: Path | None, cfg: dict, *,
                       overshoot: list[dict] | None = None,
                       previous_zh: str | None = None) -> str:
    base = templates_dir if templates_dir is not None else (
        Path(__file__).resolve().parents[1] / "templates")
    template = (base / "translate_unit_compress.md").read_text(encoding="utf-8")
    # 模板 {{violations}} 只装 error（宽容带 B/C 档信息由下方 overshoot 段承载）。
    lines = "\n".join(
        f"- [{item.get('check')}] {item.get('reason')}"
        for item in violations if item.get("level") == "error")
    terms = "\n".join(
        f"- {term['term']}: policy={term['policy']}, "
        f"required={term['zh'] if term['policy'] == 'translate' else term['term']}"
        for term in unit.terms) or "（无术语）"
    # T-033/T-048v2：cap/soft_cap/line_cap 与 unit_line_budget 同一口径，
    # 不复制行宽 20/1–2 行/宽容带常量。
    budget = unit_line_budget(unit, cfg)
    per_cue = "、".join(f"{cue_id}={cap}" for cue_id, cap
                       in zip(budget["cue_ids"], budget["cue_caps"]))
    per_soft = "、".join(f"{cue_id}={cap}" for cue_id, cap
                        in zip(budget["cue_ids"], budget["cue_soft_caps"]))
    per_line = "、".join(f"{cue_id}={cap}" for cue_id, cap
                        in zip(budget["cue_ids"], budget["cue_line_caps"]))
    exempt = [f"{cue_id}（{duration:.2f}s，按行宽 cap {line_cap} 显示）"
              for cue_id, duration, line_cap, flag
              in zip(budget["cue_ids"], budget["cue_durations"],
                     budget["cue_line_caps"], budget["cue_cps_exempt"])
              if flag]
    # 说明性文字 qwen3:4b 不执行；预算必须写成硬判据（三档口径）。
    constraint = (
        f"字数预算（三档判据）：总字数 ≤ {budget['total_cap']} 是目标；"
        f"总字数 ≤ {budget['total_soft_cap']} 只记 warning（不失败）；"
        f"超过 {budget['total_soft_cap']} 会触发宽容带唯一一次重试；"
        f"超过物理行宽上限 {budget['total_line_cap']} 才整单元失败"
        f"（超一个字即整单元失败只适用于物理行宽 line_cap）。"
        f"每个 cue 片段还必须 ≤ 该 cue 的 cap"
        f"（行宽/语速取小；每行 ≤{budget['zh_max_chars_per_line']}，"
        f"行数合计 {budget['total_lines']}），超出 cap 但 ≤ soft_cap 只记"
        f" warning、仍要尽快压回；"
        f"每 cue cap: {per_cue}；"
        f"每 cue soft_cap: {per_soft}；"
        f"每 cue line_cap: {per_line}；"
        f"超短豁免: {'、'.join(exempt) if exempt else '（无）'}。"
        f"为压进预算宁可省略修饰词、重复主语、语气词，也不得截断、拆单元"
        f"或按 cue 重译。每个 cue 片段必须含中文字符；英文品牌名前必须紧跟"
        f"中文（写成「或YouTube」），不得出现「，YouTube」这类纯英文片段。")
    if overshoot:
        detail = "、".join(
            f"{item['cue_id']}={item['zh_chars']}字（soft_cap "
            f"{item['soft_cap']}，line_cap {item['line_cap']}）"
            for item in overshoot)
        constraint += (
            f"\n本轮是宽容带唯一一次重试：目标每段 ≤ soft_cap，物理上限"
            f" line_cap。已超 cap 的 cue 片段：{detail}。"
            f"请把超限片段的字数压回 soft_cap 以内，不删义、不拆单元。")
    if previous_zh:
        shorten = any(item.get("check") in {
            "zh_line_chars", "zh_cps_tolerance",
            "zh_line_budget_infeasible"} for item in violations)
        instruction = "请直接改写上一轮译文，修正上述未通过项；不要原样重复。"
        if shorten:
            instruction += (
                f" 压到每行 ≤{budget['zh_max_chars_per_line']} 字；"
                "至少删 1 字。")
        constraint += f"\n上一轮译文：{previous_zh}\n{instruction}"
    return unit.prompt + "\n\n" + template.replace(
        "{{violations}}", lines).replace(
        "{{terms_required}}", terms).replace(
        "{{zh_max_chars_per_line}}",
        str(budget["zh_max_chars_per_line"])) + "\n\n" + constraint


def _tolerance_overshoot(violations: list[dict]) -> list[dict]:
    """T-048v2：C 档逐 cue 超额清单（数值全部来自 cue_line_budget）。"""
    return [{"cue_id": item.get("cue_id"),
             "zh_chars": item.get("zh_chars"),
             "soft_cap": item.get("soft_cap"),
             "line_cap": item.get("line_cap")}
            for item in violations
            if item.get("check") == "zh_cps_tolerance"]


def _translate_unit(unit: SemanticUnit, client, cfg: dict, schema: dict,
                    num_predict: int, templates_dir: Path | None) -> dict:
    """同一完整单元至多首调 + compress_max_retries 次整体重试。

    T-048v2：校验通过的 warning 若含 C 档（``retry_recommended``），在既有
    总尝试预算内额外允许 **1 次**整体重试（``tolerance_retries <= 1``）；
    B 档立即返回绝不重试；重试后仍 C 照常发布并保留 warning。
    """
    retries_limit = int(cfg["translate"]["compress_max_retries"])
    prompt = unit.prompt
    raws: list[str] = []
    parsed = None
    all_violations: list[dict] = []
    number_warnings: list[dict] = []
    tolerance_retries = 0
    tolerance_warnings: list[dict] = []
    max_prompt_tokens = int(cfg["llm"]["max_prompt_tokens"])

    def previous_text() -> str | None:
        if not isinstance(parsed, dict):
            return None
        items = parsed.get("translations")
        if not isinstance(items, list) or not items or not isinstance(items[0], dict):
            return None
        text = items[0].get("zh_text")
        return text if isinstance(text, str) and text else None

    for retries in range(retries_limit + 1):
        if retries:
            # T-051：首轮 prompt 预算由调用前门（process_video）检查，这里只
            # 复核重试 prompt，避免同一检查写两遍。
            # T-066：预算超限降级 —— warning + record_only，跳过该单元
            # （en_text 占位），不整作业失败。
            estimated_prompt = estimate_tokens(prompt)
            if estimated_prompt > max_prompt_tokens:
                raise UnitDegradedError(
                    f"{unit.unit_id} 重试 prompt 超预算（降级跳过）",
                    violations=[{
                        "unit_id": unit.unit_id, "check": "prompt_budget",
                        "reason": f"本轮 prompt 估算 {estimated_prompt} > "
                                  f"{max_prompt_tokens}",
                        "level": "warning", "record_only": True}],
                    diagnostics={"unit_id": unit.unit_id,
                                 "estimated_prompt_tokens": estimated_prompt,
                                 "retries": retries, "raw_output": list(raws),
                                 "parsed": parsed})
        try:
            parsed, raw = client.chat_json(prompt, schema, num_predict=num_predict)
        except OllamaError as exc:
            raw = getattr(exc, "raw_output", None)
            if isinstance(raw, str):
                raws.append(raw)
            all_violations.append({
                "unit_id": unit.unit_id, "check": "llm_error",
                "reason": str(exc), "level": "error"})
            parsed = None
        else:
            raws.append(raw)
            estimated = estimate_tokens(raw)
            if estimated > num_predict:
                # T-066：输出预算超限同属降级门（warning + record_only），
                # 跳过该单元并落 en_text 占位，不再耗尽重试后整作业失败。
                raise UnitDegradedError(
                    f"{unit.unit_id} 原始响应超输出预算（降级跳过）",
                    violations=[{
                        "unit_id": unit.unit_id, "check": "output_budget",
                        "reason": f"原始响应估算 {estimated} token > "
                                  f"{num_predict}",
                        "level": "warning", "record_only": True}],
                    diagnostics={"unit_id": unit.unit_id,
                                 "retries": retries, "raw_output": list(raws),
                                 "parsed": parsed})
            else:
                ok, violations, mapping = validate_semantic_response(unit, parsed, cfg)
                if isinstance(mapping, dict):
                    # T-033：数字覆盖告警按 attempt 记入审计，永不驱动重试。
                    number_warnings.extend(
                        {**warning, "attempt": retries + 1}
                        for warning in (mapping.get("number_warnings") or []))
                if ok:
                    warning_items = [item for item in violations
                                     if item.get("level") == "warning"]
                    tolerance_warnings = [
                        item for item in warning_items
                        if item.get("check") == "zh_cps_tolerance"]
                    tier_c = any(item.get("retry_recommended")
                                 for item in tolerance_warnings)
                    if (tier_c and tolerance_retries < 1
                            and retries < retries_limit):
                        # 宽容带唯一一次重试：与 compress_max_retries 共享预算。
                        tolerance_retries += 1
                        all_violations.extend(tolerance_warnings)
                        prompt = _compress_feedback(
                            unit, tolerance_warnings, templates_dir, cfg,
                            overshoot=_tolerance_overshoot(tolerance_warnings),
                            previous_zh=previous_text())
                        continue
                    # T-051：成功路径把全部 warning（zh_cps_tolerance/
                    # language_purity/cps_exempt/term_policy）写进单元审计。
                    return {"status": "ok",
                            "zh_text": parsed["translations"][0]["zh_text"],
                            "mapping": mapping, "violations": warning_items,
                            "retries": retries,
                            "tolerance_retries": tolerance_retries,
                            "tolerance_warnings": tolerance_warnings,
                            "number_warnings": number_warnings,
                            "raw_output": raws, "parsed": parsed}
                all_violations.extend(violations)
        if retries < retries_limit:
            prompt = _compress_feedback(
                unit, all_violations, templates_dir, cfg,
                previous_zh=previous_text())
    raise TranslationError(
        f"{unit.unit_id} 未通过完整单元硬门（整体重试 {retries_limit} 次上限）",
        violations=all_violations,
        diagnostics={"unit_id": unit.unit_id, "raw_output": raws,
                     "parsed": parsed, "retries": retries,
                     "tolerance_retries": tolerance_retries,
                     "number_warnings": number_warnings})


def _publish_bilingual(cues: list[Cue], applied: dict[int, str], path: Path,
                       cfg: dict) -> dict:
    """先写同目录临时文件并校验，再原子发布；失败不留下新双语 SRT。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".translate.tmp")
    try:
        stats = write_bilingual_srt(cues, applied, temporary, cfg=cfg)
        if stats.get("missing"):
            # 缺译仍是硬门；行宽/行数超限只记录在 stats 与审计中，
            # 由 SRT 端合并显示，不再中止整个作业。
            raise TranslationError("双语 SRT 仍有缺译", violations=[
                {"unit_id": None, "check": "srt_missing",
                 "reason": f"SRT 统计 {stats}", "level": "error"}])
        os.replace(temporary, path)
        return stats
    finally:
        if temporary.exists():
            temporary.unlink()


def _failure_audit(path: Path, *, video: str, units: list[SemanticUnit],
                   coverage: dict, unit_audits: list[dict], cache_status: str,
                   error: TranslationError, started: float,
                   cache_written: bool = False,
                   bilingual_published: bool = False) -> dict:
    audit = {
        "schema_version": SEMANTIC_SCHEMA_VERSION,
        "status": "failed",
        "video": video,
        # T-059：systemic 用 translation_systemic，其余仍 translation_failed。
        "error": {"code": getattr(error, "code", "translation_failed"),
                  "message": str(error),
                  "audit_path": str(path.resolve())},
        "word_span_convention": "half_open",
        "source_coverage": coverage,
        "units": [unit.audit_dict() for unit in units],
        "unit_audits": unit_audits,
        "violations": error.violations,
        "diagnostics": error.diagnostics,
        "cache_status": cache_status,
        "cache_written": cache_written,
        "bilingual_published": bilingual_published,
        "seconds": round(time.perf_counter() - started, 3),
    }
    _atomic_json(path, audit)
    error.audit_path = str(path.resolve())
    return audit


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
    """完整单元翻译、校验、确定性回映射、缓存与原子双语发布。"""
    cfg = cfg if cfg is not None else load_config()
    started = time.perf_counter()
    base_refine = refine_dir if refine_dir is not None else REFINE_DIR
    base_subtitle = subtitle_dir if subtitle_dir is not None else SUBTITLE_DIR
    video_refine_dir = base_refine / video
    translate_dir = video_refine_dir / "translate"
    units_dir = translate_dir / "units"
    cache_path = translate_dir / "translation.json"
    failure_path = translate_dir / "failure.json"
    failures_path = translate_dir / "failures.json"
    degraded_path = translate_dir / "degraded.json"
    cues_path = video_refine_dir / "cues.json"
    en_srt_path = base_subtitle / f"{video}.en.srt"
    bilingual_path = base_subtitle / f"{video}.srt"
    units: list[SemanticUnit] = []
    coverage: dict = {}
    unit_audits: list[dict] = []
    cache_status = "not_loaded"
    cache_written = False
    bilingual_published = False
    active_client = client
    # T-052 A4：部分成功缓存所需的运行态（异常路径也要读到，故在 try 外声明）。
    results: dict[str, dict] = {}
    fingerprint = ""
    ok_translated = 0
    flushed_ok = 0
    # T-059：单元失败隔离状态。每次失败落盘后立即求值 systemic 阈值，
    # 连续计数在任一单元成功（含 cached）后清零。
    failed_units: list[dict] = []
    consecutive_failures = 0
    # T-066：预算门降级单元（不进 failures.json，只落 degraded.json/metrics）。
    degraded_units: list[dict] = []

    def flush_ok_cache(ok_count: int) -> int:
        """增量落盘已过单元；无新增则不动既有有效缓存（best effort）。"""
        nonlocal cache_written, flushed_ok
        if ok_count <= flushed_ok:
            return 0
        try:
            written = _write_cache(cache_path, units, results, fingerprint)
        except OSError as exc:
            print(f"警告: 部分成功缓存落盘失败: {exc}")
            return 0
        if not written:
            return 0
        cache_written = True
        flushed_ok = ok_count
        print(f"[translate] 已过单元增量落盘: {written} 条"
              f"（本运行新译 {ok_count}，累计已过 {written}）")
        return written

    try:
        retries_limit = cfg["translate"]["compress_max_retries"]
        if isinstance(retries_limit, bool) or not isinstance(retries_limit, int) \
                or retries_limit < 0:
            raise ValueError("translate.compress_max_retries 必须为非负整数")
        num_predict = int(cfg["llm"]["num_predict_translate"])
        max_prompt_tokens = int(cfg["llm"]["max_prompt_tokens"])
        if num_predict <= 0 or max_prompt_tokens <= 0:
            raise ValueError("llm.num_predict_translate/max_prompt_tokens 必须为正数")
        with cues_path.open("r", encoding="utf-8") as handle:
            cues = [Cue.from_dict(item) for item in json.load(handle)]
        annotations_path = video_refine_dir / "annotations.json"
        annotations = None
        if annotations_path.exists():
            with annotations_path.open("r", encoding="utf-8") as handle:
                annotations = json.load(handle)
        source_tokens, coverage = build_source_tokens(cues, annotations)
        # T-056：术语表=可选资源，resolve_glossary 恒宽容（缺表/坏表整门跳过）。
        glossary = resolve_glossary(
            video, courses_path=courses_path, glossary_dir=glossary_dir)
        glossary_status = last_glossary_status()
        units = build_semantic_units(
            cues, glossary, cfg, annotations=annotations,
            courses_path=courses_path, templates_dir=templates_dir)
        if glossary_status == "loaded" and glossary_build_status() == "invalid":
            # T-056（D）：用户自建表 surfaces 构建失败 -> 跳过术语门，记 invalid。
            glossary_status = "invalid"
        coverage = semantic_coverage(units, source_tokens, cues)
        fingerprint = contract_fingerprint(units, cfg)
        _atomic_json(translate_dir / "units.json", {
            "schema_version": SEMANTIC_SCHEMA_VERSION,
            "word_span_convention": "half_open",
            "contract_fingerprint": fingerprint,
            "source_tokens": source_tokens,
            "source_coverage": coverage,
            "units": [unit.audit_dict() for unit in units],
        })
        if force and translate_dir.exists():
            # 保留刚写的本运行单元清单，只清除旧缓存/审计/指标。
            for child in translate_dir.iterdir():
                if child.name == "units.json":
                    continue
                if child.is_dir():
                    shutil.rmtree(child)
                else:
                    child.unlink()
            cache_status = "force_cleared"
            cache_data = {}
        else:
            cache_data, cache_status = _read_cache(cache_path)
        cached, invalid_cache = _cached_results(cache_data, units, fingerprint, cfg)
        if invalid_cache:
            _atomic_json(translate_dir / "cache_revalidation.json", {
                "status": "rejected", "items": invalid_cache})
        pending = [unit for unit in units if unit.unit_id not in cached]
        print(f"[translate] {video}: {len(cues)} cue / {len(units)} 完整单元"
              f"（待翻译 {len(pending)}，已重校验缓存 {len(cached)}）")
        if active_client is None and pending:
            try:
                check_ready(cfg)
                active_client = OllamaClient(cfg)
            except (RuntimeError, ValueError) as exc:
                raise TranslationError(f"翻译前置检查失败: {exc}", violations=[
                    {"unit_id": None, "check": "llm_error",
                     "reason": str(exc), "level": "error"}]) from exc
        schema = _load_translation_schema()
        calls_before = active_client.calls if active_client is not None else 0
        retries_before = active_client.retries if active_client is not None else 0
        for unit in units:
            if unit.unit_id in cached:
                result = cached[unit.unit_id]
                consecutive_failures = 0
            else:
                try:
                    estimated = estimate_tokens(unit.prompt)
                    if estimated > max_prompt_tokens:
                        # T-066：整单元 prompt 预算超限降级（warning +
                        # record_only，跳过该单元），不再整作业失败。
                        raise UnitDegradedError(
                            f"{unit.unit_id} 完整单元超 prompt 预算（降级跳过）",
                            violations=[{
                                "unit_id": unit.unit_id,
                                "check": "prompt_budget",
                                "reason": f"估算 {estimated} > {max_prompt_tokens}",
                                "level": "warning", "record_only": True}],
                            diagnostics={"unit_id": unit.unit_id,
                                         "estimated_prompt_tokens": estimated})
                    result = _translate_unit(
                        unit, active_client, cfg, schema, num_predict, templates_dir)
                except UnitDegradedError as exc:
                    # T-066：降级单元跳过（en_text 占位），不计失败、
                    # 不写 failures.json、不进 systemic 判定、不进重试驱动集。
                    result = _degrade_unit(
                        unit, exc, units_dir=units_dir, degraded=degraded_units)
                    consecutive_failures = 0
                    print(f"警告: {unit.unit_id} 预算门降级（已跳过，en_text "
                          f"占位）: {exc.violations[0].get('check') if exc.violations else ''}")
                except TranslationError as exc:
                    # T-059：单元级失败只落盘并继续，不再上抛中断整作业。
                    diagnostic = exc.diagnostics
                    _persist_number_warnings(translate_dir, [
                        number_warning_record(unit.unit_id, warning.get("attempt", 1),
                                              warning)
                        for warning in diagnostic.get("number_warnings") or []])
                    _atomic_json(units_dir / f"{unit.unit_id}.json", {
                        **unit.audit_dict(), "status": "failed",
                        "prompt": unit.prompt, "raw_output": diagnostic.get("raw_output", []),
                        "parsed": diagnostic.get("parsed"),
                        "violations": exc.violations, "retries": diagnostic.get("retries", 0),
                        "mapping": None,
                        # T-056（B）：构建期 term_conflict 消解 warning 只审计。
                        "term_warnings": list(unit.term_warnings),
                    })
                    unit_audits.append({"unit_id": unit.unit_id, "status": "failed"})
                    record = _failure_record(unit, exc)
                    failed_units.append(record)
                    consecutive_failures += 1
                    # 中途增量落盘：不写 status（作业可能随时被取消/被杀，
                    # 快照不得宣称终态）；终态只在跑完后写。
                    _write_failures(failures_path, video=video,
                                    records=failed_units)
                    # 出片语义：中文行落该单元 en_text 英文原文占位。
                    result = {
                        "status": "failed", "zh_text": unit.en_text,
                        "mapping": {"applied": _fallback_applied(unit),
                                    "fallback": "en_text"},
                        "violations": [], "retries": record["retries"],
                        "number_warnings": [], "raw_output": [], "parsed": None,
                    }
                    # 先记入运行态，systemic 中断时 translation.json 的
                    # failed_unit_count 与本次失败数一致。
                    results[unit.unit_id] = result
                    failed_total = len(failed_units)
                    if (consecutive_failures >= SYSTEMIC_CONSECUTIVE_FAILURES
                            or (failed_total >= SYSTEMIC_MIN_FAILED_UNITS
                                and failed_total / len(units)
                                > SYSTEMIC_FAILURE_RATE)):
                        # 阈值冻结：落 systemic 清单后受控失败，不进 TTS/Compress/Render。
                        _write_failures(failures_path, video=video,
                                        records=failed_units, status="systemic")
                        raise TranslationSystemicError(
                            f"{failed_total}/{len(units)} 个单元失败"
                            f"（连续 {consecutive_failures}；阈值 K="
                            f"{SYSTEMIC_CONSECUTIVE_FAILURES} 或 ≥"
                            f"{SYSTEMIC_MIN_FAILED_UNITS} 且失败率 >"
                            f"{SYSTEMIC_FAILURE_RATE:.0%}）",
                            violations=[item for entry in failed_units
                                        for item in entry["violations"]],
                            diagnostics={
                                "failed_unit_count": failed_total,
                                "units_total": len(units),
                                "consecutive_failures": consecutive_failures,
                                "failures_path": str(failures_path.resolve()),
                            }) from exc
                else:
                    consecutive_failures = 0
                    _atomic_json(units_dir / f"{unit.unit_id}.json", {
                        **unit.audit_dict(), "status": "ok", "prompt": unit.prompt,
                        "raw_output": result["raw_output"], "parsed": result["parsed"],
                        "violations": result.get("violations", []),
                        "retries": result["retries"],
                        "tolerance_retries": result.get("tolerance_retries", 0),
                        "mapping": result["mapping"],
                        # T-056（B）：同点/嵌套命中消解 warning（不消耗重试预算）。
                        "term_warnings": list(unit.term_warnings),
                    })
            results[unit.unit_id] = result
            unit_audits.append({"unit_id": unit.unit_id, "status": result["status"],
                                "retries": result["retries"]})
            if result["status"] == "cached":
                _atomic_json(units_dir / f"{unit.unit_id}.json", {
                    **unit.audit_dict(), "status": "cached", "prompt": unit.prompt,
                    "raw_output": [], "parsed": result["parsed"],
                    "violations": result.get("violations", []),
                    "retries": 0, "mapping": result["mapping"],
                    "term_warnings": list(unit.term_warnings),
                })
            if result["status"] == "ok":
                ok_translated += 1
                if ok_translated - flushed_ok >= CACHE_FLUSH_UNITS:
                    # T-052 A4：每 10 个成功单元增量落盘，失败时前面的单元不丢。
                    flush_ok_cache(ok_translated)
        # T-066：降级单元清单（原子落盘，仅审计 + 重发布占位依据）；本次无
        # 降级则清掉上一轮清单，避免旧账。
        if degraded_units:
            _write_degraded(degraded_path, video=video, records=degraded_units)
        elif degraded_path.exists():
            try:
                degraded_path.unlink()
            except OSError as exc:
                print(f"警告: 清理旧的 degraded.json 失败: {exc}")
        applied: dict[int, str] = {}
        for unit in units:
            applied.update(results[unit.unit_id]["mapping"]["applied"])
        _persist_number_warnings(translate_dir, [
            number_warning_record(unit.unit_id, warning["attempt"], warning)
            for unit in units
            for warning in results[unit.unit_id].get("number_warnings", [])])
        if set(applied) != {cue.cue_id for cue in cues} or any(
                not str(zh).strip() for zh in applied.values()):
            raise TranslationError("最终 cue 译文覆盖不完整", violations=[
                {"unit_id": None, "check": "missing_translation",
                 "reason": "存在缺译或空译文", "level": "error"}])
        # T-052 A4：全量成功仍用同一 ``_write_cache`` 写满；若本运行所有单元
        # 都来自重校验缓存（无新增），不重写既有有效缓存。T-059：有失败单元
        # 时也必须重写，保证 ``failed_unit_count`` 与本次运行一致。
        if ok_translated > flushed_ok or not cache_path.exists() or failed_units:
            _write_cache(cache_path, units, results, fingerprint)
            flushed_ok = ok_translated
        cache_written = True
        en_hash_before = _sha256(en_srt_path)
        srt_stats = _publish_bilingual(cues, applied, bilingual_path, cfg)
        bilingual_published = True
        en_hash_after = _sha256(en_srt_path)
        if en_hash_before is None:
            print(f"警告: en.srt 不存在，跳过 R3 哈希比对: {en_srt_path}")
        elif en_hash_before != en_hash_after:
            raise TranslationError("R3 违规：翻译修改了 en.srt", violations=[
                {"unit_id": None, "check": "english_hash",
                 "reason": str(en_srt_path), "level": "error"}])
        else:
            print(f"R3 en.srt 哈希比对一致: sha256={en_hash_after[:16]}…")
        seconds = time.perf_counter() - started
        metrics = {
            "video": video, "schema_version": SEMANTIC_SCHEMA_VERSION,
            "run_id": time.strftime("%Y%m%dT%H%M%S", time.localtime()),
            "units_total": len(units),
            "units_cached": sum(result["status"] == "cached" for result in results.values()),
            "units_translated": len(pending),
            "blocks_total": len(units), "blocks_cached": len(cached),
            "blocks_translated": len(pending),
            "llm_calls": (active_client.calls - calls_before) if active_client else 0,
            "llm_retries": (active_client.retries - retries_before) if active_client else 0,
            "compress_retry_units": sum(result["retries"] for result in results.values()),
            # T-048v2：宽容带重试次数（≤1/单元）与 B/C 档 warning cue 数。
            "tolerance_retry_units": sum(
                result.get("tolerance_retries", 0) for result in results.values()),
            "tolerance_warn_cues": sum(
                sum(1 for item in result.get("tolerance_warnings", [])
                    if item.get("check") == "zh_cps_tolerance")
                for result in results.values()),
            # T-051：语言纯度告警条数与整单元 TLD/缩写放行单元数（仅审计，
            # 不新增 schema 键）。
            "language_purity_cues": sum(
                sum(1 for item in result.get("violations", [])
                    if item.get("check") == "language_purity")
                for result in results.values()),
            "tld_passthrough_units": sum(
                1 for result in results.values()
                if any(item.get("check") == "language_purity"
                       and item.get("passthrough")
                       for item in result.get("violations", []))),
            "unresolved_cues": 0, "unresolved_list": [], "missing_cues": 0,
            "invalid_cues": 0, "term_units": sum(bool(unit.terms) for unit in units),
            # T-056：术语门是可选资源。loaded/missing/unmapped/invalid 只审计，
            # 非 loaded 表示术语门整链跳过（由 resolve_glossary 打 warning）；
            # term_conflict 命中消解 warning 条数同样只记录，不消耗重试预算。
            "glossary_status": glossary_status,
            "term_conflict_warnings": sum(
                len(unit.term_warnings) for unit in units),
            "zh_merged_over_budget": srt_stats["zh_merged_over_budget"],
            # T-059/T-060：部分完成 = 作业终态 completed_partial（7 值枚举之一，
            # failed_unit_count>0），成功单元正常发布，失败单元落 en_text 占位。
            "failed_unit_count": len(failed_units),
            # T-066：预算门降级（跳过 + en_text 占位）单元数，只审计。
            "degraded_unit_count": len(degraded_units),
            "cache_status": cache_status, "seconds": round(seconds, 2),
        }
        _atomic_json(translate_dir / "metrics.json", metrics)
        cue_terms = {cid: terms for unit in units
                     for cid, terms in unit.terms_by_cue.items()}
        _atomic_json(translate_dir / "spotcheck.json", [
            _spotcheck_item(cues[index], applied, cue_terms)
            for index in _spotcheck_indices(len(cues), cfg)])
        print(f"[translate] 指标: 完整单元 {len(units)}"
              f"（缓存 {metrics['units_cached']}/翻译 {len(pending)}），"
              f"LLM 调用 {metrics['llm_calls']}，"
              f"整体重试 {metrics['compress_retry_units']}，"
              f"宽容带重试 {metrics['tolerance_retry_units']}，"
              f"宽容带 warning {metrics['tolerance_warn_cues']}，"
              f"术语门 {metrics['glossary_status']}"
              f"（冲突 warning {metrics['term_conflict_warnings']}），"
              f"失败单元 {metrics['failed_unit_count']}，"
              f"降级单元 {metrics['degraded_unit_count']}，"
              f"耗时 {seconds:.1f}s")
        if failed_units:
            # T-059：部分完成 —— 末行 marker 供 Runner 读取 failed_unit_count。
            _write_failures(failures_path, video=video, records=failed_units,
                            status="completed_partial")
            print(f"translation_partial: failed={len(failed_units)}; "
                  f"failures={failures_path.resolve()}")
        elif failures_path.exists():
            # 本次全部单元通过：清掉上一轮清单，避免 GET /failures 报旧账。
            try:
                failures_path.unlink()
            except OSError as exc:
                print(f"警告: 清理旧的 failures.json 失败: {exc}")
        return metrics
    except TranslationError as exc:
        if getattr(exc, "code", "translation_failed") == "translation_systemic":
            # T-059 冻结契约：stderr 首行 ``translation_systemic: <msg>;
            # failures=<failures.json 绝对路径>``。清单与 status 已在判定处
            # 逐条落盘，这里只补首行；failure.json 的 audit 路径仍记在
            # ``error.audit_path``。
            print(f"{exc}; failures="
                  f"{exc.diagnostics.get('failures_path', failures_path.resolve())}",
                  file=sys.stderr)
        # T-052 A4：失败前把已过单元再落一次，重跑只译失败及后续单元。
        flush_ok_cache(ok_translated)
        _failure_audit(failure_path, video=video, units=units, coverage=coverage,
                       unit_audits=unit_audits, cache_status=cache_status,
                       error=exc, started=started, cache_written=cache_written,
                       bilingual_published=bilingual_published)
        raise
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        flush_ok_cache(ok_translated)
        wrapped = TranslationError(str(exc), violations=[
            {"unit_id": None, "check": "translation_input",
             "reason": str(exc), "level": "error"}])
        _failure_audit(failure_path, video=video, units=units, coverage=coverage,
                       unit_audits=unit_audits, cache_status=cache_status,
                       error=wrapped, started=started, cache_written=cache_written,
                       bilingual_published=bilingual_published)
        raise wrapped from exc
    finally:
        # T-052 A4：中断/取消/KeyboardInterrupt 等非受控退出也保留已过单元。
        flush_ok_cache(ok_translated)
        if unload:
            try:
                (active_client if active_client is not None else OllamaClient(cfg)).unload()
            except (RuntimeError, ValueError, OSError) as exc:
                print(f"警告: 翻译模型卸载失败: {exc}")


def _spotcheck_indices(count: int, cfg: dict) -> list[int]:
    size = int(cfg["translate"]["spotcheck_size"])
    if size <= 0 or count == 0:
        return []
    if size >= count:
        return list(range(count))
    if size == 1:
        return [count // 2]
    return sorted({round(index * (count - 1) / (size - 1))
                   for index in range(size)})


def _spotcheck_item(cue: Cue, applied: dict[int, str],
                    cue_terms: dict[int, list[dict]]) -> dict:
    return {"cue_id": cue.cue_id, "en_lines": cue.en_lines,
            "zh_lines": applied[cue.cue_id].split("\n"),
            "terms": cue_terms.get(cue.cue_id, [])}


def write_bilingual_srt_for_video(
    video: str,
    *,
    cfg: dict | None = None,
    refine_dir: Path | None = None,
    subtitle_dir: Path | None = None,
    courses_path: Path | None = None,
    glossary_dir: Path | None = None,
    templates_dir: Path | None = None,
) -> Path:
    """只从通过重校验的 T-027 完整单元缓存发布双语 SRT。

    T-059：缓存里没有的单元只允许由 ``translate/failures.json`` 的失败清单
    兜底（中文行落该单元 ``en_text`` 英文原文占位）；T-066：预算门降级单元
    由 ``translate/degraded.json`` 同口径兜底；两者都缺的单元仍是
    ``cache_revalidation`` 硬失败。
    """
    cfg = cfg if cfg is not None else load_config()
    base_refine = refine_dir if refine_dir is not None else REFINE_DIR
    base_subtitle = subtitle_dir if subtitle_dir is not None else SUBTITLE_DIR
    video_refine = base_refine / video
    cache_path = video_refine / "translate" / "translation.json"
    if not cache_path.exists():
        raise TranslationError("translation.json 不存在")
    with (video_refine / "cues.json").open("r", encoding="utf-8") as handle:
        cues = [Cue.from_dict(item) for item in json.load(handle)]
    annotations_path = video_refine / "annotations.json"
    annotations = None
    if annotations_path.exists():
        with annotations_path.open("r", encoding="utf-8") as handle:
            annotations = json.load(handle)
    glossary = resolve_glossary(
        video, courses_path=courses_path, glossary_dir=glossary_dir)
    units = build_semantic_units(
        cues, glossary, cfg, annotations=annotations,
        courses_path=courses_path, templates_dir=templates_dir)
    fingerprint = contract_fingerprint(units, cfg)
    data, status = _read_cache(cache_path)
    if status != "semantic":
        raise TranslationError(
            f"旧 cue 缓存或损坏缓存不可发布: {cache_path}",
            violations=[{"unit_id": None, "check": "cache_contract",
                         "reason": status, "level": "error"}])
    cached, invalid = _cached_results(data, units, fingerprint, cfg)
    failures = _read_failures(video_refine / "translate" / "failures.json")
    # T-066：预算门降级单元（不进 failures.json）同样按 en_text 占位重发布。
    degraded = _read_degraded(video_refine / "translate" / "degraded.json")
    fallback = {unit.unit_id: _fallback_applied(unit) for unit in units
                if unit.unit_id not in cached
                and (isinstance(failures.get(unit.unit_id), dict)
                     or isinstance(degraded.get(unit.unit_id), dict))}
    unresolved = len(units) - len(cached) - len(fallback)
    if invalid or unresolved:
        raise TranslationError("完整单元缓存未通过重校验", violations=[
            {"unit_id": None, "check": "cache_revalidation",
             "reason": f"拒绝 {len(invalid)} 项，有效 {len(cached)}/{len(units)}，"
                       f"失败/降级清单占位 {len(fallback)} 项",
             "level": "error"}])
    applied: dict[int, str] = {}
    for unit in units:
        if unit.unit_id in cached:
            applied.update(cached[unit.unit_id]["mapping"]["applied"])
        else:
            applied.update(fallback[unit.unit_id])
    path = base_subtitle / f"{video}.srt"
    _publish_bilingual(cues, applied, path, cfg)
    return path


def unload_model(cfg: dict | None = None) -> None:
    cfg = cfg if cfg is not None else load_config()
    OllamaClient(cfg).unload()


def main() -> None:
    parser = argparse.ArgumentParser(description="T-027 完整语义单元翻译")
    parser.add_argument("--video", required=True)
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        process_video(args.video, force=args.force, unload=True)
    except TranslationError as exc:
        # T-059：systemic 的 marker 已由 process_video 写在 stderr 首行，这里
        # 不再追加 translation_failed 行（保持首行可直接识别）。
        if getattr(exc, "code", "translation_failed") != "translation_systemic":
            print(f"translation_failed: {exc}; audit={exc.audit_path}",
                  file=sys.stderr)
        raise SystemExit(1)
    except (OSError, ValueError) as exc:
        print(f"translation_failed: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
