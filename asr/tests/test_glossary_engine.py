"""glossary_engine 单测（M6）：校验 / 插件基类 / 发现加载 / build 编排。

全离线：不依赖 GPU / Ollama / 网络 / 真实数据；所有落盘经 root 覆盖
指向 tmp_path，禁止触碰真实 GLOSSARY_DIR / DEFAULT_PLUGINS_ROOT。
"""

import json
from pathlib import Path

import pytest

from glossary_engine.base import CoursePlugin
from glossary_engine.build import build_extract, build_fetch, main
from glossary_engine.loader import (
    DEFAULT_PLUGINS_ROOT,
    list_courses,
    load_glossary,
    load_plugin,
    load_plugin_from_path,
)
from glossary_engine.schema import validate_glossary, validate_term, validate_term_pool
from pipeline.config import PROJECT_ROOT

# ---------------------------------------------------------------------------
# 契约示例（ARCHITECTURE §7.1）
# ---------------------------------------------------------------------------

TERM_DICT = {
    "term": "MTU",
    "aliases": ["Maximum Transmission Unit"],
    "type": "acronym",
    "source": "glossary.md",
    "tier": "A",
    "definition": "The largest number of bits a link can transfer in one go.",
    "zh": "MTU",
    "policy": "keep",
}

FAKE_PLUGIN_SOURCE = '''"""fake 课程插件（仅测试用）。"""

from glossary_engine.base import CoursePlugin
from pipeline.schema import Term


class Plugin(CoursePlugin):
    course_id = "fake"
    source_repo = "fixture"

    def extract(self, materials_dir):
        return [
            Term(term="MTU", aliases=["Maximum Transmission Unit"],
                 type="acronym", source="fixture.md", tier="A",
                 definition="Largest packet size on a link.",
                 zh="MTU", policy="keep"),
            Term(term="BGP", aliases=["Border Gateway Protocol"],
                 type="acronym", source="fixture.md", tier="B",
                 definition="Path-vector routing protocol.",
                 zh="边界网关协议", policy="translate"),
            Term(term="slow start", aliases=[],
                 type="term", source="fixture.md", tier="C",
                 definition="TCP congestion window growth phase.",
                 zh="慢启动", policy="translate"),
        ]
'''


def _term(**overrides) -> dict:
    term = dict(TERM_DICT)
    term.update(overrides)
    return term


def _write_fake_plugin(tmp_path, course_id="fake") -> Path:
    plugin_dir = tmp_path / "plugins" / course_id
    plugin_dir.mkdir(parents=True, exist_ok=True)
    (plugin_dir / "plugin.py").write_text(FAKE_PLUGIN_SOURCE, encoding="utf-8")
    return plugin_dir


# ---------------------------------------------------------------------------
# validate_term / validate_term_pool / validate_glossary
# ---------------------------------------------------------------------------


def test_validate_term_valid():
    validate_term(dict(TERM_DICT))  # 不抛即通过


def test_validate_term_missing_field():
    term = {k: v for k, v in TERM_DICT.items() if k != "tier"}
    with pytest.raises(ValueError, match="tier"):
        validate_term(term)


def test_validate_term_invalid_tier():
    with pytest.raises(ValueError, match="tier"):
        validate_term(_term(tier="D"))


def test_validate_term_invalid_policy():
    with pytest.raises(ValueError, match="policy"):
        validate_term(_term(policy="replace"))


def test_validate_term_pool_valid():
    pool = {
        "course": "fake",
        "source_repo": "fixture",
        "source_commit": "abc123",
        "terms": [dict(TERM_DICT)],
    }
    validate_term_pool(pool)


def test_validate_term_pool_missing_course():
    pool = {
        "source_repo": "fixture",
        "source_commit": "abc123",
        "terms": [],
    }
    with pytest.raises(ValueError, match="course"):
        validate_term_pool(pool)


def test_validate_term_pool_missing_source_commit():
    pool = {
        "course": "fake",
        "source_repo": "fixture",
        "terms": [],
    }
    with pytest.raises(ValueError, match="source_commit"):
        validate_term_pool(pool)


def test_validate_term_pool_empty_course_rejected():
    pool = {"course": "  ", "source_repo": "", "source_commit": "", "terms": []}
    with pytest.raises(ValueError, match="course"):
        validate_term_pool(pool)


