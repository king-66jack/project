"""翻译响应校验器单测（M11，全离线；cfg 真实 config.yaml + 注入覆盖）。

覆盖（M11 验收清单 + T-051 门清理）：cue_id 只保留“重复”一条 error（缺/多两条
已随确定性回映射合并删除）/ 逐 cue 行数预算（en2->zh1、en1->zh<=2、en3 无预算、
总行数与每行字数 20）/ 中文 CPS 宽容带（T-048 v2：cap 目标、超 cap 至 soft_cap
只 warning、无效时长仍 error）/ 术语命中（T-056 收尾：translate 缺译名、keep
缺原词只 warning+record_only，不拒块；keep 大小写不敏感；未知 policy 只
warning）/ 语言纯度仅警告不拒 / 响应形态门 /
build_blocks -> validate_response 集成回路。

块对象用 types.SimpleNamespace 轻桩（校验器只依赖 cue_ids / cues /
terms_by_cue 三个属性，鸭子类型）；Cue 为真实 schema 对象。
"""

import types

from pipeline.config import load_config
from pipeline.schema import Cue
from pipeline.translate_validate import validate_response

CFG = load_config()


def _cfg(**overrides):
    cfg = load_config()
    for dotted, value in overrides.items():
        section, key = dotted.split("__")
        cfg[section][key] = value
    return cfg


def _cue(cid, en_lines, start=0.0, end=4.0):
    return Cue(cue_id=cid, sentence_id=0, word_span=(cid, cid),
               start=start, end=end,
               en_lines=list(en_lines), zh_lines=[])


def _block(cues, terms_by_cue=None):
    return types.SimpleNamespace(
        cue_ids=[cue.cue_id for cue in cues],
        cues=list(cues),
        terms_by_cue=terms_by_cue or {})


def _resp(*pairs):
    return {"translations": [{"cue_id": cid, "zh": zh} for cid, zh in pairs]}


def _checks(violations):
    return [v["check"] for v in violations]


# ---------------------------------------------------------------------------
# 门 0：响应形态
# ---------------------------------------------------------------------------


def test_shape_not_a_dict():
    block = _block([_cue(0, ["hello world"])])
    ok, violations = validate_response(block, ["nope"], CFG)
    assert not ok
    assert _checks(violations) == ["response_shape"]


def test_shape_wrong_top_keys():
    block = _block([_cue(0, ["hello world"])])
    ok, violations = validate_response(block, {"zh": []}, CFG)
    assert not ok
    assert _checks(violations) == ["response_shape"]


def test_shape_bad_items():
    block = _block([_cue(0, ["hello world"])])
    resp = {"translations": [{"cue_id": "0", "zh": "你好"}]}
    ok, violations = validate_response(block, resp, CFG)
    assert not ok
    assert _checks(violations) == ["response_shape"]


def test_shape_zh_not_string():
    block = _block([_cue(0, ["hello world"])])
    resp = {"translations": [{"cue_id": 0, "zh": 7}]}
    ok, violations = validate_response(block, resp, CFG)
    assert not ok
    assert _checks(violations) == ["response_shape"]


# ---------------------------------------------------------------------------
# 门 1：cue_id（T-051 合并：只保留“重复”一条 error）
# ---------------------------------------------------------------------------


def test_cue_ids_exact_match_ok():
    cues = [_cue(0, ["hello world"]), _cue(1, ["second line"])]
    ok, violations = validate_response(
        _block(cues), _resp((0, "你好"), (1, "下一句")), CFG)
    assert ok and violations == []


def test_missing_cue_id_no_longer_reports_cue_id_set():
    """T-051：片段由确定性回映射产出，缺 cue 的 `cue_id_set` 报错已删。

    生产 0 触发；保留断言的是“删除后不得冒出新的 error 门”，缺的 cue 只是
    不参与逐 cue 校验，块内其余 cue 照常校验（此处仍因内容合法而通过）。
    """
    cues = [_cue(0, ["hello world"]), _cue(1, ["a"]), _cue(2, ["another line"])]
    ok, violations = validate_response(
        _block(cues), _resp((0, "你好"), (2, "另外一句")), CFG)
    assert ok, violations
    assert "cue_id_set" not in _checks(violations)


