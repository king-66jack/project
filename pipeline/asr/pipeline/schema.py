"""分层 schema：事实层镜像 / 标注层 / 补丁层 / 显示层 / 术语表（ARCHITECTURE §2、§7.1）。

- Word / Annotation / Edit / Cue / Term / DisplayUnit 均为 dataclass，
  提供 from_dict / to_dict / validate 三个方法。
- 非法输入一律抛 ValueError，错误信息指明类名、字段与实际值。
- 内部规范表示：span 类字段一律 tuple[int, int]，行/别名列表一律 list[str]，
  时间一律 float；to_dict 输出 JSON 友好表示（span 为 list）。
- 事实层 Word 是 full.json 的原样镜像（save_alignment 的 word 结构），
  不做语义强约束（例如 end >= start 不校验）：对齐器原始数据原样进出。
"""

import dataclasses

# ---------------------------------------------------------------------------
# 契约枚举（ARCHITECTURE §2.2 / §2.3 / §7.1）
# ---------------------------------------------------------------------------

MATCH_VALUES = ("exact", "fuzzy", "fallback")
EDIT_OPS = ("replace", "delete")  # v1 禁止 insert
EDIT_SOURCES = ("glossary", "nlp", "llm")
TERM_TIERS = ("A", "B", "C")
TERM_POLICIES = ("keep", "translate")


# ---------------------------------------------------------------------------
# 解析辅助（统一报错格式，均抛 ValueError）
# ---------------------------------------------------------------------------


def _fields_of(cls) -> list[str]:
    return [f.name for f in dataclasses.fields(cls)]


def _require(data: dict, key: str, cls_name: str):
    if key not in data:
        raise ValueError(f"{cls_name}: 缺少必填字段 '{key}'")
    return data[key]


def _check_unknown_keys(data: dict, field_names: list[str], cls_name: str) -> None:
    unknown = sorted(set(data) - set(field_names))
    if unknown:
        raise ValueError(f"{cls_name}: 未知字段 {unknown}，允许的字段: {field_names}")


def _check_dict(data, cls_name: str) -> dict:
    if not isinstance(data, dict):
        raise ValueError(f"{cls_name}: 输入必须是 dict，实际为 {type(data).__name__}")
    return data