def test_validate_term_pool_bad_term_indexed():
    pool = {"course": "fake", "source_repo": "", "source_commit": "x",
            "terms": [_term(tier="D")]}
    with pytest.raises(ValueError, match=r"terms\[0\].*tier"):
        validate_term_pool(pool)


def test_validate_term_pool_unset_policy_allowed():
    """term_pool 中间态：policy=""（未定，M8 填充）必须通过。"""
    pool = {"course": "fake", "source_repo": "", "source_commit": "x",
            "terms": [_term(policy="")]}
    validate_term_pool(pool)


def test_validate_term_pool_terms_must_be_list():
    pool = {"course": "fake", "source_repo": "", "source_commit": "x", "terms": "no"}
    with pytest.raises(ValueError, match="terms"):
        validate_term_pool(pool)


def test_validate_glossary_valid():
    glossary = {"terms": [dict(TERM_DICT),
                          _term(zh="边界网关协议", policy="translate")]}
    validate_glossary(glossary)


def test_validate_glossary_empty_zh_rejected():
    with pytest.raises(ValueError, match="zh"):
        validate_glossary({"terms": [_term(zh="")]})


def test_validate_glossary_empty_policy_rejected():
    with pytest.raises(ValueError, match="policy"):
        validate_glossary({"terms": [_term(policy="")]})


def test_validate_glossary_valid_policies_accepted():
    glossary = {"terms": [_term(policy="keep"), _term(policy="translate")]}
    validate_glossary(glossary)


def test_cs168_layers_zh_is_layer_not_levels():
    """A2：Layers 的标准网络译名是「层」；tier/source 不变。"""
    data = json.loads(
        (PROJECT_ROOT / "glossary" / "cs168" / "glossary.json")
        .read_text(encoding="utf-8"))
    layers = next(term for term in data["terms"] if term["term"] == "Layers")
    assert layers["zh"] == "层"
    assert layers["tier"] == "A"
    assert layers["source"] == "glossary.md"


def test_validate_glossary_bad_policy_rejected():
    with pytest.raises(ValueError, match="policy"):
        validate_glossary({"terms": [_term(zh="MTU", policy="keep_x")]})


def test_validate_glossary_terms_must_be_list():
    with pytest.raises(ValueError, match="terms"):
        validate_glossary({"terms": None})


def test_validate_glossary_bad_term_indexed():
    with pytest.raises(ValueError, match=r"terms\[1\]"):
        validate_glossary({"terms": [dict(TERM_DICT), _term(tier="Z")]})


# ---------------------------------------------------------------------------
# CoursePlugin 基类默认行为
# ---------------------------------------------------------------------------


def test_course_plugin_defaults():
    plugin = CoursePlugin()
    assert plugin.source_repo == ""
    assert plugin.fetch(None) == "manual"
    with pytest.raises(NotImplementedError):
        plugin.extract(None)


# ---------------------------------------------------------------------------
# 插件发现与加载
# ---------------------------------------------------------------------------


def test_load_plugin_from_path(tmp_path):
    plugin_dir = _write_fake_plugin(tmp_path)
    plugin = load_plugin_from_path(plugin_dir / "plugin.py")

    assert isinstance(plugin, CoursePlugin)
    assert plugin.course_id == "fake"
    assert plugin.source_repo == "fixture"
    terms = plugin.extract(plugin_dir)
    assert len(terms) == 3
    assert terms[0].term == "MTU"
    assert terms[2].tier == "C"


def test_load_plugin_from_path_accepts_dir(tmp_path):
    plugin_dir = _write_fake_plugin(tmp_path)
    assert load_plugin_from_path(plugin_dir).course_id == "fake"


def test_load_plugin_missing_course(tmp_path):
    with pytest.raises(FileNotFoundError, match="no_such_course"):
        load_plugin("no_such_course", plugins_root=tmp_path / "plugins")


def test_load_plugin_course_id_mismatch(tmp_path):
    _write_fake_plugin(tmp_path, course_id="misnamed")
    with pytest.raises(ValueError, match="course_id"):
        load_plugin("misnamed", plugins_root=tmp_path / "plugins")


