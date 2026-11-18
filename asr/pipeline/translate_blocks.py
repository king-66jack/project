"""翻译块构造 + 术语注入 + 自动缩块（M11，ARCHITECTURE §10，纯 CPU）。

M12 runner 的上游：把 cues.json 的 cue 按 sentence_id 句组（原子，永不
跨块）累积成翻译块，注入 §7.4 口径命中的 glossary 术语与前块尾部双语
锚，渲染 templates/translate.md（R10 外置）。全程纯函数，禁止任何
HTTP / Ollama 调用（翻译 runner 属 M12）。

块构造规格（§10 + M11 修订单）：
A. 按 sentence_id 连续游程分组，句组原子：同一句的 cue 永不跨块；
B. 贪心累加句组直到再加一组会超 translate.block_max_cues(15) 或
   translate.block_max_words(250)；单个句组自身超限时原子性优先，
   独占一块 + 警告（禁止拆句组）；
C. 术语注入：cue 英文按 §7.4 口径精确命中 glossary（term + aliases、
   normalize_text 小写化、短缩写大小写敏感），命中项注入
   {term, zh, policy}（不分 Tier：Tier B/C 的 zh 本就供翻译，M10 A2）；
D. 自动缩块：渲染后 estimate_tokens(prompt) > llm.max_prompt_tokens 时
   从块尾弹出句组移交下一块重新渲染，直至达标；缩到只剩单句组仍超限
   则警告 + 保留（禁止拆句组）；
E. 上下文锚：前块尾部 translate.anchor_sentences(2) 句的双语（en+zh），
   zh 来自传入 translations（cue_id -> 译文，M12 缓存），句组内任一 cue
   缺译文则该句锚仅英文；
F. payload 以 compact JSON 注入（M10b 实证 indent 显著膨胀）。

术语匹配复用 pipeline.nlp_a._glossary_surfaces（§7.4 surface 构建单源：
折叠/去重/超长与问句 term 跳过），只取 casefold 精确命中（nlp_a 的
fuzzy/morph/lev 是纠错语义，注入只认原文出现）；短缩写（全大写且去
空格 <= glossary.acronym_max_len）额外要求原文大小写敏感相等（AS ≠ as、
bgp ≠ BGP），避免功能词 casefold 重合造成的假注入。术语窗口不跨 cue
（多词术语跨 cue 拆分时不注入也不校验，见 translate_validate docstring）。
"""

import json

from pipeline.config import SCRIPT_DIR, load_config
from pipeline.edits import normalize_text
from pipeline.nlp_a import _glossary_surfaces
from pipeline.payload import estimate_tokens
from pipeline.schema import Cue

TEMPLATES_DIR = SCRIPT_DIR / "templates"
DEFAULT_COURSES_PATH = SCRIPT_DIR / "courses.yaml"
# courses.yaml 未配置 domain 时的兜底角色（修订单指定，非课程名）
DEFAULT_DOMAIN = "大学课程"

__all__ = ["Block", "build_blocks", "DEFAULT_DOMAIN"]


def _cfg_value(cfg: dict, section: str, key: str):
    try:
        return cfg[section][key]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            f"config 缺少 {section}.{key}（R9：参数必须来自 config.yaml）"
        ) from exc


# ---------------------------------------------------------------------------
# Block
# ---------------------------------------------------------------------------


class Block:
    """一个翻译块（§10）：构造产物 + 校验器所需上下文。

    payload 形状（compact JSON 注入，键序固定）：
      {"anchor": [...], "terms": [...],
       "cues": [{"id", "group", "en", "sec"}, ...]}
    terms 项：{"term", "zh", "policy"}；anchor 项：{"en", "zh"?}。
    """

    def __init__(self, no, cue_ids, groups, cues, en_words, terms,
                 terms_by_cue, anchor, domain, payload, prompt):
        self.no = no                      # 1 起始的块号
        self.cue_ids = cue_ids            # 块内 cue_id（构造序）
        self.groups = groups              # 句组（cue_id 游程列表，原子）
        self.cues = cues                  # Cue 对象（构造序）
        self.en_words = en_words          # 英文词数（行 split 计）
        self.terms = terms                # 块级去重术语 [{term, zh, policy}]
        self.terms_by_cue = terms_by_cue  # cue_id -> [{term, zh, policy}]
        self.anchor = anchor              # 前块尾句双语锚 [{en, zh?}]
        self.domain = domain              # 课程领域（模板 {{domain}}）
        self.payload = payload            # payload dict（注入前）
        self.prompt = prompt              # 渲染后的完整 prompt

    @property
    def payload_json(self) -> str:
        """实际注入模板的 compact JSON 串（与 prompt 尾部一致）。"""
        return json.dumps(self.payload, ensure_ascii=False)

    def __repr__(self) -> str:
        return (f"Block(no={self.no}, cues={len(self.cue_ids)}, "
                f"words={self.en_words}, terms={len(self.terms)})")