def _as_int(value, field: str, cls_name: str, *, min_value=None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{cls_name}.{field} 必须是 int，实际为 {value!r}")
    if min_value is not None and value < min_value:
        raise ValueError(f"{cls_name}.{field} 必须 >= {min_value}，实际为 {value}")
    return value


def _as_opt_int(value, field: str, cls_name: str, *, min_value=None):
    if value is None:
        return None
    return _as_int(value, field, cls_name, min_value=min_value)


def _as_float(value, field: str, cls_name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{cls_name}.{field} 必须是数值，实际为 {value!r}")
    return float(value)


def _as_str(value, field: str, cls_name: str, *, non_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{cls_name}.{field} 必须是 str，实际为 {value!r}")
    if non_empty and not value.strip():
        raise ValueError(f"{cls_name}.{field} 不能为空")
    return value


def _as_bool(value, field: str, cls_name: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{cls_name}.{field} 必须是 bool，实际为 {value!r}")
    return value


def _as_str_list(value, field: str, cls_name: str) -> list[str]:
    if not isinstance(value, list):
        raise ValueError(f"{cls_name}.{field} 必须是 list，实际为 {value!r}")
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{cls_name}.{field} 的元素必须是 str，实际为 {item!r}")
    return list(value)


def _as_span2(value, field: str, cls_name: str, *,
              allow_none: bool = False,
              min_value=None,
              require_order: bool = False):
    """二元素整数区间。Edit.span 的次序/越界语义归校验门（§6），schema 只查结构。"""
    if value is None:
        if allow_none:
            return None
        raise ValueError(f"{cls_name}.{field} 不能为 None")
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise ValueError(f"{cls_name}.{field} 必须是长度为 2 的 [i, j]，实际为 {value!r}")
    lo = _as_int(value[0], field + "[0]", cls_name, min_value=min_value)
    hi = _as_int(value[1], field + "[1]", cls_name, min_value=min_value)
    if require_order and lo > hi:
        raise ValueError(f"{cls_name}.{field} 要求 i <= j，实际为 [{lo}, {hi}]")
    return (lo, hi)


def _as_enum(value, field: str, cls_name: str, allowed) -> str:
    if value not in allowed:
        raise ValueError(f"{cls_name}.{field} 必须是 {list(allowed)} 之一，实际为 {value!r}")
    return value


# ---------------------------------------------------------------------------
# 事实层镜像（ARCHITECTURE §2.1，与 inference.py save_alignment 对齐，不得增删字段）
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Word:
    """full.json / chunk json 中 words[] 的原样结构。"""

    text: str
    start_time: float
    end_time: float
    global_start_time: float
    global_end_time: float

    def validate(self) -> None:
        _as_str(self.text, "text", "Word")
        for name in ("start_time", "end_time", "global_start_time", "global_end_time"):
            _as_float(getattr(self, name), name, "Word")
        # 事实层只读镜像：不校验 end >= start（对齐器原始数据原样保留）

    @classmethod
    def from_dict(cls, data) -> "Word":
        data = _check_dict(data, "Word")
        _check_unknown_keys(data, _fields_of(cls), "Word")
        word = cls(
            text=_require(data, "text", "Word"),
            start_time=_as_float(_require(data, "start_time", "Word"), "start_time", "Word"),
            end_time=_as_float(_require(data, "end_time", "Word"), "end_time", "Word"),
            global_start_time=_as_float(_require(data, "global_start_time", "Word"), "global_start_time", "Word"),
            global_end_time=_as_float(_require(data, "global_end_time", "Word"), "global_end_time", "Word"),
        )
        word.validate()
        return word

    def to_dict(self) -> dict:
        self.validate()
        return {
            "text": self.text,
            "start_time": self.start_time,
            "end_time": self.end_time,
            "global_start_time": self.global_start_time,
            "global_end_time": self.global_end_time,
        }


# ---------------------------------------------------------------------------
# 标注层（ARCHITECTURE §2.2）
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Annotation:
    """全局词标注，annotations.json 条目；与 full.json.words 等长同序。

    asr_span 为该词在所属 chunk transcription 中的字符区间 [s, e)；
    无法映射时为 None（R5：此时 punct_after 必须为空）。
    """

    idx: int
    text: str
    asr_span: tuple[int, int] | None
    punct_after: str = ""
    match: str = "exact"
    sentence_id: int | None = None

    def validate(self) -> None:
        _as_int(self.idx, "idx", "Annotation", min_value=0)
        _as_str(self.text, "text", "Annotation")
        _as_span2(self.asr_span, "asr_span", "Annotation",
                  allow_none=True, min_value=0, require_order=True)
        _as_str(self.punct_after, "punct_after", "Annotation")
        _as_enum(self.match, "match", "Annotation", MATCH_VALUES)
        _as_opt_int(self.sentence_id, "sentence_id", "Annotation", min_value=0)
        if self.match == "fallback" and self.punct_after != "":
            raise ValueError(
                "Annotation: match='fallback' 时 punct_after 必须为空（R5），"
                f"实际为 {self.punct_after!r}"
            )

    @classmethod
    def from_dict(cls, data) -> "Annotation":
        data = _check_dict(data, "Annotation")
        _check_unknown_keys(data, _fields_of(cls), "Annotation")
        annotation = cls(
            idx=_require(data, "idx", "Annotation"),
            text=_require(data, "text", "Annotation"),
            asr_span=data.get("asr_span"),
            punct_after=data.get("punct_after", ""),
            match=data.get("match", "exact"),
            sentence_id=data.get("sentence_id"),
        )
        annotation.validate()
        return annotation

    def to_dict(self) -> dict:
        self.validate()
        asr_span = None if self.asr_span is None else [self.asr_span[0], self.asr_span[1]]
        return {
            "idx": self.idx,
            "text": self.text,
            "asr_span": asr_span,
            "punct_after": self.punct_after,
            "match": self.match,
            "sentence_id": self.sentence_id,
        }


# ---------------------------------------------------------------------------
# 补丁层（ARCHITECTURE §2.3）
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Edit:
    """纠错指令。op 仅 replace|delete（v1 禁止 insert）；span 为闭区间源词索引。

    span 的数值语义（0 <= i <= j < N）由校验门 §6 负责，schema 只保证结构。
    delete 允许不带 text；to_dict 对 text=None 省略该键（与 §2.3 示例一致）。
    """

    op: str
    span: tuple[int, int]
    text: str | None
    source: str
    reason: str

    def validate(self) -> None:
        if self.op == "insert":
            raise ValueError("Edit.op='insert' 禁止使用：v1 仅允许 replace|delete（§2.3）")
        _as_enum(self.op, "op", "Edit", EDIT_OPS)
        _as_span2(self.span, "span", "Edit")
        if self.text is not None:
            _as_str(self.text, "text", "Edit")
        if self.op == "replace":
            if self.text is None:
                raise ValueError("Edit: op='replace' 必须携带 text")
            _as_str(self.text, "text", "Edit", non_empty=True)
        _as_enum(self.source, "source", "Edit", EDIT_SOURCES)
        _as_str(self.reason, "reason", "Edit", non_empty=True)

    @classmethod
    def from_dict(cls, data) -> "Edit":
        data = _check_dict(data, "Edit")
        _check_unknown_keys(data, _fields_of(cls), "Edit")
        edit = cls(
            op=_require(data, "op", "Edit"),
            span=_require(data, "span", "Edit"),
            text=data.get("text"),
            source=_require(data, "source", "Edit"),
            reason=_require(data, "reason", "Edit"),
        )
        edit.validate()
        return edit

    def to_dict(self) -> dict:
        self.validate()
        payload = {
            "op": self.op,
            "span": [self.span[0], self.span[1]],
        }
        if self.text is not None:
            payload["text"] = self.text
        payload["source"] = self.source
        payload["reason"] = self.reason
        return payload


# ---------------------------------------------------------------------------
# 显示层（ARCHITECTURE §2.4）
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Cue:
    """字幕 cue；word_span 为闭区间源词索引，时间继承自首末词（R8）。"""

    cue_id: int
    sentence_id: int
    word_span: tuple[int, int]
    start: float
    end: float
    en_lines: list[str]
    zh_lines: list[str]

    def validate(self) -> None:
        _as_int(self.cue_id, "cue_id", "Cue", min_value=0)
        _as_int(self.sentence_id, "sentence_id", "Cue", min_value=0)
        _as_span2(self.word_span, "word_span", "Cue", min_value=0, require_order=True)
        start = _as_float(self.start, "start", "Cue")
        end = _as_float(self.end, "end", "Cue")
        if end < start:
            raise ValueError(f"Cue: end ({end}) 不得早于 start ({start})")
        _as_str_list(self.en_lines, "en_lines", "Cue")
        _as_str_list(self.zh_lines, "zh_lines", "Cue")

    @classmethod
    def from_dict(cls, data) -> "Cue":
        data = _check_dict(data, "Cue")
        _check_unknown_keys(data, _fields_of(cls), "Cue")
        cue = cls(
            cue_id=_require(data, "cue_id", "Cue"),
            sentence_id=_require(data, "sentence_id", "Cue"),
            word_span=_require(data, "word_span", "Cue"),
            start=_as_float(_require(data, "start", "Cue"), "start", "Cue"),
            end=_as_float(_require(data, "end", "Cue"), "end", "Cue"),
            en_lines=_require(data, "en_lines", "Cue"),
            zh_lines=_require(data, "zh_lines", "Cue"),
        )
        cue.validate()
        return cue

    def to_dict(self) -> dict:
        self.validate()
        return {
            "cue_id": self.cue_id,
            "sentence_id": self.sentence_id,
            "word_span": [self.word_span[0], self.word_span[1]],
            "start": self.start,
            "end": self.end,
            "en_lines": list(self.en_lines),
            "zh_lines": list(self.zh_lines),
        }


@dataclasses.dataclass
class DisplayUnit:
    """渲染/切分使用的最小显示单元；edit span 为原子单元，不可拆分（R7）。

    时间原样继承源词区间（R8），因此不强制 end >= start。
    """

    text: str
    start: float
    end: float
    word_span: tuple[int, int]
    atomic: bool

    def validate(self) -> None:
        _as_str(self.text, "text", "DisplayUnit")
        _as_float(self.start, "start", "DisplayUnit")
        _as_float(self.end, "end", "DisplayUnit")
        _as_span2(self.word_span, "word_span", "DisplayUnit",
                  min_value=0, require_order=True)
        _as_bool(self.atomic, "atomic", "DisplayUnit")

    @classmethod
    def from_dict(cls, data) -> "DisplayUnit":
        data = _check_dict(data, "DisplayUnit")
        _check_unknown_keys(data, _fields_of(cls), "DisplayUnit")
        unit = cls(
            text=_require(data, "text", "DisplayUnit"),
            start=_as_float(_require(data, "start", "DisplayUnit"), "start", "DisplayUnit"),
            end=_as_float(_require(data, "end", "DisplayUnit"), "end", "DisplayUnit"),
            word_span=_require(data, "word_span", "DisplayUnit"),
            atomic=_require(data, "atomic", "DisplayUnit"),
        )
        unit.validate()
        return unit

    def to_dict(self) -> dict:
        self.validate()
        return {
            "text": self.text,
            "start": self.start,
            "end": self.end,
            "word_span": [self.word_span[0], self.word_span[1]],
            "atomic": self.atomic,
        }


# ---------------------------------------------------------------------------
# 术语表条目（ARCHITECTURE §7.1）
# ---------------------------------------------------------------------------


@dataclasses.dataclass
class Term:
    """glossary.json 条目；schema 即接口（§7.3）。"""

    term: str
    aliases: list[str]
    type: str
    source: str
    tier: str
    definition: str
    zh: str
    policy: str

    def validate(self) -> None:
        _as_str(self.term, "term", "Term", non_empty=True)
        _as_str_list(self.aliases, "aliases", "Term")
        _as_str(self.type, "type", "Term")
        _as_str(self.source, "source", "Term")
        _as_enum(self.tier, "tier", "Term", TERM_TIERS)
        _as_str(self.definition, "definition", "Term")
        _as_str(self.zh, "zh", "Term")
        # policy 生命周期分层："" = 未定（term_pool 中间态，M8 填充）；
        # 非空必须 ∈ TERM_POLICIES。glossary.json（运行期）由 validate_glossary 强制非空枚举。
        if self.policy != "":
            _as_enum(self.policy, "policy", "Term", TERM_POLICIES)

    @classmethod
    def from_dict(cls, data) -> "Term":
        data = _check_dict(data, "Term")
        _check_unknown_keys(data, _fields_of(cls), "Term")
        term = cls(
            term=_require(data, "term", "Term"),
            aliases=_require(data, "aliases", "Term"),
            type=_require(data, "type", "Term"),
            source=_require(data, "source", "Term"),
            tier=_require(data, "tier", "Term"),
            definition=_require(data, "definition", "Term"),
            zh=_require(data, "zh", "Term"),
            policy=_require(data, "policy", "Term"),
        )
        term.validate()
        return term

    def to_dict(self) -> dict:
        self.validate()
        return {
            "term": self.term,
            "aliases": list(self.aliases),
            "type": self.type,
            "source": self.source,
            "tier": self.tier,
            "definition": self.definition,
            "zh": self.zh,
            "policy": self.policy,
        }
