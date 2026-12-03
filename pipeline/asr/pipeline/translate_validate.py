"""翻译响应校验器（M11，ARCHITECTURE §10 校验门，纯函数）。

响应契约（§10 输出形态）：{"translations": [{"cue_id": int, "zh": str}]}，
zh 内以 "\\n" 分行。返回 (ok, violations)：

- violations 为结构化条目列表：{"cue_id", "check", "reason", "level"}，
  level ∈ {"error", "warning"}；ok = False 当且仅当存在 error 级条目；
- warning 级（语言纯度）只记录不拒块（修订单：纯度仅警告）；
- 本步不实现压缩重试（M12 以 violations 驱动阶梯，属 runner 职责）。

校验门（§10 + M11 修订单，§9.1 数值均出自 config，R9）：
1. cue_id 重复 -> warning + record_only，保留末次〔T-066 降级；
   整块不再拒〕；〔T-051〕缺/多两条由确定性回映射保证，不再重复报；
1b. content_valid（A1，error）：占位词整串 / 诊断串 / 无 CJK
    （全 ASCII 仅 keep 术语整串例外）拒绝；占位词/诊断串按整串归一化
    判定（去首尾全/半角括号引号句读 + 去空白 + casefold，
    `（未翻译）`/`TODO`/`N / A` 命中，句中「未翻译」不命中）；〔T-049〕整单元 A1 已通过后，
    确定性回映射片段若为源文（cue.en_lines / unit.en_text）保留的纯 ASCII
    子串，则仅记 language_purity warning，不再 error；〔T-051〕整单元
    A1 改由 ``_unit_ascii_pass`` 有界放行（单 token + 源文子串 + TLD/
    2–5 位全大写缩写/域名 + 非可译词黑名单）；〔T-066〕片段复核态下，
    源文保留的**纯短标识符**片段（`S2`/`Lecture 18` 编号形态，<=4 token、
    <=24 可见字符）只记 language_purity warning + record_only；整单元
    无 CJK 的英文-only 成功、占位/诊断串、非源文乱码仍 error；
2. 逐 cue 行数预算：en_lines + zh_lines <= split.total_max_lines(3)；
   en 2 行 -> zh 恰 1 行；en 1 行 -> zh <= 2 行；zh 每行非空白字符
   <= split.zh_max_chars_per_line(20，T-051 与 T-025 统一)；
3. 中文语速（T-048 v2 宽容带三档）：`cap` = min(行宽, floor(split.zh_cps_max
   (8) × cue 时长)) 是目标；`cap < 字数 <= soft_cap` 记 zh_cps_tolerance
   warning（tier=B，不重试），`soft_cap < 字数 <= line_cap` 记同结构 warning
   且 retry_recommended=true（tier=C，最多 1 次整体重试）；超过物理 `line_cap`
   的版式问题由行宽门（zh_line_chars）只记 warning，不再中止作业。超短 cue
   （时长 < 1/8 s）物理不可达，
   按行宽 cap 显示并只记 zh_cps_exempt warning；`duration<=0` 只记
   zh_cps warning + record_only（T-066 降级，cap 归 0 如实记字数）；
4. 术语命中（build_blocks 注入项）：policy=translate -> zh 必含术语
   中文译名（zh 含 "/" 时命中任一斜杠分量即可，A 修单）；policy=keep
   -> zh 必含英文原词（大小写不敏感）；
5. 语言纯度：zh 中拉丁串除全大写 <= 4 字符缩写与 keep 术语原词外应为
   中文——warning 级，不拒块；
6. zh 非空（〔T-051〕片段层由整单元 zh_empty + 回映射非空覆盖）；

7. 〔T-051 删除〕「连续中文数字串」告警（zh_numeral）与数字多重集门重复且
   0 触发，已移除；数字只由 ``semantic_units`` 多重集门与 warnings.json 承载。

只读取 Block 的 cue_ids / cues（Cue：cue_id、en_lines、start、end）/
terms_by_cue 三个属性（鸭子类型，测试可用轻量桩）。
"""

