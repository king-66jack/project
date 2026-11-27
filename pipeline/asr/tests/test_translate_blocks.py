"""翻译块构造单测（M11，全离线；cfg 真实 config.yaml + 注入覆盖）。

覆盖（M11 验收清单）：句组原子不跨块 / cue 与词数上限 / 单句组超限
独占 + 警告 / 术语命中（term+aliases、casefold、短缩写大小写敏感）/
自动缩块（预算门弹出句组；单句组仍超限警告保留）/ 双语锚与空缓存
兜底 / domain 读取与兜底 / compact payload / payload 预算门
（估算 token <= llm.max_prompt_tokens）。

不依赖 GPU / Ollama / 网络 / 真实数据；templates 与 courses 通过
build_blocks 的关键字注入（镜像 arbitrate.build_task 可测性约定）。
"""

import json
import types

import pytest

from pipeline import payload
from pipeline.config import load_config
from pipeline.schema import Cue
from pipeline.translate_blocks import DEFAULT_DOMAIN, build_blocks

CFG = load_config()

DOMAIN = "计算机网络 / Internet architecture and protocols"
MAX_TOKENS = int(CFG["llm"]["max_prompt_tokens"])


def _courses_yaml(tmp_path, domain=DOMAIN):
    path = tmp_path / "courses.yaml"
    lines = ["courses:", "  cs168:", "    videos: []"]
    if domain is not None:
        lines.append(f'    domain: "{domain}"')
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _glossary(extra=()):
    """canned glossary（形状对齐 glossary.json，5 条覆盖各匹配分支）。"""
    terms = [
        {"term": "BGP", "aliases": ["Border Gateway Protocol"],
         "type": "acronym", "tier": "A", "policy": "keep", "zh": "BGP",
         "source": "test"},
        {"term": "congestion control", "aliases": [], "type": "term",
         "tier": "B", "policy": "translate", "zh": "拥塞控制",
         "source": "test"},
        {"term": "router", "aliases": [], "type": "term", "tier": "A",
         "policy": "translate", "zh": "路由器", "source": "test"},
        {"term": "AS", "aliases": [], "type": "term", "tier": "B",
         "policy": "keep", "zh": "AS", "source": "test"},
    ]
    terms.extend(extra)
    return {"course": "cs168", "terms": terms}


def _cue(cid, sid, lines, start=0.0, dur=4.0):
    words = sum(len(line.split()) for line in lines)
    return Cue(cue_id=cid, sentence_id=sid,
               word_span=(cid * 10, cid * 10 + words),
               start=start, end=start + dur,
               en_lines=list(lines), zh_lines=[])


# 4 句 x 6 cue：每句 39/36 词左右，两句一块（12 cue <= 15、~75 词 <= 250）
_PLAN = [
    # sid 0：congestion control / router / AS 命中；小写 bgp 不命中
    [["we start with", "the basics of"],
     ["congestion control in", "packet networks"],
     ["the router forwards", "each packet carefully"],
     ["and the queue grows", "very quickly here"],
     ["when the AS announces", "new routes today"],
     ["we can can see", "the bgp table now"]],
    # sid 1：小写 alias "border gateway protocol" 命中 BGP
    [["recall that border", "gateway protocol speaks"],
     ["between autonomous", "systems every day"],
     ["the routers exchange", "paths with neighbors"],
     ["policies decide which", "routes get advertised"],
     ["we measure delay", "and packet loss"],
     ["in the next lecture", "we continue this"]],
    # sid 2 / sid 3：填充句
    [["now let us look at", "a simple example"],
     ["imagine two hosts", "connected by a link"],
     ["the sender pushes", "bytes very quickly"],
     ["the receiver reads", "them one by one"],
     ["buffers fill up fast", "when rates differ"],
     ["so we need control", "schemes for that"]],
    [["this ends the first", "part of today"],
     ["next time we study", "routing tables more"],
     ["please read chapter", "three before class"],
     ["exercises are due", "on friday evening"],
     ["bring your questions", "to office hours"],
     ["thank you for now"]],
]


