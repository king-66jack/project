"""翻译响应校验器（M11，ARCHITECTURE §10 校验门，纯函数）。

响应契约（§10 输出形态）：{"translations": [{"cue_id": int, "zh": str}]}，
zh 内以 "\\n" 分行。返回 (ok, violations)：

- violations 为结构化条目列表：{"cue_id", "check", "reason", "level"}，
  level ∈ {"error", "warning"}；ok = False 当且仅当存在 error 级条目；
- warning 级（语言纯度）只记录不拒块（修订单：纯度仅警告）；
- 本步不实现压缩重试（M12 以 violations 驱动阶梯，属 runner 职责）。

校验门（§10 + M11 修订单，§9.1 数值均出自 config，R9）：
1. cue_id 集合与块精确一致：漏/多/重 -> error（整块拒）；
1b. content_valid（A1，error）：占位词整串 / 诊断串 / 无 CJK
    （全 ASCII 仅 keep 术语整串例外）拒绝；
2. 逐 cue 行数预算：en_lines + zh_lines <= split.total_max_lines(3)；
   en 2 行 -> zh 恰 1 行；en 1 行 -> zh <= 2 行；zh 每行非空白字符
   <= split.zh_max_chars_per_line(22)；
3. 中文语速：zh 字数 / cue 时长 <= split.zh_cps_max(8)；
4. 术语命中（build_blocks 注入项）：policy=translate -> zh 必含术语
   中文译名（zh 含 "/" 时命中任一斜杠分量即可，A 修单）；policy=keep
   -> zh 必含英文原词（大小写不敏感）；
5. 语言纯度：zh 中拉丁串除全大写 <= 4 字符缩写与 keep 术语原词外应为
   中文——warning 级，不拒块；
6. zh 非空；
7. 数字规则：连续中文数字串（>=3 字符，如"五十五二十一"）-> warning，
   不硬拒（避免误伤"一个/两种"，C 修单）。

只读取 Block 的 cue_ids / cues（Cue：cue_id、en_lines、start、end）/
terms_by_cue 三个属性（鸭子类型，测试可用轻量桩）。
"""

import re

from pipeline.config import load_config

__all__ = ["validate_response", "ascii_only_cue_ids"]

_LATIN_RUN = re.compile(r"[A-Za-z]+")
# 纯度豁免：全大写且 <= 4 字符的拉丁串（TCP/BGP 类缩写，修订单允许）
_ABBR_MAX = 4
# 中文数字串（>=3 连续；警告级，"一个/两种" 等 1-2 字组合不误伤，C 修单）
_ZH_NUM_RUN = re.compile(r"[一二三四五六七八九十百千万零两]{3,}")

# A1a：整串占位词黑名单（strip + casefold 后整串比较）
_PLACEHOLDER_TEXTS = {
    "缺失", "未翻译", "待翻译", "无", "暂无",
    "n/a", "todo", "null", "none", "-",
}
# A1b：诊断串模式（出现即拒）
_DIAG_PATTERNS = (
    re.compile(r"\d+字\s*/\s*[\d.]+s"),
    re.compile(r"字/秒"),
    re.compile(r"第\d+行"),
    re.compile(r"\d+字\s*[>＞]"),
)
# 纯数字 + 单位组合（整串命中才拒，避免误伤正常数字译文）
_DIAG_FULL = re.compile(
    r"\d+(?:\.\d+)?\s*(?:字|词|行|字符|秒|s|token|tokens)")
_CJK_CHAR = re.compile(r"[\u4e00-\u9fff]")

# A2：ASCII-only 豁免口径。英文剔除 keep 术语、URL/domain token、字母数字
# 标签、纯大写缩写、标点/数字/功能词/数字词后，若已无实义词则允许中文行省略。
_EN_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9.'/-]*")
_URL_MARKERS = frozenset({"dot", "slash"})
_NUM_WORDS = frozenset(
    "zero one two three four five six seven eight nine ten eleven twelve "
    "thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty "
    "thirty forty fifty sixty seventy eighty ninety hundred thousand point".split())