# ---------------------------------------------------------------------------
# 句组与块组装
# ---------------------------------------------------------------------------


def _sentence_groups(cues: list[Cue]) -> list[list[Cue]]:
    """cue 序列按 sentence_id 连续游程分组（句组原子，永不跨块）。"""
    if not cues:
        return []
    groups: list[list[Cue]] = []
    current = [cues[0]]
    for prev, cue in zip(cues, cues[1:]):
        if cue.sentence_id == prev.sentence_id:
            current.append(cue)
        else:
            groups.append(current)
            current = [cue]
    groups.append(current)
    return groups


def _group_word_count(group: list[Cue]) -> int:
    """句组英文词数：cue 各行 split 计数求和（与 block_max_words 同口径）。"""
    return sum(len(line.split()) for cue in group for line in cue.en_lines)


# ---------------------------------------------------------------------------
# 术语注入（§7.4 口径精确命中）
# ---------------------------------------------------------------------------


def _term_meta(glossary: dict) -> dict[str, dict]:
    """term 名 -> {term, zh, policy}（surface 表不携带 zh，侧表补齐）。"""
    return {
        str(term["term"]): {
            "term": str(term["term"]),
            "zh": str(term.get("zh", "")),
            "policy": str(term.get("policy", "")),
        }
        for term in glossary.get("terms", [])
    }


def _raw_norm(token: str) -> str:
    """大小写保留的去标点归一（短缩写大小写敏感比较用）。"""
    return "".join(ch for ch in token if ch.isalnum())


def _scan_cue_terms(text: str, surfaces: dict, meta: dict) -> list[dict]:
    """单 cue 英文的 glossary 精确命中（去重保序 [{term, zh, policy}]）。

    仅 nlp_a 精确分支的语义：casefold 词序相等；short_acro surface 额外
    要求原文去标点后大小写敏感相等（"BGP." 命中、"bgp" 不命中）。
    不做 fuzzy/morph 匹配（纠错语义属 nlp_a 通道，M11 修订单）。
    """
    tokens = text.split()
    win_words = [normalize_text(t) for t in tokens]
    n = len(tokens)
    hits: dict[str, dict] = {}
    for width in sorted(surfaces):
        if width > n:
            continue
        for start in range(n - width + 1):
            window = win_words[start:start + width]
            if not all(window):
                continue  # 纯标点 token 归一为空，不参与匹配（同 nlp_a）
            joined = " ".join(window)
            for surface in surfaces[width]:
                if joined != surface["joined"]:
                    continue
                if surface["short_acro"]:
                    raw = " ".join(_raw_norm(t)
                                   for t in tokens[start:start + width])
                    if raw != surface["string"]:
                        continue  # 大小写敏感：AS ≠ as、bgp ≠ BGP
                name = surface["term"]
                if name not in hits:
                    hits[name] = dict(meta[name])
    return list(hits.values())


# ---------------------------------------------------------------------------
# domain 与锚
# ---------------------------------------------------------------------------


def _resolve_domain(glossary, courses_path) -> str:
    """courses.yaml 的 courses.<id>.domain（M11 修订单，用户填写字段）。

    glossary["course"] 指向 courses.yaml 键；缺失/未配置/为空一律回退
    DEFAULT_DOMAIN + 警告（禁止硬编码课程名）。
    """
    course = glossary.get("course") if isinstance(glossary, dict) else None
    if course:
        try:
            path = courses_path if courses_path is not None \
                else DEFAULT_COURSES_PATH
            data = load_config(path)
            section = data.get("courses")
            entry = section.get(str(course)) if isinstance(section, dict) \
                else None
            domain = entry.get("domain") if isinstance(entry, dict) else None
            if isinstance(domain, str) and domain.strip():
                return domain.strip()
        except (OSError, ValueError) as exc:
            print(f"警告: 读取 courses.yaml 失败（course={course!r}），"
                  f"翻译角色回退「{DEFAULT_DOMAIN}」: {exc}")
            return DEFAULT_DOMAIN
    print(f"警告: courses.yaml 未配置 domain（course={course!r}），"
          f"翻译角色回退「{DEFAULT_DOMAIN}」")
    return DEFAULT_DOMAIN


