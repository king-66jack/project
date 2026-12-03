"""T-052 A4: partial-success translation cache (offline, fake client, no ollama).

Contract: docs/tasks/T-052-scheduler-cache-stopgap.md §一 A4 + §四 item 2,
docs/DESIGN.md §9 ("翻译部分成功必须落盘 ... 不得整片归零，缓存内容以单元为粒度"),
docs/SPEC.md §6 T-052 增补 (3).

What is locked here:
  * 25 units with the 13th failing -> exactly 12 ``status=ok`` records on disk
    with the current ``contract_fingerprint`` (shape unchanged, no schema bump);
  * the rerun re-translates only units 13..25 and reuses the other 12;
  * every write is atomic (no ``.tmp``, no half-written JSON) and a failed unit
    never enters the cache;
  * a failed cache write never destroys the previous cache file;
  * ``KeyboardInterrupt`` still lands the units that already passed.

Fixtures come from ``test_translation_semantic_units`` so the case builder and
the recording fake client stay in a single place.
"""
from __future__ import annotations

import json
import re

import pytest

from pipeline import translate
from pipeline.semantic_units import (
    SEMANTIC_SCHEMA_VERSION,
    TranslationError,
    build_semantic_units,
    contract_fingerprint,
)
from test_translation_semantic_units import (
    RecordingClient,
    _cfg,
    _glossary,
    _make_env,
    _process,
    _response,
    case_dir,  # noqa: F401 - re-register the shared temp-dir fixture here
)

UNIT_COUNT = 25
ZH = "服务器把数据包转发给客户端"
SOURCE = "The server forwards packets to the client"


def _groups(count=UNIT_COUNT):
    """One single-cue sentence per unit -> exactly ``count`` semantic units."""
    return [[[SOURCE]] for _ in range(count)]


def _unit_id(number):
    return "unit_{0:04d}".format(number)


def _units(env):
    return build_semantic_units(env.cues, _glossary(), env.cfg,
                                courses_path=env.root / "courses.yaml")


def _ok_responses(first, last):
    return [_response(_unit_id(number), ZH) for number in range(first, last + 1)]


def _read_cache(env):
    return json.loads(
        (env.translate_dir / "translation.json").read_text(encoding="utf-8"))


def _prompt_unit_ids(client):
    return [re.search(r'"unit_id": "(unit_\d{4})"', call["prompt"]).group(1)
            for call in client.call_log]


def test_thirteenth_unit_failure_lands_first_twelve_then_rerun_translates_rest(case_dir):
    """25 单元第 13 个失败 → 其余照常缓存并出片（completed_partial）；重跑只译 13。

    T-059：单元失败不再整作业失败，循环继续；失败单元永不入缓存，重跑时
    只有它需要重译（12 条与 14..25 全部命中缓存）。
    """
    env = _make_env(case_dir, _groups(),
                    cfg=_cfg(translate__compress_max_retries=0))
    client = RecordingClient(_ok_responses(1, 12) + [{"translations": []}]
                             + _ok_responses(14, UNIT_COUNT))

    metrics = _process(env, client)

    assert len(client.call_log) == UNIT_COUNT
    cache_path = env.translate_dir / "translation.json"
    cache = _read_cache(env)
    assert cache["schema_version"] == SEMANTIC_SCHEMA_VERSION
    assert cache["word_span_convention"] == "half_open"
    expected_ids = [_unit_id(number) for number in range(1, UNIT_COUNT + 1)
                    if number != 13]
    assert [item["unit_id"] for item in cache["units"]] == expected_ids
    assert all(item["status"] == "ok" for item in cache["units"])
    assert all(item["zh_text"] == ZH for item in cache["units"])
    assert all(item["unit_fingerprint"] and item["mapping"].get("applied")
               for item in cache["units"])
    assert cache["contract_fingerprint"] == contract_fingerprint(_units(env), env.cfg)
    assert cache["failed_unit_count"] == metrics["failed_unit_count"] == 1

    # 失败单元不入缓存，只留失败审计 + failures.json。
    assert _unit_id(13) not in [item["unit_id"] for item in cache["units"]]
    failed_audit = json.loads(
        (env.translate_dir / "units" / "{0}.json".format(_unit_id(13))
         ).read_text(encoding="utf-8"))
    assert failed_audit["status"] == "failed"
    failures = json.loads(
        (env.translate_dir / "failures.json").read_text(encoding="utf-8"))
    assert failures["status"] == "completed_partial"
    assert [item["unit_id"] for item in failures["units"]] == [_unit_id(13)]
    assert failures["units"][0]["fallback_text"] == SOURCE
    assert not (env.translate_dir / "failure.json").exists()
    # 原子写：无 .tmp、无半截 JSON；部分完成照常发布双语 SRT。
    assert not list(env.translate_dir.rglob("*.tmp"))
    assert env.bilingual.is_file()
    assert env.en_path.read_bytes() == env.en_bytes

    # 重跑：只译 13，其余 24 条复用。
    rerun = RecordingClient(_ok_responses(13, 13))
    metrics = _process(env, rerun)
    assert len(rerun.call_log) == 1
    assert _prompt_unit_ids(rerun) == [_unit_id(13)]
    assert metrics["units_cached"] == UNIT_COUNT - 1
    assert metrics["units_translated"] == 1
    assert metrics["llm_calls"] == 1
    assert metrics["failed_unit_count"] == 0
    assert not (env.translate_dir / "failures.json").exists()
    assert cache_path.exists()
    final = _read_cache(env)
    assert [item["unit_id"] for item in final["units"]] == [
        _unit_id(number) for number in range(1, UNIT_COUNT + 1)]
    assert final["failed_unit_count"] == 0
    assert env.bilingual.is_file()
    assert env.en_path.read_bytes() == env.en_bytes


