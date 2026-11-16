"""双向交叉匹配（M8 Phase 1，ARCHITECTURE §7.2/§7.4）。

输入：ASR 侧候选（mine.py 产出）+ term_pool terms（§7.1 Term dict 列表）。

方向 1（纠错）：pool 的 term/alias 对 ASR 候选匹配：
  - 折叠：比较前双方做单大写字母段折叠（"B G P" -> "BGP"，§7.4）；
  - 短缩写（pool 折叠串全大写且 len <= glossary.acronym_max_len）：
    仅大小写敏感精确命中 -> 已命中；其余任何差异不产行、不抑制
    （AS ≠ as：禁止把普通小写词自动改写成缩写）；
  - 非短缩写，按序判定：
      casefold 词序精确相等 -> 已命中（纯大小写差异 §7.4 免审自动 apply、
        不进审核队列，不产行；运行期同规则 no-op 不改写——显示文本 =
        ASR 原文切片（§9.5），大小写属 ASR 原文风格非错误；翻译期 zh
        命中仍走 casefold，不受影响）；
      形态/空格守卫：去空格 + 剥词尾 s 后相等（networks/Network、
        data center/Datacenters）-> 已命中不产行——这些是合法英文形态
        差异而非 ASR 错误，禁止自动改写（运行期同规则，见下）；
      词序列连续包含（任一方向）-> 已命中（运行期按 span 命中，无编辑需求）；
      fuzzy 分 = rapidfuzz.fuzz.ratio(casefold 串)/100：
        >= glossary.auto_apply_score 且 pool 串去空格长度
           >= glossary.min_fuzzy_term_len
           -> 纠错行，tier_proposed = 术语 tier（§7.2：未审自动项保持原
              tier——glossary.md 精确项 A、章节扫描 B）；
        glossary.gray_zone_low <= 分（含短术语非精确命中）-> 灰区行
           （tier_proposed = C，只 flag）；
        < gray_zone_low -> 无命中（候选可进方向 2）。

方向 2（补充）：mine 候选对 pool 无任何命中 -> 补充候选（人审扩表，
TCP/UDP/Nagle/Jacobson 由此进入；tier_proposed = A：人工审核通过即
Tier A，未审不纳入 glossary.json）。

替换语义（编译与运行期共同遵守）：纠错的替换文本 = 命中的 pool 串
（term 或 alias 的规范大小写），而非统一替换 canonical term——ASR 用缩写
就补缩写、用全称就补全称，§6 相似度门因此天然可过（距离 <= 0.15 或 0）。
纯大小写差异与形态/空格变体（复数、连写分词差异）是合法英文形态，视为
已命中、不做任何改写——运行期匹配器必须遵守同一守卫，否则会把正确英文
（"networks"、"data centers"）改写成语义错误的规范形态。

ASR 匹配宇宙 = mine.py 候选（大写/折叠/频次过滤后）：字典无关设计下，
ASR 小写与低频文本不在本期范围（§13 OOV 简化），漏配由人审兜底。

阈值全部来自 config glossary.*（R9，缺键显式报错）。
纯函数：不读写文件、不加载模型。
"""

import re

from rapidfuzz import fuzz

from pipeline.edits import normalize_text

_SINGLE_UPPER_RE = re.compile(r"^[A-Z]$")


def find_abbrev_runs(tokens: list[str]) -> list[tuple[int, int, str]]:
    """扫描 token 序列中连续单个大写字母段（>= 2 个）。

    返回 [(start, end_exclusive, folded_text), ...]；mine.py 计数与
    本模块折叠比较共用（§7.4 匹配前折叠）。单个小写字母不成段。
    """
    runs: list[tuple[int, int, str]] = []
    start: int | None = None
    letters: list[str] = []
    for idx, token in enumerate(tokens):
        if _SINGLE_UPPER_RE.match(token):
            if start is None:
                start = idx
                letters = []
            letters.append(token)
        elif start is not None:
            if len(letters) >= 2:
                runs.append((start, idx, "".join(letters)))
            start = None
    if start is not None and len(letters) >= 2:
        runs.append((start, len(tokens), "".join(letters)))
    return runs


def fold_abbreviations(text: str) -> str:
    """对空白分词文本做折叠："B G P" -> "BGP"（§7.4 匹配前折叠）。"""
    words = text.split(" ")
    out: list[str] = []
    run: list[str] = []
    for word in words:
        if _SINGLE_UPPER_RE.match(word):
            run.append(word)
            continue
        if len(run) >= 2:
            out.append("".join(run))
        elif run:
            out.extend(run)
        run = []
        out.append(word)
    if len(run) >= 2:
        out.append("".join(run))
    elif run:
        out.extend(run)
    return " ".join(out)


def contains_word_window(haystack: list[str], needle: list[str]) -> bool:
    """needle 是否为 haystack 的连续词序列（空 needle 为 False）。"""
    if not needle or len(needle) > len(haystack):
        return False
    for i in range(len(haystack) - len(needle) + 1):
        if haystack[i:i + len(needle)] == needle:
            return True
    return False


def _norm_words(text: str) -> list[str]:
    """词序列归一（casefold + 仅字母数字，同 edits.normalize_text 风格），供比较。"""
    words = [normalize_text(word) for word in text.split()]
    return [word for word in words if word]