import re

from pipeline.config import load_config

__all__ = ["validate_response"]

_LATIN_RUN = re.compile(r"[A-Za-z]+")
# 纯度豁免：全大写且 <= 4 字符的拉丁串（TCP/BGP 类缩写，修订单允许）
_ABBR_MAX = 4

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

# 占位词/诊断串整串归一化时剥掉的包裹标点（T-051 修）：半角 + 全角括号、
# 中文引号/书名号、中英句读与空白。只剥首尾，**不**做包含匹配——句子里合法
# 出现的「未翻译」三个字仍然放行（窄匹配，避免误杀正常译文）。
_TEXT_EDGE_PUNCT = (
    " \t\r\n.,!?;:'\"()[]{}<>"        # 半角（含 ASCII_EDGE_PUNCT 全集）
    "（）【】〔〕《》〈〉「」『』“”‘’"   # 全角括号/引号
    "。，、；：！？…　")                # 中文句读与全角空格


def _text_variants(stripped: str) -> tuple[str, ...]:
    """整串归一化变体：原串 / 去空白 / 去首尾包裹标点 / 两者叠加（casefold）。"""
    folded = stripped.casefold()
    core = folded.strip(_TEXT_EDGE_PUNCT)
    return (_squash_ws(folded), _squash_ws(core))


def _is_placeholder(stripped: str) -> bool:
    """A1a（T-051 修）：整串占位词判定，覆盖全/半角括号、空白、大小写变体。

    `未翻译` / `（未翻译）` / `( 未翻译 )` / `TODO` / `N / A` 均命中；只做
    整串等价比较（`该词未翻译` 不命中），保持窄匹配。
    """
    return any(variant in _PLACEHOLDER_TEXTS
               for variant in _text_variants(stripped))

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


def _zh_lines(zh: str) -> list[str]:
    return zh.split("\n")


def _visible(line: str) -> int:
    """行内非空白字符数（中文字数口径，M11 修订单）。"""
    return len("".join(line.split()))


def _content_valid_reason(zh: str, terms: list[dict], *,
                          ascii_fragment_ok: bool = False) -> str | None:
    """A1 译文内容有效性检查；返回拒绝原因，None 表示通过。

    - 整串占位词（缺失/未翻译/…）拒绝；
    - 诊断串（`16字/1.52s`、`字/秒`、`第1行`、`25字>`、纯数字+单位）拒绝；
    - 必须含至少一个 CJK 字符；全 ASCII 仅允许“keep 术语整串单独成句”。

    ``ascii_fragment_ok``（T-049，仅关键字）：片段级豁免开关，**只在整单元
    A1 已通过后**由 ``validate_semantic_response`` 对确定性回映射片段打开。
    占位词/诊断串/纯数字单位串检查永远先执行，不受本开关影响；开关只跳过
    “无 CJK” 这一条 error。旧 cue 协议 ``validate_response`` 默认关闭。
    """
    stripped = str(zh).strip()
    core = stripped.strip(_TEXT_EDGE_PUNCT)
    if _is_placeholder(stripped):
        return f"占位词「{stripped}」"
    for pattern in _DIAG_PATTERNS:
        if pattern.search(stripped):
            return f"诊断串「{stripped}」"
    if _DIAG_FULL.fullmatch(stripped) or _DIAG_FULL.fullmatch(_squash_ws(core)):
        return f"纯数字单位串「{stripped}」"
    if not _CJK_CHAR.search(stripped):
        keep_names = {
            _squash_ws(str(term.get("term", ""))).casefold()
            for term in terms if term.get("policy") == "keep"
        }
        # T-066：keep 术语比对补 ``core``（已剥首尾全/半角包裹标点）口径，
        # 与 ``_text_variants`` 同源。旧实现只拿未剥标点的 ``stripped`` 比对，
        # ``（TCP）`` / ``"TCP"`` 这类带包裹标点的保留原词漏配而误判 error。
        if (_squash_ws(core).casefold() not in keep_names
                and _squash_ws(stripped).casefold() not in keep_names):
            if ascii_fragment_ok:
                return None  # T-049：源文保留片段，降级为 language_purity
            return f"不含 CJK 且不是 keep 术语「{stripped}」"
    return None


