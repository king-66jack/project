"""config.yaml 基线防漂移测试（R9）。

把 ARCHITECTURE.md §6/§7.4/§8.1/§9.1/§10/§11 的基线值硬编码为期望值，
逐项断言 config.yaml 与之一致。允许且必须硬编码（本测试即基线守卫）。
"""

import pytest

from pipeline.config import (
    CONFIG_PATH,
    GLOSSARY_DIR,
    PROJECT_ROOT,
    REFINE_DIR,
    RESOURCE_DIR,
    SCRIPT_DIR,
    load_config,
)

# ---------------------------------------------------------------------------
# 基线期望值（与 ARCHITECTURE.md 各表逐项对齐）
# ---------------------------------------------------------------------------

EXPECTED_PIPELINE = {
    "use_legacy_grouping": False,
}

EXPECTED_LEGACY_SRT = {
    "max_chars_cjk": 24,
    "max_chars_default": 42,
    "max_duration": 5.5,
    "max_gap": 0.8,
}

EXPECTED_EDITS = {
    "max_distance": 0.5,
    "max_density": 0.10,
    "density_window": 50,
    "filler_whitelist": ["uh", "um", "er", "hmm", "ah", "eh"],
    "dedup_whitelist": ["the", "a", "an", "of", "to", "in", "is", "are", "and", "but"],
    "filler_warn_ratio": 0.10,
}

EXPECTED_NLP = {
    "long_run_on_words": 45,
    "long_run_on_require_no_internal_punct": False,
    "tiny_sentence_words": 2,
    "min_new_sentence_words": 3,
    "case_conflict_allowlist": [
        "and", "so", "but", "or", "because", "now", "then", "okay",
        "yeah", "well", "also", "actually", "basically",
    ],
    "extra_abbreviations": [
        "Prof", "Dr", "Mr", "Mrs", "Ms", "Fig", "Eq", "Ch", "Sec",
        "approx", "vs", "e.g", "i.e", "etc", "et al", "U.S", "U.K",
        "PhD", "a.m", "p.m", "dept", "univ", "No", "vol", "pp", "cf",
    ],
}

EXPECTED_GLOSSARY = {
    "auto_apply_score": 0.85,
    "gray_zone_low": 0.65,
    "min_fuzzy_term_len": 4,
    "acronym_max_len": 4,
    "flag_min_score": 0.75,
    "max_occurrences_per_term": 3,
    "max_flags_per_video": 80,
    "max_term_words": 6,
    "flag_max_distance": 0.15,      # M10 修正 A1：flag 通道 lev 门
    "correction_tiers": ["A"],      # M10 修正 A2：纠错通道 Tier 限定
    "fuzzy_auto_apply": False,      # B1/B2：模糊命中默认只产 glossary_ambiguous
    "surface_stopword_guard": True, # B3：surface/窗口停词守卫
    "exact_corrections": [          # B4：人工审定精确纠错对（禁止裸 close）
        {"from": "close network", "to": "Clos network"},
        {"from": "closed network", "to": "Clos network"},
        {"from": "close networks", "to": "Clos networks"},
        {"from": "closed networks", "to": "Clos networks"},
        {"from": "close topology", "to": "Clos topology"},
        {"from": "closed topology", "to": "Clos topology"},
        {"from": "close topologies", "to": "Clos topologies"},
        {"from": "closed topologies", "to": "Clos topologies"},
        {"from": "bissection", "to": "bisection"},
        {"from": "CS DN", "to": "CSDN"},   # E2：人工审定精确串替换
        {"from": "DS DN", "to": "DSDN"},   # E2：人工审定精确串替换
    ],
}

EXPECTED_MINING = {
    "min_freq": 3,
    # stopwords 为长列表（英文封闭类功能词），锚点与去重由 test_mining_stopwords_baseline 守护
}

EXPECTED_SPLIT = {
    "en_max_chars_per_line": 42,
    "en_max_lines": 2,
    "zh_max_chars_per_line": 20,  # T-051：与 T-025 字幕门 20 统一（22->20，只收紧）
    "zh_target_lines": 1,
    "zh_max_lines": 2,
    "total_max_lines": 3,
    "max_chars": 84,
    "max_words": 14,
    "min_words": 3,
    "min_words_last": 2,
    "en_cps_max": 15,
    "en_cps_target": 12,
    "zh_cps_max": 8,
    "min_duration": 1.0,
    "max_duration": 6.0,
    "min_gap": 0.1,
    "tail_pad": 0.3,
    "boundary_penalties": [0, 1, 2, 5],
    "max_fallback_cut_ratio": 0.10,
    "dp_weights": {"boundary": 1.0, "two_line": 0.5, "imbalance": 1.0},
}

EXPECTED_LLM = {
    "base_url": "http://localhost:11434",
    "num_ctx": 8192,     # 0.1.6：配合 prompt 预算 3200（3200+1500 超 4096 会截断；M10b 实测 4096/8192 同 seed 输出一致，§13）
    "temperature": 0,
    "seed": 42,
    "num_predict_arbitrate": 200,
    "num_predict_translate": 1500,
    "num_predict_zh": 1200,
    "zh_batch_size": 15,
    # T-066：阶段内驻留（5m），不再即调即卸；卸载只由阶段末 unload 显式执行。
    "keep_alive": "5m",
    "timeout_first": 120,
    "timeout_normal": 60,
    "max_retries": 2,
    "max_passes": 2,
    "max_prompt_tokens": 3200,   # Part 0 prompt 预算 guard（0.1.6：覆盖实测 2688 token 长段）
    "max_flag_words": 120,       # B2 超长 flag 运行时细分上限（§8/§13）
    "punct_whitelist": [".", ",", "?", "!", ";", ":"],
}

