"""CS168 插件单测（M7）：glossary 归一化 + 章节扫描 + fetch（本地 git 仓库）+ A/B 合并。

全离线：不触网、不写真实 GLOSSARY_DIR / SCRIPT_DIR；
fetch 测试把 repo_url 覆写为 tmp_path 本地仓库；extract 测试用 fixtures 组装 textbook。
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from glossary_engine.base import CoursePlugin
from glossary_plugins.cs168.plugin import (
    Plugin,
    _normalize_glossary_row,
    _parse_glossary_rows,
    _strip_frontmatter,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "cs168"

_GIT_IDENTITY = ["-c", "user.email=test@example.com", "-c", "user.name=tester"]


# ---------------------------------------------------------------------------
# rules.yaml 与插件身份（§7.5）
# ---------------------------------------------------------------------------


def test_rules_yaml_contract():
    rules = Plugin().rules
    assert rules["course_id"] == "cs168"
    assert rules["source_repo"] == "berkeley-cs168/textbook"
    assert rules["repo_url"] == "https://github.com/berkeley-cs168/textbook.git"
    assert rules["glossary_file"] == "glossary.md"
    assert len(rules["chapter_dirs"]) == 9
    assert set(rules["exclude_dirs"]) == {"_includes", "_layouts", "_sass", "assets"}
    assert rules["frequency_threshold"] == 2


def test_engine_discovery_loads_cs168():
    from glossary_engine.loader import list_courses, load_plugin

    plugin = load_plugin("cs168")
    assert isinstance(plugin, CoursePlugin)
    assert plugin.course_id == "cs168"
    assert plugin.source_repo == "berkeley-cs168/textbook"
    assert "cs168" in list_courses()


# ---------------------------------------------------------------------------
# frontmatter 剥离
# ---------------------------------------------------------------------------


def test_strip_frontmatter_strips_yaml_block():
    assert _strip_frontmatter("---\nkey: value\n---\n\nBODY") == "BODY"
    assert _strip_frontmatter("---\nkey: value\n---\nBODY") == "BODY"


def test_strip_frontmatter_leaves_plain_text():
    assert _strip_frontmatter("Body text\n---\n") == "Body text\n---\n"
    assert _strip_frontmatter("--- no closing block") == "--- no closing block"


# ---------------------------------------------------------------------------
# glossary.md HTML 表格解析（禁止 md 表格解析器）
# ---------------------------------------------------------------------------


def test_glossary_fixture_parsing_skips_frontmatter_thead_and_short_rows():
    raw = (FIXTURES / "glossary_sample.md").read_text(encoding="utf-8")
    text = _strip_frontmatter(raw)
    assert "layout: chapter" not in text  # frontmatter 被剥

    rows = _parse_glossary_rows(text)
    terms = [row[0] for row in rows]
    assert len(rows) == 10  # thead 与单 td 行不计
    assert "Term" not in terms  # thead 的 <th> 行不入结果
    assert "only-one-cell" not in terms  # <td> 不足两个的行跳过
    assert terms[0] == "Maximum Transmission Unit (MTU)"


# ---------------------------------------------------------------------------
# 条目归一化规则（§7.5，逐条；示例取自真实教材条目）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ["term_text", "definition", "expect_term", "expect_aliases", "expect_type"],
    [
        ("Maximum Transmission Unit (MTU)",
         "The largest size packet a link can carry in one frame.",
         "MTU", ["Maximum Transmission Unit"], "acronym"),
        ("Time to Live (TTL)",
         "A field limiting how many hops a packet may traverse.",
         "TTL", ["Time to Live"], "acronym"),
        ("ISP (Internet Service Provider)/ISP Network",
         "An entity that provides Internet access to customers.",
         "ISP", ["Internet Service Provider", "ISP Network"], "acronym"),
        ("Reliability (see Robustness)",
         "The ability of a system to keep working under component failures.",
         "Reliability", [], "term"),
        ("Core/Backbone Router",
         "A high-capacity router inside the network core.",
         "Core/Backbone Router", ["Core", "Backbone Router"], "term"),
        ("Host/End System",
         "A device at the edge of the network running applications.",
         "Host/End System", ["Host", "End System"], "term"),
        ("Port (Logical)",
         "A numbered logical endpoint of a transport connection.",
         "Port (Logical)", [], "term"),
        ("ARP",
         "Address Resolution Protocol. Resolves IP addresses to MAC addresses.",
         "ARP", ["Address Resolution Protocol"], "acronym"),
        ("CIDR",
         "Short for Classless Interdomain Routing. Notation like a.b.c.d/n.",
         "CIDR", ["Classless Interdomain Routing"], "acronym"),
        ("Autonomous System",
         "A network under a single administrative control.",
         "Autonomous System", [], "term"),
    ],
)
def test_glossary_normalization_rules(term_text, definition,
                                      expect_term, expect_aliases, expect_type):
    term = _normalize_glossary_row(term_text, definition)
    assert term is not None
    assert term.term == expect_term
    assert term.aliases == expect_aliases
    assert term.type == expect_type
    assert term.tier == "A"
    assert term.source == "glossary.md"
    assert term.definition == definition
    assert term.zh == "" and term.policy == ""


# ---------------------------------------------------------------------------
# 章节扫描 + A/B 合并（fixtures 组装 textbook，全离线）
# ---------------------------------------------------------------------------


def _make_materials(tmp_path) -> Path:
    """按教材仓库布局组装离线 textbook：glossary.md + intro/routing 章节树。"""
    materials = tmp_path / "materials"
    textbook = materials / "textbook"
    (textbook / "intro" / "_includes").mkdir(parents=True)
    (textbook / "routing").mkdir()
    shutil.copyfile(FIXTURES / "glossary_sample.md", textbook / "glossary.md")
    shutil.copyfile(FIXTURES / "chapter_a.md", textbook / "intro" / "chapter_a.md")
    shutil.copyfile(FIXTURES / "chapter_b.md", textbook / "routing" / "chapter_b.md")
    (textbook / "intro" / "_includes" / "nested.md").write_text(
        "## Excluded Nested\n\n**Excluded Snippet**\n", encoding="utf-8")
    return materials


def _extract_terms(tmp_path) -> list:
    return Plugin().extract(_make_materials(tmp_path))


def _find(terms, term_text):
    for term in terms:
        if term.term.casefold() == term_text.casefold():
            return term
    return None


def test_extract_all_terms_validate(tmp_path):
    terms = _extract_terms(tmp_path)
    assert terms, "extract 必须产出术语"
    for term in terms:
        term.validate()  # schema 即接口：全量可过 Term 契约


def test_extract_glossary_tier_a_fields(tmp_path):
    terms = _extract_terms(tmp_path)
    mtu = _find(terms, "MTU")
    assert mtu is not None
    assert mtu.tier == "A" and mtu.type == "acronym"
    assert mtu.source == "glossary.md"
    assert "Maximum Transmission Unit" in mtu.aliases  # 合并后的完整顺序见 merge 测试
    arp = _find(terms, "ARP")
    assert arp.tier == "A" and arp.type == "acronym"
    assert arp.aliases == ["Address Resolution Protocol"]


def test_extract_chapter_headings_kept(tmp_path):
    terms = _extract_terms(tmp_path)
    internet = _find(terms, "The Internet")
    assert internet is not None
    assert internet.tier == "B" and internet.type == "term"
    assert internet.source == "intro/chapter_a.md"
    assert internet.definition == "" and internet.zh == "" and internet.policy == ""
    assert _find(terms, "Best Effort Delivery") is not None  # ### 标题同样恒保留
    routing = _find(terms, "Routing State")
    assert routing is not None and routing.source == "routing/chapter_b.md"


def test_extract_frequency_filter(tmp_path):
    terms = _extract_terms(tmp_path)
    # 出现于 2 个文件 → 保留
    best_effort = _find(terms, "best effort")
    assert best_effort is not None and best_effort.tier == "B"
    assert _find(terms, "Quality of Service") is not None  # \textbf 双文件
    assert _find(terms, "Round Trip Time") is not None  # \textit 双文件
    # 仅 1 个文件 → 丢弃
    assert _find(terms, "control plane") is None
    assert _find(terms, "Forwarding Table") is None
    assert _find(terms, "Internet") is None  # 单文件加粗；"The Internet" 是另一词条


def test_extract_abbrev_pairs(tmp_path):
    terms = _extract_terms(tmp_path)
    for abbrev, expansion in (("TCP", "Transmission Control Protocol"),
                              ("UDP", "User Datagram Protocol"),
                              ("BGP", "Border Gateway Protocol")):
        term = _find(terms, abbrev)
        assert term is not None, abbrev
        assert term.tier == "B" and term.type == "acronym"
        assert term.aliases == [expansion]


def test_extract_code_and_frontmatter_excluded(tmp_path):
    terms = _extract_terms(tmp_path)
    assert _find(terms, "FKE") is None  # 围栏代码块内的缩写模式
    assert _find(terms, "BoldInCode") is None  # 围栏代码块内的 \textbf
    assert _find(terms, "OTC") is None  # 行内代码内的缩写模式
    assert _find(terms, "BT") is None  # frontmatter 内的缩写模式


def test_extract_exclude_dirs_skipped(tmp_path):
    terms = _extract_terms(tmp_path)
    assert _find(terms, "Excluded Nested") is None
    assert _find(terms, "Excluded Snippet") is None


def test_extract_merge_a_over_b_and_alias_union(tmp_path):
    terms = _extract_terms(tmp_path)
    # 章节链接文本 "reliability"（2 文件）并入 Tier A "Reliability"，不产生第二词条
    reliability_hits = [t for t in terms if t.term.casefold() == "reliability"]
    assert len(reliability_hits) == 1
    assert reliability_hits[0].tier == "A"
    # 章节缩写对给出另一展开（Maximum Transfer Unit）→ 并入 Tier A MTU 的 aliases
    mtu = _find(terms, "MTU")
    assert mtu.aliases == ["Maximum Transmission Unit", "Maximum Transfer Unit"]


# ---------------------------------------------------------------------------
# fetch（本地 git 仓库覆写 repo_url，全离线）
# ---------------------------------------------------------------------------


def _run_git(args: list[str], cwd: Path) -> str:
    proc = subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                          text=True, encoding="utf-8", check=True)
    return proc.stdout.strip()


def _make_local_repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "srcrepo"
    repo.mkdir(parents=True)
    (repo / "glossary.md").write_text(
        "<table><tbody><tr><td>Maximum Transmission Unit (MTU)</td>"
        "<td>The largest size packet a link can carry.</td></tr></tbody></table>\n",
        encoding="utf-8")
    intro = repo / "intro"
    intro.mkdir()
    (intro / "guide.md").write_text(
        "## Basics\n\nThe **Internet** is a network of networks.\n\n"
        "Transmission Control Protocol (TCP) carries most traffic.\n",
        encoding="utf-8")
    _run_git(["init"], cwd=repo)
    _run_git(["add", "glossary.md"], cwd=repo)
    _run_git(["add", "intro/guide.md"], cwd=repo)
    _run_git([*_GIT_IDENTITY, "commit", "-m", "init"], cwd=repo)
    return repo, _run_git(["rev-parse", "HEAD"], cwd=repo)


def _local_plugin(tmp_path: Path) -> tuple[Plugin, Path, str]:
    repo, head = _make_local_repo(tmp_path)
    plugin = Plugin()
    plugin.repo_url = str(repo)
    return plugin, repo, head


def test_fetch_clones_local_repo_and_pins_head(tmp_path):
    plugin, _repo, head = _local_plugin(tmp_path)
    materials = tmp_path / "materials"

    version = plugin.fetch(materials)

    assert version == head
    assert (materials / "textbook" / ".git").is_dir()
    assert (materials / "textbook" / "glossary.md").is_file()


def test_fetch_idempotent_no_reclone(tmp_path):
    plugin, repo, head = _local_plugin(tmp_path)
    materials = tmp_path / "materials"
    assert plugin.fetch(materials) == head

    # 源仓库前进一个提交；无 force 的再次 fetch 不重 clone，仍 pin 旧 HEAD
    (repo / "extra.md").write_text("x\n", encoding="utf-8")
    _run_git(["add", "extra.md"], cwd=repo)
    _run_git([*_GIT_IDENTITY, "commit", "-m", "second"], cwd=repo)

    assert plugin.fetch(materials) == head
    assert not (materials / "textbook" / "extra.md").exists()


def test_fetch_force_reclones(tmp_path):
    plugin, repo, _head = _local_plugin(tmp_path)
    materials = tmp_path / "materials"
    plugin.fetch(materials)

    (repo / "extra.md").write_text("x\n", encoding="utf-8")
    _run_git(["add", "extra.md"], cwd=repo)
    _run_git([*_GIT_IDENTITY, "commit", "-m", "second"], cwd=repo)
    new_head = _run_git(["rev-parse", "HEAD"], cwd=repo)

    assert plugin.fetch(materials, force=True) == new_head
    assert (materials / "textbook" / "extra.md").exists()  # 新提交已进入


def test_fetch_failure_clear_error(tmp_path):
    plugin = Plugin()
    plugin.repo_url = str(tmp_path / "no_such_repo")
    with pytest.raises(RuntimeError, match="clone"):
        plugin.fetch(tmp_path / "materials")


# ---------------------------------------------------------------------------
# 引擎集成：build fetch/extract 全链路（本地仓库，临时 root）
# ---------------------------------------------------------------------------


def test_build_pipeline_with_local_repo(tmp_path):
    from glossary_engine.build import build_extract, build_fetch
    from glossary_engine.loader import load_plugin

    repo, head = _make_local_repo(tmp_path / "repo")
    plugin = load_plugin("cs168")
    plugin.repo_url = str(repo)  # 离线：覆写为本地仓库
    course_dir = tmp_path / "glossary" / "cs168"

    assert build_fetch(plugin, course_dir) == head
    assert (course_dir / ".version").read_text(encoding="utf-8") == head

    pool = build_extract(plugin, course_dir)
    assert pool["course"] == "cs168"
    assert pool["source_repo"] == "berkeley-cs168/textbook"
    assert pool["source_commit"] == head
    assert len(pool["terms"]) > 0
    assert any(item["term"] == "MTU" for item in pool["terms"])