# T-049：片段归一化时去掉的首尾 ASCII 标点（与 _fold_fragment 口径不同，
# 这里只做判定，不参与换行/输出）。
_ASCII_EDGE_PUNCT = " \t.,!?;:'\"()[]{}<>"


def _source_preserved_ascii(zh: str, cue, block) -> bool:
    """T-049 片段口径（T-051 复用同一 ``_norm_ascii`` 归一化，不再两套）：

    片段是否为源文保留下来的纯 ASCII 专名/缩写（确定性包含判定）。
    归一化 = 去全部空白 -> 去首尾 ASCII 标点 -> casefold；候选源串为所属
    cue 的 ``" ".join(en_lines)`` 与单元 ``en_text``（若 block 带该属性）。
    只做字符串包含，不做模糊匹配/分词/编辑距离。形态白名单（TLD/缩写/
    域名）只由整单元 A1 要求，片段层沿用 T-049 的“源文子串”口径。
    """
    norm = _norm_ascii(zh)
    if not norm:
        return False
    joined = " ".join(str(x) for x in cue.en_lines)
    candidates = [_norm_ascii(joined)]
    en_text = getattr(block, "en_text", None)
    if isinstance(en_text, str) and en_text:
        candidates.append(_norm_ascii(en_text))
    return any(norm in source for source in candidates if source)


# ---------------------------------------------------------------------------
# T-066：A1 纯标识符片段（``S2`` / ``Lecture 18`` 编号形态）降 language_purity
# ---------------------------------------------------------------------------

_IDENTIFIER_MAX_CHARS = 12    # 可见字符上限：只放行短标识符/编号，整句英文仍 error
_IDENTIFIER_MAX_TOKENS = 2    # ``S2`` / ``Lecture 18`` 形态；多词英文短语仍 error
_IDENTIFIER_TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._#'/&-]*$")


def _identifier_fragment_reason(zh, cue, block) -> str | None:
    """T-066：源文保留的纯 ASCII **编号型短标识符**片段 -> 只记 language_purity。

    放行条件（全部满足；占位词/诊断串由 ``_content_valid_reason`` 先行拒绝，
    永不被本函数放行）：

    - 非空、无 CJK、token 数 <= ``_IDENTIFIER_MAX_TOKENS``(2)、可见字符
      <= ``_IDENTIFIER_MAX_CHARS``(12)——只放行 ``S2``/``Lecture 18`` 这一类
      短标识符/编号，整句英文与多词英文短语仍 error；
    - 每个 token 形如 ASCII 标识符（字母数字起，允许 ``._#'/&-``）；
    - 归一化（去空白 + 去首尾 ASCII 标点 + casefold，与 ``_source_preserved_ascii``
      同一 ``_norm_ascii`` 口径）后是源文子串——非源文乱码不猜、不做模糊匹配；
    - 编号形态：至少一个 token 含数字（``S2``/``Lecture 18``）。全大写缩写
      （``TCP``）已由 T-051 形态白名单承载，不在此重复；
    - 任一 token 命中可译词黑名单（``_ASCII_UNIT_BLACKLIST``）则不放行。
    """
    raw = " ".join(str(zh).split())
    if not raw or _CJK_CHAR.search(raw):
        return None
    tokens = raw.split(" ")
    if len(tokens) > _IDENTIFIER_MAX_TOKENS:
        return None
    if _visible(raw) > _IDENTIFIER_MAX_CHARS:
        return None
    cores = [token.strip(_ASCII_EDGE_PUNCT) for token in tokens]
    if not all(cores) or not all(_IDENTIFIER_TOKEN.match(core) for core in cores):
        return None
    if any(core.casefold() in _ASCII_UNIT_BLACKLIST for core in cores):
        return None
    if not any(any(char.isdigit() for char in core) for core in cores):
        return None
    if not _source_preserved_ascii(raw, cue, block):
        return None
    return (f"源文编号标识符片段保留「{raw}」（非占位/诊断串 + 源文子串 + "
            f"短标识符形态，不计 error）")