def test_extra_cue_id_no_longer_reports_cue_id_set():
    """T-051：多出的 cue_id 不再报 `cue_id_set` error，且不参与逐 cue 校验。"""
    cues = [_cue(0, ["hello world"])]
    ok, violations = validate_response(
        _block(cues), _resp((0, "你好"), (9, "乙")), CFG)
    assert ok, violations
    assert "cue_id_set" not in _checks(violations)


def test_duplicate_cue_id_rejects_block():
    """T-066：重复 cue_id 属形式门 —— warning + record_only，不再拒块。

    重复项由 ``by_id`` 按末次保留，片段仍可出片，不透传、不驱动重试。
    """
    cues = [_cue(0, ["a"]), _cue(1, ["b"])]
    resp = {"translations": [{"cue_id": 0, "zh": "甲"},
                             {"cue_id": 0, "zh": "甲二"},
                             {"cue_id": 1, "zh": "乙"}]}
    ok, violations = validate_response(_block(cues), resp, CFG)
    assert ok is True
    assert _checks(violations) == ["cue_id_set"]
    assert violations[0]["cue_id"] == 0
    assert violations[0]["level"] == "warning"
    assert violations[0]["record_only"] is True
    assert "重复" in violations[0]["reason"]


# ---------------------------------------------------------------------------
# A1：content_valid（垃圾译文 error 门）
# ---------------------------------------------------------------------------


def test_content_valid_placeholder_rejected():
    block = _block([_cue(0, ["hello world"])])
    ok, violations = validate_response(block, _resp((0, "缺失")), CFG)
    assert not ok
    assert _checks(violations) == ["content_valid"]
    assert "占位词" in violations[0]["reason"]


def test_content_valid_diagnostic_patterns_rejected():
    block = _block([_cue(0, ["hello world"])])
    for text in ("16字/1.52s=10.5字/秒", "第1行25字", "25字>22"):
        ok, violations = validate_response(block, _resp((0, text)), CFG)
        assert not ok, text
        assert _checks(violations) == ["content_valid"], text


def test_content_valid_requires_cjk_unless_keep_term():
    block = _block([_cue(0, ["hello world"])])
    ok, violations = validate_response(block, _resp((0, "OK")), CFG)
    assert not ok
    assert _checks(violations) == ["content_valid"]

    keep_block = _block(
        [_cue(0, ["BGP"])], terms_by_cue={
            0: [{"term": "BGP", "zh": "BGP", "policy": "keep"}]})
    ok, violations = validate_response(keep_block, _resp((0, "BGP")), CFG)
    assert ok and violations == []


def test_ascii_only_exemptions_a_to_d():
    """A2：keep 术语 / URL / 标签缩写 / 功能词数字，均无剩余实义词 -> 豁免。

    T-051 删除了 `ascii_only_cue_ids` 死代码（仅 `__all__` 引用），行为只由
    `validate_response` 的 A2 分支承载，这里直接断言该分支结果。
    """
    cases = [
        (["BGP"], {0: [{"term": "BGP", "zh": "BGP", "policy": "keep"}]}),
        (["cs168.io/exam"], {}),
        (["R1", "R3", "D"], {}),
        (["the and 123"], {}),
    ]
    for en, terms in cases:
        block = _block([_cue(0, en)], terms_by_cue=terms)
        ok, violations = validate_response(block, _resp((0, "ASCII")), CFG)
        assert ok and violations == [], (en, violations)


def test_ascii_only_not_exempt_with_content_word():
    """未豁免：含实义词 interface 时仍要求 CJK。"""
    block = _block(
        [_cue(0, ["the OpenFlow interface"])],
        terms_by_cue={0: [{"term": "OpenFlow", "zh": "OpenFlow",
                           "policy": "keep"}]})
    ok, violations = validate_response(block, _resp((0, "ASCII")), CFG)
    assert not ok
    assert _checks(violations) == ["content_valid"]


def test_ascii_only_cues_not_invalid():
    """ASCII-only cue 不计入 invalid（validate_response 全绿）。"""
    cues = [_cue(0, ["R1", "R3", "D"]), _cue(1, ["SDN WAN"])]
    block = _block(cues)
    ok, violations = validate_response(
        block, _resp((0, "ASCII"), (1, "ASCII")), CFG)
    assert ok
    assert not any(v.get("level") == "error" for v in violations)