def _cues_basic(start_cid=0, start_sid=0):
    cues = []
    cid = start_cid
    for si, plan in enumerate(_PLAN):
        sid = start_sid + si
        for lines in plan:
            cues.append(_cue(cid, sid, lines))
            cid += 1
    return cues


def _cues_small():
    """缩块测试专用：4 句 x 6 cue，短行压低 payload（单组 ~180 est、
    两组 ~280 est，预算门 230 居中，两侧余量充足且全确定性）。"""
    cues = []
    cid = 0
    for sid in range(4):
        for _ in range(6):
            cues.append(_cue(cid, sid, ["alpha beta gamma"]))
            cid += 1
    return cues


def _cfg(**overrides):
    cfg = load_config()
    for dotted, value in overrides.items():
        section, key = dotted.split("__")
        cfg[section][key] = value
    return cfg


def _build(cues, glossary, tmp_path, cfg=CFG, translations=None, **kwargs):
    return build_blocks(cues, glossary, translations or {}, cfg,
                        courses_path=_courses_yaml(tmp_path), **kwargs)


def _tiny_template(tmp_path):
    """极小模板（缩块测试用：单句组可入预算、两句组超限）。"""
    base = tmp_path / "tpl"
    base.mkdir(exist_ok=True)
    (base / "translate.md").write_text(
        "角色 {{domain}}。\n材料：\n{{payload}}", encoding="utf-8")
    return base


# ---------------------------------------------------------------------------
# 块结构：句组原子 / 上限 / 分区
# ---------------------------------------------------------------------------


def test_empty_cues_returns_empty_list(tmp_path):
    assert _build([], _glossary(), tmp_path) == []


def test_sentence_groups_never_span_blocks(tmp_path):
    blocks = _build(_cues_basic(), _glossary(), tmp_path)
    assert [b.no for b in blocks] == [1, 2]  # 4 句 -> 两句一块
    all_ids = [cid for b in blocks for cid in b.cue_ids]
    assert all_ids == list(range(24))  # 分区：不重不漏、保持构造序
    for block in blocks:
        cue_by_id = {cue.cue_id: cue for cue in block.cues}
        assert len({cue.sentence_id for cue in block.cues}) <= 2
        # 每个句组（sentence_id 游程）完整落在单块内
        for group in block.groups:
            assert len({cue_by_id[i].sentence_id for i in group}) == 1
    assert blocks[0].groups == [list(range(0, 6)), list(range(6, 12))]
    assert blocks[1].groups == [list(range(12, 18)), list(range(18, 24))]


def test_block_limits_respected(tmp_path):
    blocks = _build(_cues_basic(), _glossary(), tmp_path)
    for block in blocks:
        assert len(block.cue_ids) <= int(CFG["translate"]["block_max_cues"])
        assert block.en_words <= int(CFG["translate"]["block_max_words"])


def test_word_limit_starts_new_block(tmp_path):
    cfg = _cfg(translate__block_max_words=50)  # 单句 ~39/36 词：一句一块
    blocks = _build(_cues_basic(), _glossary(), tmp_path, cfg=cfg)
    assert len(blocks) == 4
    for block in blocks:
        assert block.en_words <= 50
        sids = {cue.sentence_id for cue in block.cues}
        assert len(sids) == 1  # 句组原子：每块恰好一个句