def _morph_key(joined: str) -> str:
    """形态键：去空格 + 剥尾缀一个 s（len >= 3 才剥），供形态守卫比较。

    "networks"/"Network" -> "network"；"data centers"/"Datacenters" ->
    "datacenter"；"data center"/"Datacenters" -> "datacenter"——单数/复数与
    连写/分词的组合差异也覆盖。剥取对比较双方对称，等价比较不受影响。
    """
    merged = joined.replace(" ", "")
    if len(merged) >= 3 and merged.endswith("s"):
        merged = merged[:-1]
    return merged


def _glossary_value(cfg: dict, key: str):
    try:
        return cfg["glossary"][key]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"config 缺少 glossary.{key}（R9：数值参数必须来自 config.yaml）") from exc


def _add_row(rows: dict, row: dict) -> None:
    """同 (kind, suggested_term, asr_text) 去重，保留 score 更高者。"""
    key = (row["kind"], row["suggested_term"], row["asr_text"])
    existing = rows.get(key)
    if existing is None or row["score"] > existing["score"]:
        rows[key] = row


def match_candidates(
    candidates: list[dict],
    pool_terms: list[dict],
    cfg: dict,
) -> list[dict]:
    """双向交叉匹配主入口（纯函数）。

    candidates: mine 产出候选 dict（text/count/score/context/video，可跨 video）；
    pool_terms: term_pool.json 的 terms（Term dict 列表，形状由
                validate_term_pool 保证）；
    返回 candidates.tsv 行列表（按 count×score 降序，同分按 asr_text 升序）：
      {kind, asr_text, suggested_term, score, count, context, tier_proposed,
       decision}
    decision 恒为空串，由人工填写（审核点 1）。
    """
    auto = float(_glossary_value(cfg, "auto_apply_score"))
    gray_low = float(_glossary_value(cfg, "gray_zone_low"))
    min_len = int(_glossary_value(cfg, "min_fuzzy_term_len"))
    abbr_max = int(_glossary_value(cfg, "acronym_max_len"))

    # 聚合跨 video 同名候选：count 求和、context 取首见、score 取最大
    asr: dict[str, dict] = {}
    for candidate in candidates:
        text = candidate["text"]
        entry = asr.get(text)
        if entry is None:
            asr[text] = {
                "text": text,
                "count": int(candidate["count"]),
                "score": float(candidate["score"]),
                "context": candidate["context"],
            }
        else:
            entry["count"] += int(candidate["count"])
            entry["score"] = max(entry["score"], float(candidate["score"]))

    # pool 串预计算（term + aliases；tier 为术语级 tier）
    pool: list[dict] = []
    for term in pool_terms:
        for string in [term["term"], *term.get("aliases", [])]:
            folded = fold_abbreviations(string)
            words = _norm_words(folded)
            pool.append({
                "term": term["term"],
                "tier": term.get("tier", "B"),
                "string": string,
                "folded": folded,
                "words": words,
                "joined": " ".join(words),
                "short": folded.isupper() and len(folded) <= abbr_max,
            })

    rows: dict[tuple[str, str, str], dict] = {}
    for candidate in asr.values():
        asr_folded = fold_abbreviations(candidate["text"])
        asr_words = _norm_words(asr_folded)
        asr_joined = " ".join(asr_words)
        hit = False  # 与 pool 发生任何命中（含无行命中）即不进方向 2

        for item in pool:
            # 短缩写（§7.4）：仅大小写敏感精确命中；其余差异不产行不抑制
            if item["short"]:
                if asr_folded == item["folded"]:
                    hit = True
                continue

            if asr_joined == item["joined"]:
                hit = True
                # 纯大小写差异：§7.4 免审自动 apply，不进审核队列（不产行）
                continue

            # 形态/空格守卫：复数变体与连写分词差异是合法英文形态而非 ASR
            # 错误，视为已命中、不产行（运行期同规则，禁止自动改写正确英文）
            if _morph_key(item["joined"]) == _morph_key(asr_joined):
                hit = True
                continue

            if contains_word_window(item["words"], asr_words) or \
                    contains_word_window(asr_words, item["words"]):
                hit = True  # 词序列包含：运行期按 span 命中，无编辑需求
                continue

            score = fuzz.ratio(item["joined"], asr_joined) / 100.0
            if score >= auto and len(item["joined"].replace(" ", "")) >= min_len:
                # 自动候选：tier_proposed = 术语 tier（精确项 A / 章节扫描 B）
                hit = True
                _add_row(rows, {
                    "kind": "correction",
                    "asr_text": candidate["text"],
                    "suggested_term": item["term"],
                    "score": score,
                    "count": candidate["count"],
                    "context": candidate["context"],
                    "tier_proposed": item["tier"],
                })
            elif score >= gray_low:
                # 灰区（含短术语非精确命中）：只 flag
                hit = True
                _add_row(rows, {
                    "kind": "correction",
                    "asr_text": candidate["text"],
                    "suggested_term": item["term"],
                    "score": score,
                    "count": candidate["count"],
                    "context": candidate["context"],
                    "tier_proposed": "C",
                })

        if not hit:
            # 方向 2：补充候选（供人审扩表；y 后按 Tier A 纳入，未审不纳入）
            _add_row(rows, {
                "kind": "supplement",
                "asr_text": candidate["text"],
                "suggested_term": candidate["text"],
                "score": candidate["score"],
                "count": candidate["count"],
                "context": candidate["context"],
                "tier_proposed": "A",
            })

    result = list(rows.values())
    result.sort(key=lambda row: (-(row["count"] * row["score"]), row["asr_text"]))
    for row in result:
        row["decision"] = ""
    return result