# ---------------------------------------------------------------------------
# T-051：整单元 A1 有界放行（唯一实现口径，替代 T-050；顺序固定，先拒绝后放行）
# ---------------------------------------------------------------------------

# 形态白名单 a：有界 TLD 表（24 项，新增项须契约修订）
_TLD_TABLE = frozenset((
    "com", "org", "net", "edu", "gov", "mil", "io", "co", "ai", "app", "dev",
    "info", "biz", "cn", "uk", "de", "jp", "fr", "ru", "br", "in", "au", "ca",
    "us"))
# 形态白名单 b：2–5 位全大写缩写（TCP/GPU/AI）
_ASCII_ABBR_MIN, _ASCII_ABBR_MAX = 2, 5
# 单 token 形态（归一化后小写）
_ASCII_TOKEN_FULL = re.compile(r"^[a-z][a-z0-9._'-]*$")
# 形态白名单 c：域名形态（facebook.com.）
_ASCII_DOMAIN_FULL = re.compile(r"^[a-z0-9][a-z0-9._-]*\.[a-z]{2,}\.?$")
# 可译词黑名单（有界；优先于形态白名单，命中即 error）
_ASCII_UNIT_BLACKLIST = frozenset((
    "ok", "okay", "yes", "no", "yeah", "yep", "nope", "hi", "hello", "hey",
    "bye", "thanks", "thank", "please", "sorry", "sure", "right", "well", "so",
    "now", "then", "and", "or", "but", "if", "in", "us", "co", "de", "at", "be",
    "is", "it", "do", "go", "me", "my", "up", "on", "of", "to", "as", "an"))


def _norm_ascii(text) -> str:
    """T-051 唯一归一化：去全部空白 -> 去首尾 ASCII 标点 -> casefold。"""
    return _squash_ws(str(text)).strip(_ASCII_EDGE_PUNCT).casefold()


def _ascii_shape_ok(raw_token: str, norm: str) -> bool:
    """形态白名单（任一）：TLD 词 / 2–5 位全大写缩写 / 域名形态 / 编号型标识符。

    T-066：新增编号型标识符（``S2``/``R3``/``win10``，字母起且含数字），
    覆盖“退化单元整段就是一个幻灯片编号”的真实形态；全大写缩写/TLD/域名
    口径不变，可译词黑名单仍优先。
    """
    if norm.rstrip(".") in _TLD_TABLE:
        return True
    if (_ASCII_ABBR_MIN <= len(raw_token) <= _ASCII_ABBR_MAX
            and raw_token.isalpha() and raw_token.isupper()):
        return True
    if (_IDENTIFIER_TOKEN.match(norm)
            and any(char.isalpha() for char in norm)
            and any(char.isdigit() for char in norm)):
        return True                              # 编号型标识符（字母 + 数字）
    return bool(_ASCII_DOMAIN_FULL.match(norm))