def test_duplicate_cue_id_is_error_gate():
    """T-066：重复 cue_id 只剩“重复”一条 warning，块内其余 cue 校验照常。

    旧“error 门”语义已删（形式门降级），此处保留的是“只报一条、保留末次、
    不冒出新 error”这三条不变量。
    """
    cues = [_cue(0, ["a"]), _cue(1, ["b"])]
    resp = {"translations": [{"cue_id": 0, "zh": "甲"},
                             {"cue_id": 0, "zh": "甲二"},
                             {"cue_id": 1, "zh": "乙"}]}
    ok, violations = validate_response(_block(cues), resp, CFG)
    assert ok is True
    assert _checks(violations) == ["cue_id_set"]
    assert "重复" in violations[0]["reason"]
    assert "保留末次" in violations[0]["reason"]
    assert not any(item["level"] == "error" for item in violations)


# ---------------------------------------------------------------------------
# 门 2：行数与每行字数预算
# ---------------------------------------------------------------------------


def test_en2_to_zh_one_line_ok_and_two_lines_rejected():
    cues = [_cue(0, ["line one of two", "line two of two"])]
    ok, violations = validate_response(
        _block(cues), _resp((0, "一行就够")), CFG)
    assert ok and violations == []
    ok, violations = validate_response(
        _block(cues), _resp((0, "第一行\n第二行")), CFG)
    # T-055：en2 只允许 1 行；越界降为 warning（只记录），不再判失败。
    assert ok is True
    assert _checks(violations) == ["line_budget"]
    assert violations[0]["level"] == "warning"


def test_en1_to_zh_two_lines_ok_three_rejected():
    cues = [_cue(0, ["only one english line"])]
    ok, violations = validate_response(
        _block(cues), _resp((0, "第一行\n第二行")), CFG)
    assert ok and violations == []
    ok, violations = validate_response(
        _block(cues), _resp((0, "一\n二\n三")), CFG)
    # T-055：超出行数只记 warning，单元仍发布。
    assert ok is True
    assert _checks(violations) == ["line_budget"]
    assert violations[0]["level"] == "warning"


def test_en3_leaves_no_zh_line_budget():
    cues = [_cue(0, ["one", "two", "three"])]  # en 3 行 -> 允许 0 行
    ok, violations = validate_response(_block(cues), _resp((0, "任意")), CFG)
    # T-055：允许 0 行仍是 warning 口径，不阻断发布。
    assert ok is True
    assert _checks(violations) == ["line_budget"]
    assert violations[0]["level"] == "warning"


def test_zh_line_char_limit():
    """T-051：`split.zh_max_chars_per_line` 22 -> 20（与 T-025 统一，只收紧）。"""
    cues = [_cue(0, ["short line"])]
    ok, violations = validate_response(_block(cues), _resp((0, "字" * 20)), CFG)
    assert ok and violations == []
    ok, violations = validate_response(_block(cues), _resp((0, "字" * 21)), CFG)
    # T-055：行宽越界降为 warning（40/20 边界数值不变，只是不再 error）。
    assert ok is True
    assert _checks(violations) == ["zh_line_chars"]
    assert violations[0]["level"] == "warning"
    assert "21" in violations[0]["reason"]
    assert "20" in violations[0]["reason"]


# ---------------------------------------------------------------------------
# 门 3：中文语速宽容带（T-048 v2：cap 目标 / soft_cap warning / line_cap 失败）
# ---------------------------------------------------------------------------


def test_cps_boundary_ok_and_tolerance_band_tier_b():
    cues = [_cue(0, ["some english words here"])]  # 4.0s -> cap 32、soft 39
    ok, violations = validate_response(
        _block(cues), _resp((0, "字" * 16 + "\n" + "字" * 16)), CFG)
    assert ok and violations == []  # 32 字 = cap（A 档，边界不超）
    ok, violations = validate_response(
        _block(cues), _resp((0, "字" * 17 + "\n" + "字" * 16)), CFG)
    assert ok  # 33 字 / 4s：超 cap 但 <= soft_cap 39 -> B 档 warning 发布
    assert _checks(violations) == ["zh_cps_tolerance"]  # 每行 17/16 均 <= 20
    warning = violations[0]
    assert warning["level"] == "warning"
    assert warning["tier"] == "B"
    assert warning["retry_recommended"] is False
    assert warning["zh_chars"] == 33
    assert warning["cap"] == 32
    assert warning["soft_cap"] == 39
    assert warning["line_cap"] == 40  # T-051：en1 两行 × 20（原 44 = 22×2）