def _translation_text(value) -> str:
    """translations 值归一为流文本：str 原样；list/tuple 拼接；剥除换行
    （锚是流文本，不携带 cue 行结构）。"""
    if isinstance(value, (list, tuple)):
        value = "".join(str(x) for x in value)
    return str(value).replace("\n", "")


def _build_anchor(prev_groups: list[list[Cue]], translations: dict,
                  anchor_sentences: int) -> list[dict]:
    """前块尾部 N 个句组的双语锚；句组内全部 cue 均有译文才带 zh。"""
    entries = []
    for group in prev_groups[-anchor_sentences:] if anchor_sentences > 0 \
            else []:
        en = " ".join(line for cue in group for line in cue.en_lines)
        if all(c.cue_id in translations for c in group):
            zh = "".join(_translation_text(translations[c.cue_id])
                         for c in group)
            entries.append({"en": en, "zh": zh})
        else:
            entries.append({"en": en})
    return entries


# ---------------------------------------------------------------------------
# payload 与渲染
# ---------------------------------------------------------------------------


def _block_payload(groups: list[list[Cue]], terms: list[dict],
                   anchor: list[dict]) -> dict:
    """payload dict（键序固定：anchor -> terms -> cues；compact 注入）。

    cues 项 group 为块内句组序号（1 起始），sec 为 cue 时长（2 位小数）。
    """
    group_no: dict[int, int] = {}
    for gi, group in enumerate(groups, start=1):
        for cue in group:
            group_no[cue.cue_id] = gi
    return {
        "anchor": anchor,
        "terms": terms,
        "cues": [
            {
                "id": cue.cue_id,
                "group": group_no[cue.cue_id],
                "en": list(cue.en_lines),
                "sec": round(cue.end - cue.start, 2),
            }
            for group in groups for cue in group
        ],
    }


def _render_prompt(template_text: str, domain: str, payload_json: str) -> str:
    """模板渲染：{{domain}} -> 领域，{{payload}} -> compact JSON（R10）。"""
    return template_text.replace("{{domain}}", domain) \
        .replace("{{payload}}", payload_json)


def _make_block(no: int, group_idx: list[int], prev_group_idx: list[int],
                groups: list[list[Cue]], surfaces: dict, meta: dict,
                domain: str, translations: dict, anchor_sentences: int,
                template_text: str) -> Block:
    """由句组下标构造一个块（术语注入 + 锚 + payload + 渲染）。"""
    block_groups = [groups[gi] for gi in group_idx]
    cues = [cue for group in block_groups for cue in group]

    terms_by_cue: dict[int, list[dict]] = {}
    for cue in cues:
        if surfaces:
            hits = _scan_cue_terms(
                " ".join(cue.en_lines), surfaces, meta)
            if hits:
                terms_by_cue[cue.cue_id] = hits
    terms: list[dict] = []
    seen: set[str] = set()
    for cue in cues:  # 块级去重保序（按 cue 与命中序）
        for hit in terms_by_cue.get(cue.cue_id, []):
            if hit["term"] not in seen:
                seen.add(hit["term"])
                terms.append(hit)

    anchor = _build_anchor([groups[gi] for gi in prev_group_idx],
                           translations, anchor_sentences)
    payload = _block_payload(block_groups, terms, anchor)
    payload_json = json.dumps(payload, ensure_ascii=False)  # compact（M10b F）
    prompt = _render_prompt(template_text, domain, payload_json)
    return Block(
        no=no,
        cue_ids=[cue.cue_id for cue in cues],
        groups=[[cue.cue_id for cue in group] for group in block_groups],
        cues=cues,
        en_words=sum(_group_word_count(g) for g in block_groups),
        terms=terms,
        terms_by_cue=terms_by_cue,
        anchor=anchor,
        domain=domain,
        payload=payload,
        prompt=prompt,
    )