def _cfg_value(cfg: dict, section: str, key: str):
    try:
        return cfg[section][key]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"config 缺少 {section}.{key}（R9：参数必须来自 config.yaml）"
        ) from exc


def _ascii_only_exempt(en_lines, terms: list[dict], cfg: dict, zh) -> bool:
    """A2：译文为非 CJK 且英文无剩余实义词 -> 允许中文行省略（仅英文）。"""
    if not str(zh).strip() or _CJK_CHAR.search(str(zh)):
        return False
    text = " ".join(str(x) for x in en_lines)
    for term in terms:
        if str(term.get("policy", "")) == "keep":
            name = str(term.get("term", ""))
            if name:
                text = re.sub(re.escape(name), " ", text, flags=re.I)
    stopwords = {
        str(x).strip().strip("\"'").casefold()
        for x in _cfg_value(cfg, "mining", "stopwords")
    }
    prev_url = False
    for raw in _EN_TOKEN_RE.findall(text):
        tok = raw.strip("'-/")
        low = tok.casefold()
        if low in _URL_MARKERS or prev_url:
            prev_url = low in _URL_MARKERS
            continue
        prev_url = False
        if "." in tok or "/" in tok:      # b. URL / 域名 token
            continue
        if re.fullmatch(r"[A-Za-z]\d+", tok):  # c. 字母数字标签 R1/R3/S1
            continue
        if tok.isalpha() and tok.isupper():    # c. 纯大写缩写串
            continue
        if tok.isdigit() or low in stopwords or low in _NUM_WORDS:  # d
            continue
        return False
    return True


def ascii_only_cue_ids(block, cfg: dict | None = None,
                       applied: dict | None = None) -> set[int]:
    """返回本块中按 A2 规则允许中文行省略的 cue_id 集合。

    仅在模型确实给出了非 CJK 译文时才豁免；完全没有译文的 cue 仍按缺译处理。
    """
    cfg = cfg if cfg is not None else load_config()
    applied = applied or {}
    out: set[int] = set()
    for cue in block.cues:
        cid = cue.cue_id
        if cid not in applied:
            continue
        if _ascii_only_exempt(
                cue.en_lines, block.terms_by_cue.get(cid, []), cfg,
                applied[cid]):
            out.add(cid)
    return out


def _zh_lines(zh: str) -> list[str]:
    return zh.split("\n")


def _visible(line: str) -> int:
    """行内非空白字符数（中文字数口径，M11 修订单）。"""
    return len("".join(line.split()))


def _content_valid_reason(zh: str, terms: list[dict]) -> str | None:
    """A1 译文内容有效性检查；返回拒绝原因，None 表示通过。

    - 整串占位词（缺失/未翻译/…）拒绝；
    - 诊断串（`16字/1.52s`、`字/秒`、`第1行`、`25字>`、纯数字+单位）拒绝；
    - 必须含至少一个 CJK 字符；全 ASCII 仅允许“keep 术语整串单独成句”。
    """
    stripped = str(zh).strip()
    folded = stripped.casefold()
    if folded in _PLACEHOLDER_TEXTS:
        return f"占位词「{stripped}」"
    for pattern in _DIAG_PATTERNS:
        if pattern.search(stripped):
            return f"诊断串「{stripped}」"
    if _DIAG_FULL.fullmatch(stripped):
        return f"纯数字单位串「{stripped}」"
    if not _CJK_CHAR.search(stripped):
        keep_names = {
            _squash_ws(str(term.get("term", ""))).casefold()
            for term in terms if term.get("policy") == "keep"
        }
        if _squash_ws(stripped).casefold() not in keep_names:
            return f"不含 CJK 且不是 keep 术语「{stripped}」"
    return None