def _ascii_passthrough_reason(raw_zh, sources: list[str]) -> str | None:
    """T-051 判定核心：返回放行原因（str），不放行返回 None。

    ``sources`` 为归一化后的源文候选串（单元 ``en_text``；片段层再含所属
    cue 的 ``en_lines``）。占位词/诊断串由 ``_content_valid_reason`` 先行
    拒绝，本函数只处理“无 CJK 且不是 keep 术语”的放行判据。
    """
    raw = str(raw_zh).strip()
    if not raw or any(char.isspace() for char in raw):
        return None                              # 非单 token（整句英文等）
    token = raw.strip(_ASCII_EDGE_PUNCT)
    norm = token.casefold()
    if not norm or not _ASCII_TOKEN_FULL.match(norm):
        return None                              # 归一化后非单 token 形态
    if not any(norm in source for source in sources if source):
        return None                              # 非源文子串（模型自造）
    if norm in _ASCII_UNIT_BLACKLIST:
        return None                              # 可译词，优先于白名单
    if not _ascii_shape_ok(token, norm):
        return None                              # 形态不在白名单
    return (f"源文 TLD/缩写整单元保留，未译「{token}」"
            f"（单 token + 源文子串 + 形态白名单，不计 error）")


def _unit_ascii_pass(raw_zh, unit) -> str | None:
    """T-051：整单元无 CJK 时的有界放行；返回 reason 表示放行，None 不放行。

    顺序固定：含 CJK -> 不放行（原路通过）；整单元与译文都必须是**单
    token**（多 token 整句英文仍 error）；译文是 ``unit.en_text`` 归一化串
    的子串；不在可译词黑名单；形态属于 TLD/2–5 位全大写缩写/域名。占位词/
    诊断串由调用方先用 ``_content_valid_reason`` 拒绝，永不被本函数放行。
    """
    text = str(raw_zh).strip()
    if not text or _CJK_CHAR.search(text):
        return None
    en_text = getattr(unit, "en_text", "")
    if not isinstance(en_text, str) or not en_text.strip():
        return None
    if any(char.isspace() for char in en_text.strip()):
        return None                              # 多 token 单元一律不放行
    return _ascii_passthrough_reason(text, [_norm_ascii(en_text)])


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
    """门 1〔T-051 合并〕：只保留“重复 cue_id”一条，T-066 起降为只记录。

    片段由确定性 ``map_unit_to_cues`` 产出，集合恒等于 ``unit.source_cue_ids``，
    缺/多两条在生产中 0 触发，已删；不在本块的 cue_id 由逐 cue 校验跳过。
    T-066：重复 cue_id 属形式门（产物仍可出片），``level="warning"`` +
    ``record_only``，重复项按末次保留、不驱动重试。
    """
    bad: list[dict] = []
    counts: dict[int, int] = {}
    for cue_id, _ in entries:
        counts[cue_id] = counts.get(cue_id, 0) + 1
    for cue_id, count in counts.items():
        if count > 1:
            bad.append({"cue_id": cue_id, "check": "cue_id_set",
                        "reason": f"cue_id {cue_id} 重复出现 {count} 次"
                                  f"（保留末次，只记录）",
                        "level": "warning", "record_only": True})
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