def test_list_courses(tmp_path):
    _write_fake_plugin(tmp_path, course_id="course_b")
    _write_fake_plugin(tmp_path, course_id="course_a")
    (tmp_path / "plugins" / "course_c").mkdir()  # 无 plugin.py 不计入

    root = tmp_path / "plugins"
    assert list_courses(plugins_root=root) == ["course_a", "course_b"]


def test_list_courses_empty_and_missing_root(tmp_path):
    assert list_courses(plugins_root=tmp_path / "empty") == []
    assert list_courses(plugins_root=tmp_path / "does_not_exist") == []


# ---------------------------------------------------------------------------
# build 编排：fetch / extract
# ---------------------------------------------------------------------------


def _prepared(tmp_path):
    """写 fake 插件并完成一次 fetch，返回 (plugin, course_dir, glossary_root)。"""
    _write_fake_plugin(tmp_path)
    glossary_root = tmp_path / "glossary"
    plugin = load_plugin("fake", plugins_root=tmp_path / "plugins")
    course_dir = glossary_root / "fake"
    return plugin, course_dir, glossary_root


def test_build_fetch_writes_version(tmp_path):
    plugin, course_dir, _ = _prepared(tmp_path)

    version = build_fetch(plugin, course_dir)
    assert version == "manual"  # 基类默认 fetch
    assert (course_dir / ".version").read_text(encoding="utf-8") == "manual"


def test_build_fetch_skip_and_force(tmp_path):
    plugin, course_dir, _ = _prepared(tmp_path)
    build_fetch(plugin, course_dir)

    # 不带 force：跳过，产物不被触碰
    assert build_fetch(plugin, course_dir) is None
    assert (course_dir / ".version").read_text(encoding="utf-8") == "manual"

    # 带 force：重算
    assert build_fetch(plugin, course_dir, force=True) == "manual"


def test_build_extract_pool_from_version(tmp_path):
    plugin, course_dir, _ = _prepared(tmp_path)
    build_fetch(plugin, course_dir)  # source_commit = "manual"

    pool = build_extract(plugin, course_dir)
    assert pool["course"] == "fake"
    assert pool["source_repo"] == "fixture"
    assert pool["source_commit"] == "manual"
    assert len(pool["terms"]) == 3
    assert pool["terms"][1]["zh"] == "边界网关协议"

    written = json.loads((course_dir / "term_pool.json").read_text(encoding="utf-8"))
    assert written == pool


def test_build_extract_commit_from_version_file(tmp_path):
    plugin, course_dir, _ = _prepared(tmp_path)
    build_fetch(plugin, course_dir)
    (course_dir / ".version").write_text("deadbeef", encoding="utf-8")

    pool = build_extract(plugin, course_dir, force=True)
    assert pool["source_commit"] == "deadbeef"
    assert json.loads((course_dir / "term_pool.json").read_text(encoding="utf-8")
                      )["source_commit"] == "deadbeef"


def test_build_extract_without_fetch_is_manual(tmp_path):
    plugin, course_dir, _ = _prepared(tmp_path)

    pool = build_extract(plugin, course_dir)
    assert pool["source_commit"] == "manual"


def test_build_extract_skip_and_force(tmp_path):
    plugin, course_dir, _ = _prepared(tmp_path)
    build_extract(plugin, course_dir)
    sentinel = '{"course": "sentinel"}'
    (course_dir / "term_pool.json").write_text(sentinel, encoding="utf-8")

    # 不带 force：跳过，产物保留
    assert build_extract(plugin, course_dir) is None
    assert (course_dir / "term_pool.json").read_text(encoding="utf-8") == sentinel

    # 带 force：重算覆盖
    pool = build_extract(plugin, course_dir, force=True)
    assert pool["course"] == "fake"


def test_build_extract_invalid_term_rejected(tmp_path):
    """插件返回非法 Term 时，validate_term_pool 必须在落盘前拒绝。"""

    class BadPlugin(CoursePlugin):
        course_id = "fake"
        source_repo = "fixture"

        def extract(self, materials_dir):
            from pipeline.schema import Term
            return [Term(term="MTU", aliases=[], type="acronym", source="fixture.md",
                         tier="D", definition="bad tier", zh="MTU", policy="keep")]

    course_dir = tmp_path / "glossary" / "fake"
    with pytest.raises(ValueError, match="tier"):
        build_extract(BadPlugin(), course_dir)
    assert not (course_dir / "term_pool.json").exists()