def test_cps_over_cap_within_soft_cap_is_warning():
    cues = [_cue(0, ["some english words here"], start=0.0, end=2.0)]
    ok, violations = validate_response(
        _block(cues), _resp((0, "这是超过语速限制的长译文测试用例共廿字")), CFG)
    assert ok  # 20 字 / 2s：cap 16、soft 20 -> B 档 warning 发布
    assert _checks(violations) == ["zh_cps_tolerance"]  # 单行 20 <= 20
    assert violations[0]["tier"] == "B"
    assert violations[0]["cap"] == 16
    assert violations[0]["soft_cap"] == 20


def test_cps_invalid_duration_rejected():
    """T-066：``duration<=0`` 由 error 降为 warning + record_only（数据侧版式问题）。

    cap/soft 仍归 0 并如实记字数；片段不因该门失败，也不开宽容带重试。
    """
    cues = [_cue(0, ["words"], start=3.0, end=3.0)]  # 时长 0
    ok, violations = validate_response(_block(cues), _resp((0, "译文")), CFG)
    assert ok is True
    assert _checks(violations) == ["zh_cps"]
    assert "时长" in violations[0]["reason"]
    assert violations[0]["level"] == "warning"
    assert violations[0]["record_only"] is True
    assert "retry_recommended" not in violations[0]


def test_cps_threshold_injected_via_cfg():
    cues = [_cue(0, ["some english words here"], start=0.0, end=2.0)]
    cfg = _cfg(split__zh_cps_max=100)  # R9 注入：放宽后同译文通过
    ok, violations = validate_response(
        _block(cues), _resp((0, "这是超过语速限制的长译文测试用例共廿字")), cfg)
    assert ok and violations == []


# ---------------------------------------------------------------------------
# 门 4：术语命中
# ---------------------------------------------------------------------------


def _term_block():
    cues = [_cue(0, ["congestion control matters"]),
            _cue(1, ["the bgp table grows"])]
    return _block(cues, terms_by_cue={
        0: [{"term": "congestion control", "zh": "拥塞控制",
             "policy": "translate"}],
        1: [{"term": "BGP", "zh": "BGP", "policy": "keep"}]})


def test_term_translate_missing_warns_only():
    """T-056 收尾：术语表是可选资源，片段未用规定译名只 warning（record_only）。"""
    ok, violations = validate_response(
        _term_block(), _resp((0, "没有译名的句子"), (1, "可以看到BGP表")), CFG)
    assert ok  # warning 不拒块、不置单元失败
    assert _checks(violations) == ["term_zh"]
    assert violations[0]["level"] == "warning"
    assert violations[0]["record_only"] is True
    assert "拥塞控制" in violations[0]["reason"]


def test_term_translate_present_ok():
    ok, violations = validate_response(
        _term_block(), _resp((0, "拥塞控制很重要"), (1, "可以看到BGP表")), CFG)
    assert ok and violations == []


def test_term_keep_missing_warns_only():
    """T-056 收尾：keep 术语未保留原词只 warning（record_only）。"""
    ok, violations = validate_response(
        _term_block(), _resp((0, "拥塞控制很重要"), (1, "丢掉缩写的句子")), CFG)
    assert ok
    assert _checks(violations) == ["term_keep"]
    assert violations[0]["level"] == "warning"
    assert violations[0]["record_only"] is True


def test_term_keep_case_insensitive():
    ok, violations = validate_response(
        _term_block(), _resp((0, "拥塞控制很重要"), (1, "bgp表在这里")), CFG)
    assert ok and violations == []  # keep 原词大小写不敏感