def test_flush_happens_every_ten_successful_units(case_dir, monkeypatch):
    """增量落盘节奏：第 10、第 20 个成功单元各写一次，收尾写满。"""
    env = _make_env(case_dir, _groups())
    written_counts = []
    real_write = translate._write_cache

    def spy(cache_path, units, results, fingerprint):
        written = real_write(cache_path, units, results, fingerprint)
        written_counts.append(written)
        return written

    monkeypatch.setattr(translate, "_write_cache", spy)
    _process(env, RecordingClient(_ok_responses(1, UNIT_COUNT)))

    assert written_counts[:2] == [10, 20]
    assert written_counts[-1] == UNIT_COUNT
    assert len(_read_cache(env)["units"]) == UNIT_COUNT
    assert not list(env.translate_dir.rglob("*.tmp"))


def test_write_cache_is_atomic_and_skips_failed_units(case_dir, monkeypatch):
    """_write_cache：失败单元/空译文/缺 mapping 不入缓存，写失败不留 .tmp 不毁旧文件。"""
    env = _make_env(case_dir, _groups())
    units = _units(env)
    results = {
        unit.unit_id: {
            "status": "ok", "zh_text": ZH,
            "mapping": {"applied": {unit.source_cue_ids[0]: ZH}},
        }
        for unit in units[:3]
    }
    results[units[3].unit_id] = {
        "status": "failed", "zh_text": ZH,
        "mapping": {"applied": {units[3].source_cue_ids[0]: ZH}},
    }
    cache_path = env.translate_dir / "translation.json"

    assert translate._write_cache(cache_path, units, results, "") == 0
    assert not cache_path.exists()

    written = translate._write_cache(cache_path, units, results, "f" * 64)
    assert written == 3
    data = json.loads(cache_path.read_text(encoding="utf-8"))
    assert [item["unit_id"] for item in data["units"]] == [
        _unit_id(1), _unit_id(2), _unit_id(3)]
    assert data["contract_fingerprint"] == "f" * 64
    assert not list(env.translate_dir.rglob("*.tmp"))

    before = cache_path.read_bytes()

    def boom(src, dst):
        raise OSError("simulated disk full")

    monkeypatch.setattr(translate.os, "replace", boom)
    with pytest.raises(OSError):
        translate._write_cache(cache_path, units, results, "e" * 64)
    assert cache_path.read_bytes() == before, "写盘失败不得破坏旧缓存"
    assert not list(env.translate_dir.rglob("*.tmp"))


def test_flush_write_failure_is_best_effort_and_keeps_old_cache(case_dir, monkeypatch):
    """落盘失败：增量 flush 只是 warning，收尾全量写失败仍受控失败且旧缓存不变。

    T-059：第 13 个单元失败本应走 completed_partial；本用例把 ``_write_cache``
    整体打断，验证收尾全量缓存写失败时旧 ``translation.json`` 字节不变、不发布
    半成品（该路径仍整作业受控失败）。
    """
    env = _make_env(case_dir, _groups(),
                    cfg=_cfg(translate__compress_max_retries=0))
    cache_path = env.translate_dir / "translation.json"
    env.translate_dir.mkdir(parents=True, exist_ok=True)
    sentinel = b'{"sentinel": "previous cache must survive"}\n'
    cache_path.write_bytes(sentinel)

    def boom(*args, **kwargs):
        raise OSError("simulated disk full")

    monkeypatch.setattr(translate, "_write_cache", boom)
    client = RecordingClient(_ok_responses(1, 12) + [{"translations": []}]
                             + _ok_responses(14, UNIT_COUNT))

    with pytest.raises(TranslationError):
        _process(env, client)

    assert cache_path.read_bytes() == sentinel
    assert not list(env.translate_dir.rglob("*.tmp"))
    failure = json.loads(
        (env.translate_dir / "failure.json").read_text(encoding="utf-8"))
    assert failure["status"] == "failed"
    assert failure["cache_written"] is False
    assert not env.bilingual.exists()


def test_keyboard_interrupt_still_lands_completed_units(case_dir):
    """KeyboardInterrupt（取消/断电同类）也必须保留已过单元。"""
    env = _make_env(case_dir, _groups())
    client = RecordingClient([
        _response(_unit_id(1), ZH), _response(_unit_id(2), ZH), KeyboardInterrupt()])

    with pytest.raises(KeyboardInterrupt):
        _process(env, client)

    cache = _read_cache(env)
    assert [item["unit_id"] for item in cache["units"]] == [_unit_id(1), _unit_id(2)]
    assert all(item["status"] == "ok" for item in cache["units"])
    assert cache["contract_fingerprint"]
    assert not list(env.translate_dir.rglob("*.tmp"))
    assert not env.bilingual.exists()
    assert env.en_path.read_bytes() == env.en_bytes