# ---------------------------------------------------------------------------
# load_glossary
# ---------------------------------------------------------------------------


def test_load_glossary_missing_returns_none_with_warning(tmp_path, capsys):
    glossary_root = tmp_path / "glossary"
    assert load_glossary("fake", glossary_root=glossary_root) is None
    assert "术语表缺失" in capsys.readouterr().out


def test_load_glossary_valid(tmp_path):
    glossary_root = tmp_path / "glossary"
    course_dir = glossary_root / "fake"
    course_dir.mkdir(parents=True)
    payload = {"terms": [dict(TERM_DICT)]}
    (course_dir / "glossary.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    glossary = load_glossary("fake", glossary_root=glossary_root)
    assert glossary == payload


def test_load_glossary_invalid_raises(tmp_path):
    glossary_root = tmp_path / "glossary"
    course_dir = glossary_root / "fake"
    course_dir.mkdir(parents=True)
    payload = {"terms": [_term(zh="")]}  # 非法：空译名
    (course_dir / "glossary.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    with pytest.raises(ValueError, match="zh"):
        load_glossary("fake", glossary_root=glossary_root)


def test_load_glossary_malformed_json_raises(tmp_path):
    glossary_root = tmp_path / "glossary"
    course_dir = glossary_root / "fake"
    course_dir.mkdir(parents=True)
    (course_dir / "glossary.json").write_text("{not json", encoding="utf-8")

    with pytest.raises(ValueError):
        load_glossary("fake", glossary_root=glossary_root)


# ---------------------------------------------------------------------------
# build CLI
# ---------------------------------------------------------------------------


def test_cli_fetch_then_extract(tmp_path, capsys):
    _write_fake_plugin(tmp_path)
    argv = [
        "--course", "fake",
        "--step", "fetch",
        "--plugins-root", str(tmp_path / "plugins"),
        "--glossary-root", str(tmp_path / "glossary"),
    ]
    main(argv)
    assert (tmp_path / "glossary" / "fake" / ".version").read_text(
        encoding="utf-8") == "manual"

    main(argv[:2] + ["--step", "extract"] + argv[4:])
    pool = json.loads((tmp_path / "glossary" / "fake" / "term_pool.json")
                      .read_text(encoding="utf-8"))
    assert pool["course"] == "fake"
    assert pool["source_commit"] == "manual"
    assert len(pool["terms"]) == 3
    assert "extract 完成" in capsys.readouterr().out


def test_cli_step_guards(tmp_path):
    """M8 Phase 2 起 mine/match/compile 全部实现：缺输入显式报错
   （compile 缺 candidates.tsv -> 提示先跑 match 完成审核点 1；
    mine 缺 --video / match 缺 mine_candidates.json 同理）。"""
    _write_fake_plugin(tmp_path)
    glossary_root = tmp_path / "glossary"
    common = ["--course", "fake",
              "--plugins-root", str(tmp_path / "plugins"),
              "--glossary-root", str(glossary_root)]

    with pytest.raises(FileNotFoundError, match="candidates.tsv"):
        main(["--step", "compile", *common])

    with pytest.raises(ValueError, match="--video"):
        main(["--step", "mine", *common])

    with pytest.raises(FileNotFoundError, match="mine_candidates.json"):
        main(["--step", "match", *common])


def test_cli_missing_course_clear_error(tmp_path):
    with pytest.raises(FileNotFoundError, match="ghost"):
        main([
            "--course", "ghost",
            "--step", "extract",
            "--plugins-root", str(tmp_path / "plugins"),
            "--glossary-root", str(tmp_path / "glossary"),
        ])


# ---------------------------------------------------------------------------
# 常量健全性：默认根目录指向真实路径但测试从不写入
# ---------------------------------------------------------------------------


def test_default_plugins_root_constant():
    assert DEFAULT_PLUGINS_ROOT.name == "glossary_plugins"
    assert DEFAULT_PLUGINS_ROOT.parent.name == "asr"