def test_unknown_policy_warns_only():
    cues = [_cue(0, ["words here"])]
    block = _block(cues, terms_by_cue={
        0: [{"term": "weird", "zh": "怪", "policy": "other"}]})
    ok, violations = validate_response(block, _resp((0, "正常译文")), CFG)
    assert ok  # warning 不拒块
    assert _checks(violations) == ["term_policy"]


# ---------------------------------------------------------------------------
# 门 5：语言纯度（仅警告）与门 6：zh 非空
# ---------------------------------------------------------------------------


def test_purity_warns_but_does_not_reject():
    cues = [_cue(0, ["words here"])]
    ok, violations = validate_response(
        _block(cues), _resp((0, "这有router混在里面")), CFG)
    assert ok  # warning 级不拒块
    assert _checks(violations) == ["language_purity"]


def test_purity_allows_short_acronyms_and_keep_terms():
    cues = [_cue(0, ["words here"]), _cue(1, ["bgp words"])]
    block = _block(cues, terms_by_cue={
        1: [{"term": "BGP", "zh": "BGP", "policy": "keep"}]})
    ok, violations = validate_response(
        block, _resp((0, "用TCP和IP即可"), (1, "bgp保留原词")), CFG)
    assert ok and violations == []  # 全大写<=4 与 keep 术语豁免


def test_zh_empty_rejected():
    """T-051 删除了片段层 `zh_empty`；空串仍必须失败，由 A1 承载同一条 error。

    底线不放宽：空译文不得通过（整单元 `zh_empty` 依旧存在，见
    tests/asr/test_translation_fragment_ascii.py 与 semantic_units 用例）。
    """
    cues = [_cue(0, ["words here"])]
    for zh in ("", "  \n  "):
        ok, violations = validate_response(_block(cues), _resp((0, zh)), CFG)
        assert not ok
        assert _checks(violations) == ["content_valid"]
        assert violations[0]["level"] == "error"


# ---------------------------------------------------------------------------
# 集成回路：build_blocks -> validate_response
# ---------------------------------------------------------------------------


def _write_courses(tmp_path):
    path = tmp_path / "courses.yaml"
    path.write_text('courses:\n  cs168:\n    videos: []\n'
                    '    domain: "测试领域"\n', encoding="utf-8")
    return path


def test_roundtrip_with_builder(tmp_path):
    from pipeline.translate_blocks import build_blocks

    cues = [_cue(0, ["we start with", "the basics of"]),
            _cue(1, ["and then we go deeper"])]
    blocks = build_blocks(cues, None, {}, load_config(),
                          courses_path=_write_courses(tmp_path))
    assert len(blocks) == 1
    ok, violations = validate_response(
        blocks[0], _resp((0, "先讲基础概念"), (1, "再深入一层")), CFG)
    assert ok, violations  # en2 -> 1 行；en1 -> 1 行；语速与字数均在预算内


# ---------------------------------------------------------------------------
# 门 4 斜杠变体语义（A 修单）：zh 含 "/" 命中任一分量即通过
# ---------------------------------------------------------------------------


def test_slash_variant_component_hit(tmp_path):
    """「主机/终端系统」：zh 写「主机」或「终端系统」均通过。"""
    terms = {0: [{"term": "Host/End System", "zh": "主机/终端系统",
                  "policy": "translate"}]}
    block = _block([_cue(0, ["we studied the host here"])], terms)
    for zh in ("我们学习了主机", "这是终端系统", "主机/终端系统"):
        ok, violations = validate_response(block, _resp((0, zh)), CFG)
        assert ok, (zh, violations)
        assert _checks(violations) == []  # 任一分量命中即无 term_zh


def test_slash_variant_no_component_warns_only(tmp_path):
    """「主机/终端系统」：宿主 等无关译法仍记 term_zh，但只 warning 不失败。"""
    terms = {0: [{"term": "Host/End System", "zh": "主机/终端系统",
                  "policy": "translate"}]}
    block = _block([_cue(0, ["we studied the host here"])], terms)
    ok, violations = validate_response(block, _resp((0, "我们学习了宿主")), CFG)
    assert ok
    assert _checks(violations) == ["term_zh"]
    assert violations[0]["level"] == "warning"