# ---------------------------------------------------------------------------
# build_blocks
# ---------------------------------------------------------------------------


def build_blocks(cues, glossary, translations, cfg=None, *,
                 courses_path=None, templates_dir=None) -> list[Block]:
    """构造翻译块（§10，纯函数；不写文件、不联网）。

    cues: list[Cue]（cues.json 顺序）；glossary: load_glossary() 的 dict
    或 None；translations: cue_id -> str|list[str]（M12 缓存，缺省 {}）；
    cfg: config dict（None 时读真实 config.yaml，R9）。

    courses_path / templates_dir 仅测试注入用（镜像 arbitrate.build_task
    的可测性关键字）。

    自动缩块（D）：渲染后估算 token 超预算则从块尾弹出句组移交下一块；
    单句组仍超限则警告 + 保留。返回块列表（no 1 起始连续）。
    """
    cfg = cfg if cfg is not None else load_config()
    max_cues = int(_cfg_value(cfg, "translate", "block_max_cues"))
    max_words = int(_cfg_value(cfg, "translate", "block_max_words"))
    anchor_sentences = int(_cfg_value(cfg, "translate", "anchor_sentences"))
    max_tokens = int(_cfg_value(cfg, "llm", "max_prompt_tokens"))

    surfaces: dict = {}
    meta: dict = {}
    if isinstance(glossary, dict) and glossary.get("terms"):
        abbr_max = int(_cfg_value(cfg, "glossary", "acronym_max_len"))
        max_term_words = int(_cfg_value(cfg, "glossary", "max_term_words"))
        surfaces = _glossary_surfaces(
            glossary, abbr_max, max_term_words=max_term_words)
        meta = _term_meta(glossary)

    domain = _resolve_domain(glossary, courses_path)
    base = templates_dir if templates_dir is not None else TEMPLATES_DIR
    template_path = base / "translate.md"
    with template_path.open("r", encoding="utf-8") as f:
        template_text = f.read()

    translations = translations or {}
    groups = _sentence_groups(list(cues))
    if not groups:
        return []

    queue = list(range(len(groups)))  # 待分配句组下标（FIFO）
    blocks: list[Block] = []
    prev_group_idx: list[int] = []
    no = 0
    while queue:
        # B：贪心累加句组（原子），再加一组超限即止
        current: list[int] = []
        while queue:
            group = groups[queue[0]]
            if current and (
                    sum(len(groups[i]) for i in current) + len(group)
                    > max_cues
                    or sum(_group_word_count(groups[i]) for i in current)
                    + _group_word_count(group) > max_words):
                break
            current.append(queue.pop(0))
        if not current:
            # 队首句组自身超限：原子性优先，独占一块（禁止拆句组）
            current.append(queue.pop(0))

        # D：prompt 预算门——渲染后超预算则从块尾弹出句组移交下一块
        while True:
            block = _make_block(no + 1, current, prev_group_idx, groups,
                                surfaces, meta, domain, translations,
                                anchor_sentences, template_text)
            est = estimate_tokens(block.prompt)
            if est <= max_tokens:
                break
            if len(current) == 1:
                print(f"警告: 块 {no + 1} 仅剩单句组仍超 prompt 预算"
                      f"（估算 {est} token > {max_tokens}），"
                      f"原子性优先保留（禁止拆句组）")
                break
            popped = current.pop()
            queue.insert(0, popped)
            print(f"自动缩块: 块 {no + 1} 估算 {est} token 超预算"
                  f" {max_tokens}，弹出句组（sentence_id "
                  f"{groups[popped][0].sentence_id}）移交下一块")

        cues_n = sum(len(groups[i]) for i in current)
        words_n = sum(_group_word_count(groups[i]) for i in current)
        if cues_n > max_cues or words_n > max_words:
            print(f"警告: 块 {no + 1} 句组自身超限"
                  f"（{cues_n} cue / {words_n} 词 > 上限 "
                  f"{max_cues} cue / {max_words} 词），"
                  f"原子性优先独占保留")
        blocks.append(block)
        prev_group_idx = current
        no += 1
    return blocks