def _shape_violations(resp) -> list[dict]:
    """顶层与条目形态检查；返回 error 级条目（cue_id 尽量还原）。"""
    bad: list[dict] = []
    if not isinstance(resp, dict):
        bad.append({"cue_id": None, "check": "response_shape",
                    "reason": f"响应顶层应为对象，得到 {type(resp).__name__}",
                    "level": "error"})
        return bad
    if set(resp) != {"translations"}:
        bad.append({"cue_id": None, "check": "response_shape",
                    "reason": f"顶层键应为 {{translations}}，得到 {sorted(resp)}",
                    "level": "error"})
        return bad  # translations 缺失时逐项校验无意义
    items = resp.get("translations")
    if not isinstance(items, list):
        bad.append({"cue_id": None, "check": "response_shape",
                    "reason": "translations 应为数组", "level": "error"})
        return bad
    for item in items:
        if not isinstance(item, dict) or set(item) != {"cue_id", "zh"}:
            bad.append({"cue_id": None, "check": "response_shape",
                        "reason": f"条目键应为 {{cue_id, zh}}: {item!r}",
                        "level": "error"})
            continue
        cue_id, zh = item["cue_id"], item["zh"]
        if isinstance(cue_id, bool) or not isinstance(cue_id, int):
            bad.append({"cue_id": None, "check": "response_shape",
                        "reason": f"cue_id 应为整数: {cue_id!r}",
                        "level": "error"})
        if not isinstance(zh, str):
            bad.append({"cue_id": cue_id if isinstance(cue_id, int) else None,
                        "check": "response_shape",
                        "reason": f"zh 应为字符串: {zh!r}", "level": "error"})
    return bad


def _cue_id_set_violations(block, entries: list[tuple[int, str]]) -> list[dict]:
    """门 1：cue_id 集合精确匹配（漏/多/重 -> error，整块拒）。"""
    bad: list[dict] = []
    counts: dict[int, int] = {}
    for cue_id, _ in entries:
        counts[cue_id] = counts.get(cue_id, 0) + 1
    for cue_id, count in counts.items():
        if count > 1:
            bad.append({"cue_id": cue_id, "check": "cue_id_set",
                        "reason": f"cue_id {cue_id} 重复出现 {count} 次",
                        "level": "error"})
    seen = set(counts)
    expected = set(block.cue_ids)
    for cue_id in sorted(expected - seen):
        bad.append({"cue_id": cue_id, "check": "cue_id_set",
                    "reason": f"缺少 cue_id {cue_id} 的译文", "level": "error"})
    for cue_id in sorted(seen - expected):
        bad.append({"cue_id": cue_id, "check": "cue_id_set",
                    "reason": f"cue_id {cue_id} 不在本块内", "level": "error"})
    return bad


def _squash_ws(text: str) -> str:
    """去掉全部空白字符（中英排版差异不改变语义）。"""
    return "".join(str(text).split())


def _term_zh_hit(term_zh: str, zh_flat: str) -> bool:
    """术语译名命中判定（A 修单：斜杠并列变体 + 空白归一）。

    术语 zh 含 "/" 时（如「主机/终端系统」「数据包/分组」）命中任一
    斜杠分量即通过——斜杠 zh 本就是并列变体，别名命中继承完整串属
    数据语义误用；非斜杠术语仍要求完整串包含。

    比对前双方均去除全部空白字符：Clos网络 ≡ Clos 网络、
    TCP首部 ≡ TCP 首部，避免中文排版差异造成术语伪影。
    """
    term_norm = _squash_ws(term_zh)
    zh_norm = _squash_ws(zh_flat)
    if "/" in term_norm:
        parts = [part for part in term_norm.split("/") if part]
        return any(part in zh_norm for part in parts)
    return term_norm in zh_norm