EXPECTED_TRANSLATE = {
    "block_min_cues": 10,
    "block_max_cues": 15,
    "block_max_words": 250,
    "anchor_sentences": 2,
    "compress_max_retries": 2,
    "spotcheck_size": 20,   # 人工抽检样本数（M12，均匀抽样）
}

EXPECTED_MAPPING = {
    "fallback_warn_ratio": 0.01,
    "stats_stop_threshold": 0.95,
}

EXPECTED_SECTIONS = {
    "pipeline": EXPECTED_PIPELINE,
    "legacy_srt": EXPECTED_LEGACY_SRT,
    "edits": EXPECTED_EDITS,
    "nlp": EXPECTED_NLP,
    "glossary": EXPECTED_GLOSSARY,
    "mining": EXPECTED_MINING,
    "split": EXPECTED_SPLIT,
    "llm": EXPECTED_LLM,
    "translate": EXPECTED_TRANSLATE,
    "mapping": EXPECTED_MAPPING,
}


@pytest.fixture(scope="module")
def config() -> dict:
    return load_config()  # 默认路径 SCRIPT_DIR / "config.yaml"


def _assert_section(config: dict, name: str, expected: dict,
                    extra_allowed: frozenset = frozenset()) -> None:
    actual = config[name]
    assert set(actual) - extra_allowed == set(expected), (
        f"config.{name} 键集合漂移: 缺失 {sorted(set(expected) - set(actual))}, "
        f"多余 {sorted(set(actual) - extra_allowed - set(expected))}"
    )
    for key, want in expected.items():
        assert actual[key] == want, f"config.{name}.{key} = {actual[key]!r}，期望 {want!r}"


# ---------------------------------------------------------------------------
# 逐节断言
# ---------------------------------------------------------------------------


def test_top_level_sections_exact(config):
    assert set(config) == set(EXPECTED_SECTIONS), (
        f"顶层节漂移: 缺失 {sorted(set(EXPECTED_SECTIONS) - set(config))}, "
        f"多余 {sorted(set(config) - set(EXPECTED_SECTIONS))}"
    )


def test_pipeline_section(config):
    _assert_section(config, "pipeline", EXPECTED_PIPELINE)


def test_edits_section(config):
    _assert_section(config, "edits", EXPECTED_EDITS)


def test_nlp_section(config):
    _assert_section(config, "nlp", EXPECTED_NLP)


def test_glossary_section(config):
    _assert_section(config, "glossary", EXPECTED_GLOSSARY)


def test_mining_section(config):
    # stopwords 键由专用测试守护（长列表不在本处逐项复制）
    _assert_section(config, "mining", EXPECTED_MINING,
                    extra_allowed=frozenset({"stopwords"}))


def test_mining_stopwords_baseline(config):
    stopwords = config["mining"]["stopwords"]
    assert isinstance(stopwords, list) and len(stopwords) >= 100
    assert all(isinstance(item, str) and item for item in stopwords)
    assert stopwords[0] == "a" and stopwords[-1] == "shouldn't"   # 首尾锚点防意外改写
    assert len({item.casefold() for item in stopwords}) == len(stopwords)  # 无重复


def test_split_section(config):
    _assert_section(config, "split", EXPECTED_SPLIT)


def test_llm_section(config):
    # model 的具体 tag 由用户填写（禁止代码硬编码），键集合断言豁免 model
    _assert_section(config, "llm", EXPECTED_LLM, extra_allowed=frozenset({"model"}))
    assert isinstance(config["llm"]["model"], str) and config["llm"]["model"].strip(), \
        "llm.model 必须是非空字符串"


def test_translate_section(config):
    _assert_section(config, "translate", EXPECTED_TRANSLATE)


def test_mapping_section(config):
    _assert_section(config, "mapping", EXPECTED_MAPPING)


# ---------------------------------------------------------------------------
# 关键红线断言
# ---------------------------------------------------------------------------


def test_dedup_whitelist_excludes_that(config):
    whitelist = config["edits"]["dedup_whitelist"]
    assert "that" not in whitelist
    assert "that" not in [item.casefold() for item in whitelist]


def test_filler_whitelist_exact(config):
    assert config["edits"]["filler_whitelist"] == ["uh", "um", "er", "hmm", "ah", "eh"]


def test_boundary_penalties_exact(config):
    assert config["split"]["boundary_penalties"] == [0, 1, 2, 5]


# ---------------------------------------------------------------------------
# 路径约定与 load_config 行为
# ---------------------------------------------------------------------------


def test_path_constants():
    assert SCRIPT_DIR.name == "asr"
    assert CONFIG_PATH == SCRIPT_DIR / "config.yaml"
    assert CONFIG_PATH.is_file()
    assert PROJECT_ROOT == SCRIPT_DIR.parent.parent
    assert RESOURCE_DIR == PROJECT_ROOT / "resource"
    assert REFINE_DIR == PROJECT_ROOT / "refine"
    assert GLOSSARY_DIR == PROJECT_ROOT / "glossary"


def test_load_config_explicit_path(tmp_path):
    custom = tmp_path / "custom.yaml"
    custom.write_text("edits:\n  max_distance: 0.2\n", encoding="utf-8")
    data = load_config(custom)
    assert data == {"edits": {"max_distance": 0.2}}


def test_load_config_empty_file_returns_empty_dict(tmp_path):
    empty = tmp_path / "empty.yaml"
    empty.write_text("", encoding="utf-8")
    assert load_config(empty) == {}


def test_load_config_rejects_non_mapping(tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("- just\n- a\n- list\n", encoding="utf-8")
    with pytest.raises(ValueError, match="映射"):
        load_config(bad)


def test_load_config_missing_file_raises():
    with pytest.raises(FileNotFoundError):
        load_config(SCRIPT_DIR / "no_such_config.yaml")