def test_117_cue_sentence_group_split_into_budget_blocks(tmp_path, capsys):
    """B3/B4：117 cue 单句组按 cue 边界细分，每块 prompt <= 预算。"""
    cues = [_cue(i, 0, ["one two three"]) for i in range(117)]
    stats: dict = {}
    blocks = build_blocks(
        cues, None, {}, CFG, courses_path=_courses_yaml(tmp_path),
        stats=stats)
    assert stats["sentence_group_split"] == 1
    assert len(blocks) > 1
    assert [cid for b in blocks for cid in b.cue_ids] == list(range(117))
    assert all(len(b.cue_ids) <= int(CFG["translate"]["block_max_cues"])
               for b in blocks)
    assert all(b.en_words <= int(CFG["translate"]["block_max_words"])
               for b in blocks)
    assert all(payload.estimate_tokens(b.prompt) <= MAX_TOKENS
               for b in blocks)
    assert "句组拆分（退化例外）" in capsys.readouterr().out


def test_oversize_single_group_split_by_cue_boundary(tmp_path, capsys):
    """B3：超限句组按 cue 边界拆分，不再整组独占超预算。"""
    cues = [_cue(i, 0, ["word one", "two three"]) for i in range(20)]
    cues += _cues_basic(start_cid=20, start_sid=1)
    blocks = _build(cues, _glossary(), tmp_path)
    assert len(blocks) == 4  # 20 cue 组拆 15+5，其余基本组继续贪心合块
    assert [cid for b in blocks for cid in b.cue_ids] == list(range(44))
    assert blocks[0].cue_ids == list(range(15))
    for block in blocks:
        assert len(block.cue_ids) <= int(CFG["translate"]["block_max_cues"])
        assert block.en_words <= int(CFG["translate"]["block_max_words"])
    assert "句组拆分（退化例外）" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# 术语注入（§7.4 口径精确命中）
# ---------------------------------------------------------------------------


def test_term_hits_and_attribution(tmp_path):
    blocks = _build(_cues_basic(), _glossary(), tmp_path)
    by_cue = blocks[0].terms_by_cue
    assert by_cue[1] == [{"term": "congestion control", "zh": "拥塞控制",
                          "policy": "translate"}]
    assert by_cue[2] == [{"term": "router", "zh": "路由器",
                          "policy": "translate"}]
    assert by_cue[4] == [{"term": "AS", "zh": "AS", "policy": "keep"}]
    assert 5 not in by_cue  # 小写 bgp：短缩写大小写敏感，不命中
    assert by_cue[6] == [{"term": "BGP", "zh": "BGP", "policy": "keep"}]
    # 块级去重保序（块级扫描序：宽度升、起点升，同 nlp_a 命中序）
    assert [t["term"] for t in blocks[0].terms] == [
        "router", "AS", "congestion control", "BGP"]


def test_term_alias_casefold_and_short_acro_case(tmp_path):
    glossary = _glossary(extra=[
        {"term": "queueing delay", "aliases": ["queuing delay"],
         "type": "term", "tier": "B", "policy": "translate",
         "zh": "排队时延", "source": "test"}])
    cues = [
        _cue(0, 0, ["Queuing delay hurts"]),          # alias 小写命中
        _cue(1, 0, ["as we said before"]),            # 小写 as 不命中 AS
        _cue(2, 0, ["the AS path here"]),             # 大写 AS 命中
    ]
    blocks = _build(cues, glossary, tmp_path)
    by_cue = blocks[0].terms_by_cue
    assert by_cue[0] == [{"term": "queueing delay", "zh": "排队时延",
                          "policy": "translate"}]
    assert 1 not in by_cue
    assert by_cue[2] == [{"term": "AS", "zh": "AS", "policy": "keep"}]


def test_literal_surface_disambiguates_same_normalized_terms(tmp_path):
    """DCTCP 与 DC-TCP 归一后同形；原文 literal 决定注入哪一个。"""
    glossary = {"course": "cs168", "terms": [
        {"term": "DC-TCP", "aliases": [], "type": "term", "tier": "A",
         "policy": "keep", "zh": "DC-TCP", "source": "test"},
        {"term": "DCTCP", "aliases": [], "type": "term", "tier": "A",
         "policy": "keep", "zh": "DCTCP", "source": "test"},
    ]}
    cues = [
        _cue(0, 0, ["DC-TCP is one variant."]),
        _cue(1, 1, ["DCTCP is another variant."]),
    ]
    blocks = _build(cues, glossary, tmp_path)
    by_cue = blocks[0].terms_by_cue
    assert [t["term"] for t in by_cue[0]] == ["DC-TCP"]
    assert [t["term"] for t in by_cue[1]] == ["DCTCP"]