def _cue_check_violations(block, by_id: dict[int, str], cfg) -> list[dict]:
    """门 2-6：对两方共有的 cue 逐条校验（zh 为 str 才参与）。"""
    from pipeline.semantic_units import cue_line_budget

    zh_cps_max = float(_cfg_value(cfg, "split", "zh_cps_max"))
    cue_by_id = {cue.cue_id: cue for cue in block.cues}

    bad: list[dict] = []
    for cue_id, zh in by_id.items():
        cue = cue_by_id.get(cue_id)
        if cue is None or not isinstance(zh, str):
            continue  # 集合/形态门已报，避免重复噪音
        lines = _zh_lines(zh)
        zh_chars = sum(_visible(line) for line in lines)

        # A2/A3：英文无剩余实义词 -> 中文行省略（仅英文），不计 invalid/missing。
        if _ascii_only_exempt(
                cue.en_lines, block.terms_by_cue.get(cue_id, []), cfg, zh):
            continue

        # 门 6：zh 非空
        if zh_chars == 0:
            bad.append({"cue_id": cue_id, "check": "zh_empty",
                        "reason": "zh 为空", "level": "error"})
            continue

        # A1：content_valid（error）——垃圾译文不得进入缓存/SRT
        invalid_reason = _content_valid_reason(
            zh, block.terms_by_cue.get(cue_id, []))
        if invalid_reason is not None:
            bad.append({"cue_id": cue_id, "check": "content_valid",
                        "reason": invalid_reason, "level": "error"})
            continue

        # 门 2：行数预算（en1 -> <=2 行；en2 -> 恰 1 行；与总行数上限取小）
        budget = cue_line_budget(cue, cfg)
        allowed = budget["lines"]
        if len(lines) > allowed:
            bad.append({"cue_id": cue_id, "check": "line_budget",
                        "reason": f"en {len(cue.en_lines)} 行 -> zh {len(lines)} 行"
                                  f" > 允许 {allowed}", "level": "error"})
        for li, line in enumerate(lines, start=1):
            if _visible(line) > budget["zh_max_chars_per_line"]:
                bad.append({"cue_id": cue_id, "check": "zh_line_chars",
                            "reason": f"zh 第 {li} 行 "
                                      f"{_visible(line)} 字 > "
                                      f"{budget['zh_max_chars_per_line']}",
                            "level": "error"})

        # 门 3：中文语速（字数 / 时长 <= zh_cps_max）
        duration = cue.end - cue.start
        if duration <= 0:
            bad.append({"cue_id": cue_id, "check": "zh_cps",
                        "reason": f"cue 时长无效（{duration:.2f}s）",
                        "level": "error"})
        elif zh_chars / duration > zh_cps_max:
            bad.append({"cue_id": cue_id, "check": "zh_cps",
                        "reason": f"{zh_chars} 字 / {duration:.2f}s = "
                                  f"{zh_chars / duration:.1f} 字/秒"
                                  f" > {zh_cps_max}", "level": "error"})

        # 门 4：术语命中（build_blocks 注入项逐条核对）
        zh_flat = zh.replace("\n", "")
        for term in block.terms_by_cue.get(cue_id, []):
            policy = str(term.get("policy", ""))
            if policy == "translate":
                zh_value = str(term.get("zh", ""))
                if zh_value and not _term_zh_hit(zh_value, zh_flat):
                    bad.append({"cue_id": cue_id, "check": "term_zh",
                                "reason": f"术语「{term['term']}」"
                                          f"未使用译名「{zh_value}」",
                                "level": "error"})
            elif policy == "keep":
                name = str(term.get("term", ""))
                if name and _squash_ws(name).casefold() not in \
                        _squash_ws(zh_flat).casefold():
                    bad.append({"cue_id": cue_id, "check": "term_keep",
                                "reason": f"keep 术语「{name}」"
                                          f"未保留英文原词", "level": "error"})
            else:
                bad.append({"cue_id": cue_id, "check": "term_policy",
                            "reason": f"术语「{term.get('term')}」policy "
                                      f"未知（{policy!r}），跳过核对",
                            "level": "warning"})

        # 门 5：语言纯度（warning 级，不拒块）
        keep_names = {str(t["term"]).casefold()
                      for t in block.terms_by_cue.get(cue_id, [])
                      if t.get("policy") == "keep"}
        for run in _LATIN_RUN.findall(zh):
            if run.isupper() and len(run) <= _ABBR_MAX:
                continue
            if run.casefold() in keep_names:
                continue
            bad.append({"cue_id": cue_id, "check": "language_purity",
                        "reason": f"中文出现非术语拉丁串「{run}」"
                                  f"（应译为中文）", "level": "warning"})

        # 门 7：数字规则（C 修单，warning 级不拒块）：英文数词应转
        # 阿拉伯数字，连续中文数字串（>=3 字符）提示疑似数词未转换
        for run in _ZH_NUM_RUN.findall(zh):
            bad.append({"cue_id": cue_id, "check": "zh_numeral",
                        "reason": f"中文出现连续数字串「{run}」"
                                  f"（英文数词应转阿拉伯数字）",
                        "level": "warning"})
    return bad