def _cue_check_violations(block, by_id: dict[int, str], cfg, *,
                          ascii_fragment_ok: bool = False) -> list[dict]:
    """门 2-6：对两方共有的 cue 逐条校验（zh 为 str 才参与）。"""
    from pipeline.semantic_units import cue_line_budget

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

        # 门 6〔T-051 删除片段层 zh_empty〕：空片段由整单元 zh_empty +
        # 回映射非空覆盖，不再在此重复报错；空串仍会被下面 A1 拒绝。

        # A1：content_valid（error）——垃圾译文不得进入缓存/SRT。
        # T-049：片段级开关只在“整单元 A1 已通过”这一前置下由上层的片段
        # 复核传入；此处再要求片段确为源文子串（专名/缩写）才豁免无 CJK。
        invalid_reason = _content_valid_reason(
            zh, block.terms_by_cue.get(cue_id, []),
            ascii_fragment_ok=ascii_fragment_ok
            and _source_preserved_ascii(zh, cue, block))
        if invalid_reason is not None:
            bad.append({"cue_id": cue_id, "check": "content_valid",
                        "reason": invalid_reason, "level": "error"})
            continue

        # T-066：片段复核态下，源文保留的编号型短标识符片段（``S2``/
        # ``Lecture 18``）只记 language_purity warning + record_only，
        # 不拒块、不进重试驱动集（占位/诊断串/非源文仍走上面的 error）。
        if ascii_fragment_ok:
            identifier = _identifier_fragment_reason(zh, cue, block)
            if identifier is not None:
                bad.append({"cue_id": cue_id, "check": "language_purity",
                            "reason": identifier, "level": "warning",
                            "record_only": True, "identifier_fragment": True})

        # 门 2：行数/行宽预算（只记录）。版式超限不再中止作业；内容门
        # （A1/数字/术语）仍然是硬门。SRT 发布端会把超行合并并计数。
        budget = cue_line_budget(cue, cfg)
        allowed = budget["lines"]
        if len(lines) > allowed:
            bad.append({"cue_id": cue_id, "check": "line_budget",
                        "reason": f"en {len(cue.en_lines)} 行 -> zh {len(lines)} 行"
                                  f" > 允许 {allowed}", "level": "warning"})
        for li, line in enumerate(lines, start=1):
            if _visible(line) > budget["zh_max_chars_per_line"]:
                bad.append({"cue_id": cue_id, "check": "zh_line_chars",
                            "reason": f"zh 第 {li} 行 "
                                      f"{_visible(line)} 字 > "
                                      f"{budget['zh_max_chars_per_line']}",
                            "level": "warning"})

        # 门 3：中文语速（T-048 v2 宽容带三档）。`cap`（行宽/语速取小）是
        # 目标，`soft_cap` 以内只记 warning，`soft_cap`~`line_cap` 之间记
        # warning 且 retry_recommended；超过 `line_cap` 的版式问题只在
        # zh_line_chars 记 warning（只记录）。T-066：`duration<=0` 属数据侧
        # 版式问题，由 error 降为 warning + record_only（cap 归 0 仍如实记录
        # 字数），不再使片段/单元/作业失败。
        if not budget["duration_valid"]:
            bad.append({"cue_id": cue_id, "check": "zh_cps",
                        "reason": f"cue 时长无效（{budget['duration']:.2f}s）",
                        "level": "warning", "record_only": True,
                        "duration": budget["duration"], "zh_chars": zh_chars})
        elif budget["cps_exempt"]:
            bad.append({"cue_id": cue_id, "check": "zh_cps_exempt",
                        "reason": f"超短 cue（{budget['duration']:.2f}s < "
                                  f"1/{budget['cps_max']:g}s）：1 字也超 "
                                  f"{budget['cps_max']:g} 字/秒，按行宽 cap "
                                  f"{budget['line_cap']} 显示"
                                  f"（当前 {zh_chars} 字）",
                        "level": "warning",
                        "duration": budget["duration"],
                        "zh_chars": zh_chars,
                        "cps_cap": budget["cps_cap"]})
        elif zh_chars > budget["cap"] and zh_chars <= budget["line_cap"]:
            tier = "B" if zh_chars <= budget["soft_cap"] else "C"
            bad.append({
                "cue_id": cue_id, "check": "zh_cps_tolerance",
                "reason": f"{zh_chars} 字 / {budget['duration']:.2f}s = "
                          f"{zh_chars / budget['duration']:.1f} 字/秒"
                          f" > cap {budget['cap']}（宽容带 tier={tier}，"
                          f"soft_cap {budget['soft_cap']}，"
                          f"物理行宽 {budget['line_cap']}）",
                "level": "warning",
                "tier": tier,
                "zh_chars": zh_chars,
                "cap": budget["cap"],
                "soft_cap": budget["soft_cap"],
                "line_cap": budget["line_cap"],
                "duration": budget["duration"],
                "cps": round(zh_chars / budget["duration"], 1),
                "cps_max": budget["cps_max"],
                "retry_recommended": tier == "C"})

        # 门 4：术语命中（build_blocks 注入项逐条核对）。
        # T-056 收尾：术语表是可选资源，片段完全不含术语只记 warning +
        # record_only（与单元层 validate_terms 同口径），不再使片段/单元失败；
        # 缺译/A1/数字/T-025 等其他硬门不变。
        zh_flat = zh.replace("\n", "")
        for term in block.terms_by_cue.get(cue_id, []):
            policy = str(term.get("policy", ""))
            if policy == "translate":
                zh_value = str(term.get("zh", ""))
                if zh_value and not _term_zh_hit(zh_value, zh_flat):
                    bad.append({"cue_id": cue_id, "check": "term_zh",
                                "reason": f"术语「{term['term']}」"
                                          f"未使用译名「{zh_value}」",
                                "level": "warning", "record_only": True})
            elif policy == "keep":
                name = str(term.get("term", ""))
                if name and _squash_ws(name).casefold() not in \
                        _squash_ws(zh_flat).casefold():
                    bad.append({"cue_id": cue_id, "check": "term_keep",
                                "reason": f"keep 术语「{name}」"
                                          f"未保留英文原词",
                                "level": "warning", "record_only": True})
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

        # 门 7〔T-051 删除 zh_numeral〕：与数字多重集门重复、0 触发、无消费方；
        # 数字只由 semantic_units 多重集门与 warnings.json 承载。
    return bad