def test_glossary_none_means_no_terms(tmp_path):
    blocks = _build(_cues_basic(), None, tmp_path)
    assert all(block.terms == [] for block in blocks)
    assert all(block.terms_by_cue == {} for block in blocks)


# ---------------------------------------------------------------------------
# 上下文锚（E）
# ---------------------------------------------------------------------------


def test_anchor_bilingual_when_cache_complete(tmp_path):
    translations = {cid: f"译{cid}" for cid in range(12)}  # 前块全部有译文
    blocks = _build(_cues_basic(), _glossary(), tmp_path,
                    translations=translations)
    anchor = blocks[1].anchor
    assert len(anchor) == 2  # anchor_sentences = 2：前块尾两句
    # 第 1 项 = 前块倒数第 2 句（sid 0，cue 0-5）
    en0 = " ".join(line for cid in range(6)
                   for line in _cues_basic()[cid].en_lines)
    assert anchor[0]["en"] == en0
    assert anchor[0]["zh"] == "".join(f"译{cid}" for cid in range(6))
    assert anchor[1]["en"] == " ".join(
        line for cid in range(6, 12) for line in _cues_basic()[cid].en_lines)
    assert anchor[1]["zh"] == "".join(f"译{cid}" for cid in range(6, 12))
    assert blocks[0].anchor == []  # 首块无锚


def test_anchor_en_only_when_cache_empty(tmp_path):
    blocks = _build(_cues_basic(), _glossary(), tmp_path)  # 空 M12 缓存
    anchor = blocks[1].anchor
    assert len(anchor) == 2
    assert all(set(e) == {"en"} for e in anchor)  # 兜底仅英文


def test_anchor_partial_cache_per_sentence(tmp_path):
    translations = {cid: f"第{cid}句译文\n第二行" for cid in range(6)}
    blocks = _build(_cues_basic(), _glossary(), tmp_path,
                    translations=translations)
    anchor = blocks[1].anchor
    assert set(anchor[0]) == {"en", "zh"}  # sid 0 全部有译文 -> 双语
    assert "\n" not in anchor[0]["zh"]     # 锚为流文本，剥除换行
    assert set(anchor[1]) == {"en"}        # sid 1 无译文 -> 仅英文


# ---------------------------------------------------------------------------
# 自动缩块（D）与 payload 预算门
# ---------------------------------------------------------------------------


def test_shrink_pops_tail_group_until_within_budget(tmp_path, capsys):
    base = _tiny_template(tmp_path)
    # 缩块行为与锚解耦（anchor_sentences=0）；短行 fixture 下单组 ~170 est、
    # 两组 ~315 est，预算门 240 居中，两侧余量充足且全确定性
    cfg = _cfg(llm__max_prompt_tokens=240, translate__anchor_sentences=0)
    blocks = build_blocks(_cues_small(), None, {}, cfg,
                          courses_path=_courses_yaml(tmp_path),
                          templates_dir=base)
    out = capsys.readouterr().out
    assert len(blocks) == 4  # 两句一块 -> 缩为一句一块
    for block in blocks:
        assert len(block.groups) == 1  # 缩块以句组为单位，原子保持
        assert len({cue.sentence_id for cue in block.cues}) == 1
        assert payload.estimate_tokens(block.prompt) <= 240
    assert out.count("自动缩块") == 3  # 块 1/2/3 各弹出一次尾句组
    assert "仅剩单句组仍超" not in out  # 未退化到警告保留分支