def validate_response(block, resp, cfg=None) -> tuple[bool, list[dict]]:
    """校验模型响应（§10 形态）-> (ok, violations)。

    block: pipeline.translate_blocks.Block（或具备 cue_ids / cues /
    terms_by_cue 属性的对象）；resp: 解析后的 JSON 对象（未解析/解码
    失败属 M12 runner 职责，不在本门内）；cfg: config dict（None 时读
    真实 config.yaml，R9）。
    """
    cfg = cfg if cfg is not None else load_config()
    violations: list[dict] = _shape_violations(resp)
    if violations:
        return False, violations  # 形态破坏时逐 cue 校验无意义
    entries: list[tuple[int, str]] = []
    for item in resp["translations"]:
        cue_id, zh = item["cue_id"], item["zh"]
        if isinstance(cue_id, int) and not isinstance(cue_id, bool) \
                and isinstance(zh, str):
            entries.append((cue_id, zh))
    violations += _cue_id_set_violations(block, entries)
    by_id: dict[int, str] = {}
    for cue_id, zh in entries:
        by_id[cue_id] = zh  # 重复 cue_id 保留末次（重复本身已报 error）
    violations += _cue_check_violations(block, by_id, cfg)
    ok = not any(v["level"] == "error" for v in violations)
    return ok, violations


# ---------------------------------------------------------------------------
# T-027 完整语义单元硬门（与旧 cue 响应协议并存，旧函数不静默放宽）
# ---------------------------------------------------------------------------

def _semantic_shape_violations(unit, resp) -> list[dict]:
    bad: list[dict] = []
    if not isinstance(resp, dict) or set(resp) != {"translations"}:
        return [{"unit_id": unit.unit_id, "check": "response_shape",
                 "reason": "顶层应为且仅为 translations 对象", "level": "error"}]
    items = resp.get("translations")
    if not isinstance(items, list):
        return [{"unit_id": unit.unit_id, "check": "response_shape",
                 "reason": "translations 应为数组", "level": "error"}]
    if len(items) != 1:
        bad.append({"unit_id": unit.unit_id, "check": "unit_id_set",
                    "reason": f"每单元应恰好一项，实际 {len(items)} 项",
                    "level": "error"})
    for item in items:
        if not isinstance(item, dict) or set(item) != {"unit_id", "zh_text"}:
            bad.append({"unit_id": unit.unit_id, "check": "response_shape",
                        "reason": f"条目键应为 unit_id/zh_text: {item!r}",
                        "level": "error"})
            continue
        if item.get("unit_id") != unit.unit_id:
            bad.append({"unit_id": unit.unit_id, "check": "unit_id_set",
                        "reason": f"unit_id 不精确匹配: {item.get('unit_id')!r}",
                        "level": "error"})
        if not isinstance(item.get("zh_text"), str):
            bad.append({"unit_id": unit.unit_id, "check": "response_shape",
                        "reason": "zh_text 应为字符串", "level": "error"})
        elif not item["zh_text"].strip():
            bad.append({"unit_id": unit.unit_id, "check": "zh_empty",
                        "reason": "zh_text 为空", "level": "error"})
    return bad