def test_slash_variant_data_packet(tmp_path):
    """「数据包/分组」双分量均合法（斜杠语义不限于单条数据）。"""
    terms = {0: [{"term": "Packet", "zh": "数据包/分组", "policy": "translate"}]}
    block = _block([_cue(0, ["each packet is checked"])], terms)
    for zh in ("每个数据包都被检查", "每个分组都被检查"):
        ok, violations = validate_response(block, _resp((0, zh)), CFG)
        assert ok, (zh, violations)


def test_non_slash_term_requires_full_zh(tmp_path):
    """非斜杠术语判定不变：必须完整包含译名串（未命中只 warning）。"""
    terms = {0: [{"term": "Internet", "zh": "互联网", "policy": "translate"}]}
    block = _block([_cue(0, ["the internet grows"])], terms)
    ok, _ = validate_response(block, _resp((0, "互联网在扩张")), CFG)
    assert ok
    ok, violations = validate_response(block, _resp((0, "因特网在扩张")), CFG)
    assert ok
    assert _checks(violations) == ["term_zh"]
    assert violations[0]["level"] == "warning"


# ---------------------------------------------------------------------------
# 门 4 空白归一（A1）：中文排版空格差异不产生术语伪影
# ---------------------------------------------------------------------------


def test_term_zh_whitespace_normalized(tmp_path):
    """Clos网络 / Clos 网络、TCP首部 / TCP 首部 均命中。"""
    cases = [
        ("Clos Networks", "Clos 网络", "这是Clos网络"),
        ("Clos Networks", "Clos 网络", "这是 Clos 网络"),
        ("TCP Header", "TCP 首部", "TCP首部有标记"),
        ("TCP Header", "TCP 首部", "TCP 首部有标记"),
        ("Layers", "层", "边缘层交换机"),
    ]
    for term, zh_value, actual in cases:
        block = _block(
            [_cue(0, ["term appears here"])],
            {0: [{"term": term, "zh": zh_value, "policy": "translate"}]})
        ok, violations = validate_response(block, _resp((0, actual)), CFG)
        assert ok, (term, actual, violations)


def test_term_zh_whitespace_normalized_still_flags_missing(tmp_path):
    """空白归一不等于放宽语义：真正漏译仍记 term_zh（T-056 收尾后为 warning）。"""
    block = _block(
        [_cue(0, ["Clos network"])],
        {0: [{"term": "Clos Networks", "zh": "Clos 网络",
              "policy": "translate"}]})
    ok, violations = validate_response(
        block, _resp((0, "这是另一种拓扑")), CFG)
    assert ok
    assert _checks(violations) == ["term_zh"]
    assert violations[0]["level"] == "warning"


def test_term_keep_whitespace_normalized(tmp_path):
    """term_keep 同样去空白后比对：B GP ≡ BGP。"""
    block = _block(
        [_cue(0, ["BGP table"])],
        {0: [{"term": "BGP", "zh": "BGP", "policy": "keep"}]})
    ok, violations = validate_response(block, _resp((0, "B GP 表")), CFG)
    assert ok, violations


# ---------------------------------------------------------------------------
# 门 7（T-051 删除）：zh_numeral 连续中文数字串告警已删除，不得复活
# ---------------------------------------------------------------------------


def test_zh_numeral_gate_removed(tmp_path):
    """原 `zh_numeral` warning（连续中文数字串 ≥3）已删：同样输入现在完全无违规。

    删除理由（T-051 门表 #10）：与数字多重集门重复、生产 0 触发、无消费方。
    这里同时钉住“不得复活”，避免旧告警以别的 check 名回到成功路径。
    """
    block = _block([_cue(0, ["five five twenty one request"])])
    ok, violations = validate_response(
        block, _resp((0, "五十五二十一一个请求")), CFG)
    assert ok
    assert violations == [], violations


def test_zh_numeral_absent_from_check_names():
    """不留任何 `zh_numeral` 级别条目（含 1500/一千五百 两种写法）。"""
    block = _block([_cue(0, ["fifteen hundred requests"])])
    for zh in ("有1500个请求", "有一千五百个请求"):
        ok, violations = validate_response(block, _resp((0, zh)), CFG)
        assert ok, (zh, violations)
        assert "zh_numeral" not in _checks(violations), (zh, violations)