def test_shrink_single_group_warns_and_keeps(tmp_path, capsys):
    base = _tiny_template(tmp_path)
    cfg = _cfg(llm__max_prompt_tokens=10)  # 荒谬小预算：单句组也放不下
    blocks = build_blocks(_cues_small(), None, {}, cfg,
                          courses_path=_courses_yaml(tmp_path),
                          templates_dir=base)
    out = capsys.readouterr().out
    assert len(blocks) == 4
    for block in blocks:
        assert len(block.groups) == 1  # 禁止拆句组：整组保留
    assert out.count("仅剩单句组仍超") == 4


def test_payload_budget_gate_with_real_template(tmp_path):
    blocks = _build(_cues_basic(), _glossary(), tmp_path)
    assert blocks  # 有产出
    for block in blocks:
        assert payload.estimate_tokens(block.prompt) <= MAX_TOKENS
        assert DOMAIN in block.prompt            # {{domain}} 已渲染
        assert "{{payload}}" not in block.prompt  # {{payload}} 已注入
        assert "{{domain}}" not in block.prompt
        assert block.prompt.endswith(block.payload_json + "\n")  # payload 收尾


def test_payload_is_compact_json(tmp_path):
    blocks = _build(_cues_basic(), _glossary(), tmp_path)
    for block in blocks:
        assert block.payload_json == json.dumps(
            block.payload, ensure_ascii=False)  # 无 indent（M10b F）
        assert '"cues": [{"id"' in block.prompt  # 紧凑注入实证
        assert list(block.payload) == ["anchor", "terms", "cues"]
        first = block.payload["cues"][0]
        assert set(first) == {"id", "group", "en", "sec"}
        assert first["id"] == block.cue_ids[0]
        assert first["group"] == 1


# ---------------------------------------------------------------------------
# Part 0 修正（M12）：块级注入 / 形态变体 / 全 tier / 短缩写守卫
# ---------------------------------------------------------------------------


def test_morph_and_space_variants_injected(tmp_path):
    """形态/空格变体命中即注入：data center / data centers -> Datacenters。

    窗口宽与 surface 宽不同（2-token 窗口命中 1 词 surface），跨宽度
    morph 索引生效；三种变体均归因到各自 cue（cue 内完整出现）。
    """
    glossary = {"course": "cs168", "terms": [
        {"term": "Datacenters", "aliases": [], "type": "term", "tier": "A",
         "policy": "translate", "zh": "数据中心", "source": "test"}]}
    cues = [
        _cue(0, 0, ["how data centers are"]),  # 复数 + 分词
        _cue(1, 0, ["one huge datacenter"]),   # 连写单数
        _cue(2, 0, ["a data center is"]),      # 单数 + 分词
    ]
    blocks = _build(cues, glossary, tmp_path)
    terms = blocks[0].terms
    assert len(terms) == 1
    assert terms[0]["term"] == "Datacenters"
    assert terms[0]["zh"] == "数据中心"
    assert terms[0]["policy"] == "translate"
    assert set(blocks[0].terms_by_cue) == {0, 1, 2}


def test_cross_cue_span_injected_but_not_attributed(tmp_path):
    """块级注入：多词术语跨 cue 边界命中 -> 注入 zh 但不进 terms_by_cue。"""
    glossary = {"course": "cs168", "terms": [
        {"term": "data center", "aliases": [], "type": "term", "tier": "B",
         "policy": "translate", "zh": "数据中心", "source": "test"}]}
    cues = [
        _cue(0, 0, ["we studied data"]),   # "data" 在 cue 0 尾
        _cue(1, 1, ["center design next"]),  # "center" 在 cue 1 首
        _cue(2, 2, ["plain words only"]),
    ]
    blocks = _build(cues, glossary, tmp_path)
    block = blocks[0]
    assert [t["term"] for t in block.terms] == ["data center"]  # 注入成功
    assert block.terms_by_cue == {}  # 跨 cue：不归因（校验保持 cue 内）