_FOLD_PUNCT = "，。；：！？、,.!?;:"


def _fold_fragment(zh: str, cue, cfg: dict) -> str:
    """只做确定性换行，不删字、不截断、不改变锚映射审计。"""
    from pipeline.semantic_units import _splits_ascii_word, cue_line_budget

    text = " ".join(str(zh).split())
    if not text:
        return text
    budget = cue_line_budget(cue, cfg)  # T-033：可用行数/行宽只认这一份口径
    max_chars = budget["zh_max_chars_per_line"]
    if _visible(text) <= max_chars or budget["lines"] < 2:
        return text
    mid = (len(text) + 1) // 2
    best: tuple[tuple, int] | None = None
    for cut in range(1, len(text)):
        left, right = text[:cut].strip(), text[cut:].strip()
        if not left or not right:
            continue
        # T-033：折叠后每行仍须 ≤ 每行字数上限，放不下才留给 zh_line_chars 兜底。
        if _visible(left) > max_chars or _visible(right) > max_chars:
            continue
        key = (1 if _splits_ascii_word(text, cut) else 0,
               0 if (text[cut - 1] in _FOLD_PUNCT
                     or text[cut] in _FOLD_PUNCT) else 1,
               abs(cut - mid), cut)
        if best is None or key < best[0]:
            best = (key, cut)
    cut = best[1] if best is not None else min(max(mid, 1), len(text) - 1)
    return text[:cut].strip() + "\n" + text[cut:].strip()


def validate_semantic_response(unit, resp, cfg=None, *,
                               warnings_path=None, attempt: int = 1
                               ) -> tuple[bool, list[dict], dict]:
    """校验整单元响应并确定性回映射；返回 (ok, violations, applied/mapping)。

    ``warnings_path``（可选）指向 ``translate/warnings.json``：给出时把本
    attempt 的数字覆盖告警落审计；数字告警永不阻断（T-033）。
    """
    from pipeline.semantic_units import (
        TranslationError,
        map_unit_to_cues,
        write_number_warnings,
    )

    cfg = cfg if cfg is not None else load_config()
    violations = _semantic_shape_violations(unit, resp)
    if violations:
        return False, violations, {}
    item = resp["translations"][0]
    zh_text = item["zh_text"]
    invalid = _content_valid_reason(zh_text, unit.terms)
    if invalid:
        violations.append({"unit_id": unit.unit_id, "check": "content_valid",
                           "reason": invalid, "level": "error"})
        return False, violations, {}
    try:
        # T-033：行宽预算口径由 semantic_units.unit_line_budget 单点提供。
        mapping = map_unit_to_cues(unit, zh_text, cfg=cfg)
    except TranslationError as exc:
        return False, exc.violations, {"mapping_error": exc.diagnostics}
    applied = {fragment["cue_id"]: _fold_fragment(fragment["zh_text"], cue, cfg)
               for fragment, cue in zip(mapping["fragments"], unit.cues)}
    # 旧校验器只复用其字幕行数/字数/CPS 门；数字/术语已由单元层硬门处理。
    from types import SimpleNamespace
    block = SimpleNamespace(cue_ids=unit.source_cue_ids, cues=unit.cues,
                            terms_by_cue=unit.terms_by_cue)
    cue_resp = {"translations": [{"cue_id": cid, "zh": zh}
                                 for cid, zh in applied.items()]}
    ok, cue_violations = validate_response(block, cue_resp, cfg)
    for violation in cue_violations:
        violation["unit_id"] = unit.unit_id
        if violation.get("check") == "term_policy":
            violation["level"] = "error"  # T-027 未知策略绝不降级 warning
    violations.extend(cue_violations)
    mapping["applied"] = applied
    number_warnings = list(mapping.get("number_warnings") or [])
    if number_warnings and warnings_path is not None:
        write_number_warnings(warnings_path, unit.unit_id, attempt, number_warnings)
    return ok and not any(v["level"] == "error" for v in violations), violations, mapping