def validate_response(block, resp, cfg=None, *,
                      ascii_fragment_ok: bool = False) -> tuple[bool, list[dict]]:
    """校验模型响应（§10 形态）-> (ok, violations)。

    block: pipeline.translate_blocks.Block（或具备 cue_ids / cues /
    terms_by_cue 属性的对象）；resp: 解析后的 JSON 对象（未解析/解码
    失败属 M12 runner 职责，不在本门内）；cfg: config dict（None 时读
    真实 config.yaml，R9）。

    ``ascii_fragment_ok``（T-049，仅关键字）默认 False：旧 cue 协议行为
    不变。只允许 ``validate_semantic_response`` 在整单元 A1 已通过后的
    片段复核中传 True。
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
    violations += _cue_check_violations(block, by_id, cfg,
                                        ascii_fragment_ok=ascii_fragment_ok)
    ok = not any(v["level"] == "error" for v in violations)
    return ok, violations


# ---------------------------------------------------------------------------
# T-027 完整语义单元硬门（与旧 cue 响应协议并存，旧函数不静默放宽）
# ---------------------------------------------------------------------------

def _semantic_shape_violations(unit, resp) -> list[dict]:
    """单元响应形态门。

    T-066：``unit_id`` 形式门（每单元项数、``unit_id`` 精确匹配）降为
    ``level="warning"`` + ``record_only``——形式不符仍可用首项译文出片，
    不驱动重试、不置失败。**保留 error**：顶层/条目键形态破坏、
    ``translations`` 为空（缺译）、``zh_text`` 非字符串或空（占位语义随后
    仍由 A1 兜底）。
    """
    bad: list[dict] = []
    if not isinstance(resp, dict) or set(resp) != {"translations"}:
        return [{"unit_id": unit.unit_id, "check": "response_shape",
                 "reason": "顶层应为且仅为 translations 对象", "level": "error"}]
    items = resp.get("translations")
    if not isinstance(items, list):
        return [{"unit_id": unit.unit_id, "check": "response_shape",
                 "reason": "translations 应为数组", "level": "error"}]
    if not items:
        bad.append({"unit_id": unit.unit_id, "check": "unit_id_set",
                    "reason": "translations 为空（缺译）", "level": "error"})
        return bad
    if len(items) != 1:
        bad.append({"unit_id": unit.unit_id, "check": "unit_id_set",
                    "reason": f"每单元应恰好一项，实际 {len(items)} 项"
                              f"（取首项，只记录）",
                    "level": "warning", "record_only": True})
    for item in items:
        if not isinstance(item, dict) or set(item) != {"unit_id", "zh_text"}:
            bad.append({"unit_id": unit.unit_id, "check": "response_shape",
                        "reason": f"条目键应为 unit_id/zh_text: {item!r}",
                        "level": "error"})
            continue
        if item.get("unit_id") != unit.unit_id:
            bad.append({"unit_id": unit.unit_id, "check": "unit_id_set",
                        "reason": f"unit_id 不精确匹配: {item.get('unit_id')!r}"
                                  f"（按本单元解释，只记录）",
                        "level": "warning", "record_only": True})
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
    T-051：整单元无 CJK 时由 :func:`_unit_ascii_pass` 有界放行，并只记一条
    ``language_purity`` warning（不重试、不计 error）。
    """
    from pipeline.semantic_units import (
        TranslationError,
        map_unit_to_cues,
        write_number_warnings,
    )

    cfg = cfg if cfg is not None else load_config()
    violations = _semantic_shape_violations(unit, resp)
    # T-066：只有 error 级形态问题才终止；``unit_id`` 形式门已降 warning。
    if any(item.get("level") == "error" for item in violations):
        return False, violations, {}
    item = resp["translations"][0]
    zh_text = item["zh_text"]
    passthrough = None
    invalid = _content_valid_reason(zh_text, unit.terms)
    if invalid:
        # T-051：整单元 A1 有界放行（占位词/诊断串已由上一行拒绝，永不放行）。
        passthrough = _unit_ascii_pass(zh_text, unit)
        if passthrough is None:
            violations.append({"unit_id": unit.unit_id, "check": "content_valid",
                               "reason": invalid, "level": "error"})
            return False, violations, {}
        violations.append({"unit_id": unit.unit_id, "check": "language_purity",
                           "reason": passthrough, "level": "warning",
                           "passthrough": True})
    try:
        # T-033：行宽预算口径由 semantic_units.unit_line_budget 单点提供。
        mapping = map_unit_to_cues(unit, zh_text, cfg=cfg)
    except TranslationError as exc:
        return False, exc.violations, {"mapping_error": exc.diagnostics}
    applied = {fragment["cue_id"]: _fold_fragment(fragment["zh_text"], cue, cfg)
               for fragment, cue in zip(mapping["fragments"], unit.cues)}
    # 旧校验器只复用其字幕行数/字数/CPS 门；数字/术语已由单元层硬门处理。
    # T-049：整单元 A1 上面已通过，片段复核才允许纯 ASCII 源文保留片段；
    # ``en_text`` 供 ``_source_preserved_ascii`` 做整单元源文子串判定。
    from types import SimpleNamespace
    block = SimpleNamespace(cue_ids=unit.source_cue_ids, cues=unit.cues,
                            terms_by_cue=unit.terms_by_cue,
                            en_text=unit.en_text)
    cue_resp = {"translations": [{"cue_id": cid, "zh": zh}
                                 for cid, zh in applied.items()]}
    ok, cue_violations = validate_response(block, cue_resp, cfg,
                                           ascii_fragment_ok=True)
    for violation in cue_violations:
        if passthrough is not None and violation.get("check") == "language_purity":
            continue  # T-051：整单元放行只记恰一条 language_purity，避免重复
        violation["unit_id"] = unit.unit_id
        violations.append(violation)
    # T-051：`term_policy` 未知策略只保留片段层 warning，不再隐式升 error。
    budget_warning = mapping.get("budget_warning")
    if budget_warning:
        violations.append(budget_warning)
    # 锚序/重叠冲突只记录（level=warning + record_only），不进 error 集、
    # 不驱动整体重试，仅落单元审计。
    violations.extend(mapping.get("anchor_warnings") or [])
    mapping["applied"] = applied
    number_warnings = list(mapping.get("number_warnings") or [])
    if number_warnings and warnings_path is not None:
        write_number_warnings(warnings_path, unit.unit_id, attempt, number_warnings)
    return ok and not any(v["level"] == "error" for v in violations), violations, mapping