def test_intra_cue_hit_preferred_over_cross_cue(tmp_path):
    """同术语既有跨 cue 命中又有 cue 内命中 -> 归因到 cue 内那次。"""
    glossary = {"course": "cs168", "terms": [
        {"term": "data center", "aliases": [], "type": "term", "tier": "B",
         "policy": "translate", "zh": "数据中心", "source": "test"}]}
    cues = [
        _cue(0, 0, ["we studied data"]),      # 跨 cue 命中（先出现）
        _cue(1, 1, ["center design here"]),
        _cue(2, 2, ["a data center works"]),  # cue 内命中（后出现）
    ]
    blocks = _build(cues, glossary, tmp_path)
    assert [t["term"] for t in blocks[0].terms] == ["data center"]
    assert set(blocks[0].terms_by_cue) == {2}


def test_injection_uses_all_tiers(tmp_path):
    """全 tier 注入：correction_tiers 只管纠错通道，Tier C 也注入。"""
    glossary = {"course": "cs168", "terms": [
        {"term": "east west traffic", "aliases": [], "type": "term",
         "tier": "C", "policy": "translate", "zh": "东西向流量",
         "source": "test"},
        {"term": "packets", "aliases": [], "type": "term", "tier": "B",
         "policy": "translate", "zh": "数据包", "source": "test"},
        {"term": "Internet", "aliases": [], "type": "term", "tier": "A",
         "policy": "translate", "zh": "互联网", "source": "test"}]}
    cues = [_cue(0, 0, ["east west traffic among packets on the Internet"])]
    blocks = _build(cues, glossary, tmp_path)
    names = [t["term"] for t in blocks[0].terms]
    # 扫描序（宽度升、起点升）：w1 的 packets/Internet 先于 w3 的多词术语
    assert names == ["packets", "Internet", "east west traffic"]  # C/B/A 全注入
    assert set(blocks[0].terms_by_cue) == {0}


def test_short_acronym_morph_guard(tmp_path):
    """短缩写不走 morph："as" 不得经 morph 注入 AS（morph 同键陷阱）。"""
    glossary = {"course": "cs168", "terms": [
        {"term": "AS", "aliases": [], "type": "term", "tier": "B",
         "policy": "keep", "zh": "AS", "source": "test"}]}
    cues = [_cue(0, 0, ["as we said before"]),   # morph 同键但必须不命中
            _cue(1, 1, ["the AS path here"])]    # 大小写敏感精确命中
    blocks = _build(cues, glossary, tmp_path)
    assert [t["term"] for t in blocks[0].terms] == ["AS"]
    assert set(blocks[0].terms_by_cue) == {1}


# ---------------------------------------------------------------------------
# domain（courses.yaml，用户填写；禁止硬编码课程名）
# ---------------------------------------------------------------------------


def test_domain_from_courses_yaml(tmp_path):
    blocks = _build(_cues_basic(), _glossary(), tmp_path)
    assert all(block.domain == DOMAIN for block in blocks)


def test_domain_fallback_when_missing(tmp_path, capsys):
    path = _courses_yaml(tmp_path, domain=None)
    blocks = build_blocks(_cues_basic(), _glossary(), {}, CFG,
                          courses_path=path)
    out = capsys.readouterr().out
    assert all(block.domain == DEFAULT_DOMAIN for block in blocks)
    assert DEFAULT_DOMAIN in blocks[0].prompt
    assert "未配置 domain" in out


def test_domain_fallback_without_glossary(tmp_path, capsys):
    blocks = _build(_cues_basic(), None, tmp_path)  # 无 glossary -> 无 course
    out = capsys.readouterr().out
    assert all(block.domain == DEFAULT_DOMAIN for block in blocks)
    assert "未配置 domain" in out
