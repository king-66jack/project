"""T-027 完整语义单元翻译 runner。

一个连续 sentence_id 游程（不可拆分）作为一个 LLM 请求；响应只允许
``unit_id/zh_text``。数字与术语在单元层硬校验后，以确定性锚回映射到源
cue。任何缺译、超预算、不可映射或缓存契约不一致都受控失败，不写空串
缓存、不发布部分双语 SRT。旧 cue 粒度缓存不会被静默复用。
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
from pipeline.nlp_a import resolve_glossary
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
    number_warning_record,
    semantic_coverage,
    unit_line_budget,
    write_number_warnings,
)
from pipeline.srt import write_bilingual_srt
from pipeline.translate_validate import validate_semantic_response

SCHEMA_PATH = Path(__file__).resolve().parent / "schemas" / "translation.json"


def _load_translation_schema() -> dict:
    with SCHEMA_PATH.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _atomic_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(temporary, path)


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
            "violations": [], "retries": 0,
            "number_warnings": [{**warning, "attempt": 1}
                                for warning in (checked.get("number_warnings") or [])],
            "raw_output": [], "parsed": response,
        }
    return results, invalid


def _compress_feedback(unit: SemanticUnit, violations: list[dict],
                       templates_dir: Path | None, cfg: dict) -> str:
    base = templates_dir if templates_dir is not None else (
        Path(__file__).resolve().parents[1] / "templates")
    template = (base / "translate_unit_compress.md").read_text(encoding="utf-8")
    lines = "\n".join(
        f"- [{item.get('check')}] {item.get('reason')}"
        for item in violations if item.get("level") == "error")
    terms = "\n".join(
        f"- {term['term']}: policy={term['policy']}, "
        f"required={term['zh'] if term['policy'] == 'translate' else term['term']}"
        for term in unit.terms) or "（无术语）"
    # T-033：字数上限与 unit_line_budget 同一口径，不复制 22/1–2 行常量。
    budget = unit_line_budget(unit, cfg)
    constraint = (
        f"字数预算：本单元中文总字数 ≤ {budget['total_cap']}"
        f"（每行 ≤{budget['zh_max_chars_per_line']}，"
        f"行数合计 {budget['total_lines']}）")
    return unit.prompt + "\n\n" + template.replace("{{violations}}", lines).replace(
        "{{terms_required}}", terms) + "\n\n" + constraint


def _translate_unit(unit: SemanticUnit, client, cfg: dict, schema: dict,
                    num_predict: int, templates_dir: Path | None) -> dict:
    """同一完整单元至多首调 + compress_max_retries 次整体重试。"""
    retries_limit = int(cfg["translate"]["compress_max_retries"])
    prompt = unit.prompt
    raws: list[str] = []
    parsed = None
    all_violations: list[dict] = []
    number_warnings: list[dict] = []
    max_prompt_tokens = int(cfg["llm"]["max_prompt_tokens"])
    for retries in range(retries_limit + 1):
        estimated_prompt = estimate_tokens(prompt)
        if estimated_prompt > max_prompt_tokens:
            all_violations.append({
                "unit_id": unit.unit_id, "check": "prompt_budget",
                "reason": f"本轮 prompt 估算 {estimated_prompt} > {max_prompt_tokens}",
                "level": "error"})
            break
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
                all_violations.append({
                    "unit_id": unit.unit_id, "check": "output_budget",
                    "reason": f"原始响应估算 {estimated} token > {num_predict}",
                    "level": "error"})
            else:
                ok, violations, mapping = validate_semantic_response(unit, parsed, cfg)
                if isinstance(mapping, dict):
                    # T-033：数字覆盖告警按 attempt 记入审计，永不驱动重试。
                    number_warnings.extend(
                        {**warning, "attempt": retries + 1}
                        for warning in (mapping.get("number_warnings") or []))
                if ok:
                    return {"status": "ok", "zh_text": parsed["translations"][0]["zh_text"],
                            "mapping": mapping, "violations": [], "retries": retries,
                            "number_warnings": number_warnings,
                            "raw_output": raws, "parsed": parsed}
                all_violations.extend(violations)
        if retries < retries_limit:
            prompt = _compress_feedback(unit, all_violations, templates_dir, cfg)
    raise TranslationError(
        f"{unit.unit_id} 未通过完整单元硬门（整体重试 {retries_limit} 次上限）",
        violations=all_violations,
        diagnostics={"unit_id": unit.unit_id, "raw_output": raws,
                     "parsed": parsed, "retries": retries,
                     "number_warnings": number_warnings})


def _publish_bilingual(cues: list[Cue], applied: dict[int, str], path: Path,
                       cfg: dict) -> dict:
    """先写同目录临时文件并校验，再原子发布；失败不留下新双语 SRT。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".translate.tmp")
    try:
        stats = write_bilingual_srt(cues, applied, temporary, cfg=cfg)
        if stats.get("missing") or stats.get("zh_merged_over_budget"):
            raise TranslationError("双语 SRT 仍有缺译或超预算", violations=[
                {"unit_id": None, "check": "srt_budget",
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
        "error": {"code": "translation_failed", "message": str(error),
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
        glossary = resolve_glossary(
            video, courses_path=courses_path, glossary_dir=glossary_dir, strict=True)
        units = build_semantic_units(
            cues, glossary, cfg, annotations=annotations,
            courses_path=courses_path, templates_dir=templates_dir)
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
        results: dict[str, dict] = {}
        for unit in units:
            if unit.unit_id in cached:
                result = cached[unit.unit_id]
            else:
                estimated = estimate_tokens(unit.prompt)
                if estimated > max_prompt_tokens:
                    raise TranslationError(
                        f"{unit.unit_id} 完整单元超 prompt 预算",
                        violations=[{"unit_id": unit.unit_id,
                                     "check": "prompt_budget",
                                     "reason": f"估算 {estimated} > {max_prompt_tokens}",
                                     "level": "error"}],
                        diagnostics={"unit_id": unit.unit_id,
                                     "estimated_prompt_tokens": estimated})
                try:
                    result = _translate_unit(
                        unit, active_client, cfg, schema, num_predict, templates_dir)
                except TranslationError as exc:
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
                    })
                    unit_audits.append({"unit_id": unit.unit_id, "status": "failed"})
                    raise
                _atomic_json(units_dir / f"{unit.unit_id}.json", {
                    **unit.audit_dict(), "status": "ok", "prompt": unit.prompt,
                    "raw_output": result["raw_output"], "parsed": result["parsed"],
                    "violations": [], "retries": result["retries"],
                    "mapping": result["mapping"],
                })
            results[unit.unit_id] = result
            unit_audits.append({"unit_id": unit.unit_id, "status": result["status"],
                                "retries": result["retries"]})
            if result["status"] == "cached":
                _atomic_json(units_dir / f"{unit.unit_id}.json", {
                    **unit.audit_dict(), "status": "cached", "prompt": unit.prompt,
                    "raw_output": [], "parsed": result["parsed"], "violations": [],
                    "retries": 0, "mapping": result["mapping"],
                })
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
        _atomic_json(cache_path, {
            "schema_version": SEMANTIC_SCHEMA_VERSION,
            "contract_fingerprint": fingerprint,
            "word_span_convention": "half_open",
            "units": [{
                **unit.audit_dict(), "unit_fingerprint": _unit_fingerprint(unit),
                "zh_text": results[unit.unit_id]["zh_text"],
                "mapping": results[unit.unit_id]["mapping"], "status": "ok",
            } for unit in units],
        })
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
            "unresolved_cues": 0, "unresolved_list": [], "missing_cues": 0,
            "invalid_cues": 0, "term_units": sum(bool(unit.terms) for unit in units),
            "zh_merged_over_budget": srt_stats["zh_merged_over_budget"],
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
              f"整体重试 {metrics['compress_retry_units']}，耗时 {seconds:.1f}s")
        return metrics
    except TranslationError as exc:
        _failure_audit(failure_path, video=video, units=units, coverage=coverage,
                       unit_audits=unit_audits, cache_status=cache_status,
                       error=exc, started=started, cache_written=cache_written,
                       bilingual_published=bilingual_published)
        raise
    except (OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
        wrapped = TranslationError(str(exc), violations=[
            {"unit_id": None, "check": "translation_input",
             "reason": str(exc), "level": "error"}])
        _failure_audit(failure_path, video=video, units=units, coverage=coverage,
                       unit_audits=unit_audits, cache_status=cache_status,
                       error=wrapped, started=started, cache_written=cache_written,
                       bilingual_published=bilingual_published)
        raise wrapped from exc
    finally:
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
    """只从通过重校验的 T-027 完整单元缓存发布双语 SRT。"""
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
        video, courses_path=courses_path, glossary_dir=glossary_dir, strict=True)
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
    if invalid or len(cached) != len(units):
        raise TranslationError("完整单元缓存未通过重校验", violations=[
            {"unit_id": None, "check": "cache_revalidation",
             "reason": f"拒绝 {len(invalid)} 项，有效 {len(cached)}/{len(units)}",
             "level": "error"}])
    applied: dict[int, str] = {}
    for unit in units:
        applied.update(cached[unit.unit_id]["mapping"]["applied"])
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
        print(f"translation_failed: {exc}; audit={exc.audit_path}", file=sys.stderr)
        raise SystemExit(1)
    except (OSError, ValueError) as exc:
        print(f"translation_failed: {exc}", file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
