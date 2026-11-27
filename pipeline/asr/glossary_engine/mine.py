"""ASR 侧候选挖掘（M8 Phase 1，ARCHITECTURE §7.4、§13）。

读 TRANSCRIPT_DIR/<video>/full.txt（Whisper 转写纯文本），用字典无关信号挖掘
ASR 侧候选术语，供 match.py 方向 2（补充候选）与 candidates.tsv 人审扩表。
实测 ASR 转写大量小写（TCP/UDP 常写作 "tcp"），因此四信号协同：

  信号 1  大写且非句首 token（len >= 2；覆盖全大写缩写 TCP 与首字母大写人名 Nagle）
  信号 2  大写多词 n-gram（连续 2-4 个首字母大写词，如 "Congestion Control"；
          多词连续大写本身即强信号，不排除句首窗口）
  信号 3  连续单个大写字母段折叠为缩写候选（§7.4 匹配前折叠，"B G P" -> "BGP"）
  信号 4  频次：casefold 全量计数（大小写无关，"频次覆盖任意大小写"——
          小写 "data center" 由此进入）；mining.stopwords（config，R9，
          英文封闭类功能词表）排除虚词，防止人审表被 "to/the/and" 淹没

候选按 casefold 词序键聚合，同一术语的大小写形态合并：
  - count：casefold 全量出现次数（信号 4 语义；句首出现也计入）；
  - 显示形态 text：最常见原始形态（并列取首见，倾向保留 "Google" 而非 "google"）；
  - score 大写证据分级：2 = 出现过全大写形态 -> 1.0；1 = 出现过含大写形态
    （token 需非句首；n-gram 需全词大写）-> 0.7；0 = 纯小写频次 -> 0.5
    （缩写信号强于标题强于纯频次，供 review 的 count×score 排序）；
  - context：首次出现所在句片段（截断，仅人审参考）。

stoplist 语义：只挡纯频次记录（evidence 0）；大写证据记录旁路 stoplist
（"Core" 这类疑似候选按卡片审核指引进表，由人工裁决）；含功能词的纯小写
n-gram（如 "end to end"）因此不可挖，属已知限制（大写全称 "End to End" /
缩写形态仍可挖；漏挖由人审兜底）。

子串裁剪：候选 X 与更长候选 Y 的词序列被包含且两者出现次数相等时，X 不单独
成候选（X 的每次出现都伴随 Y，单独成行只会重复，如 "Control" ⊂
"Congestion Control"）。

OOV 本期不实现（§13 登记的批准范围简化）：无字典依赖的候选全靠上述信号 +
频次覆盖；ASR 低频与 stoplist 内术语漏挖由 candidates.tsv 人工审核兜底。

句首判定（保守近似）：full.txt 无句界标注，按句末标点 . ! ? 与换行切段，
段内首个 token 的首字母大写不计为大写证据（大写属正常句法）；全大写形态
（缩写）不受此限。

纯函数核心 + 薄 IO：mine_candidates(text, min_freq, stopwords) 不读写文件；
mine_transcript 只读 full.txt。Windows 一律 pathlib，读写显式
encoding="utf-8"；禁止加载任何模型（阶段 3.x 纯 CPU）。
"""

import re
from collections import Counter
from pathlib import Path

from pipeline.config import TRANSCRIPT_DIR, load_config

from glossary_engine.match import contains_word_window, find_abbrev_runs

_TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9'\-]*")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?])\s+|\n+")
_POSSESSIVE_RE = re.compile(r"(?:'s|s')$", re.IGNORECASE)
_CONTEXT_MAX_CHARS = 90   # context 展示截断（仅人审参考），非行为阈值参数
_MIN_NGRAM = 2            # 多词 n-gram 下限（卡片：多词）
_MAX_NGRAM = 4            # 上限（防组合爆炸）
_CAPS_ALL = 2             # 大写证据：出现过全大写形态
_CAPS_SOME = 1            # 大写证据：出现过含大写形态（token 非句首 / n-gram 全词大写）
_CAPS_NONE = 0            # 大写证据：纯小写频次
_SCORE_BY_CAPS = {_CAPS_ALL: 1.0, _CAPS_SOME: 0.7, _CAPS_NONE: 0.5}


def split_sentences(text: str) -> list[str]:
    """保守句切：句末标点或换行切段（无句界标注下的近似，见模块 docstring）。"""
    return [seg for seg in _SENTENCE_SPLIT_RE.split(text) if seg.strip()]


def _normalized_word(token: str) -> str:
    """剥尾缀所有格（Nagle's -> Nagle），供候选键归一。"""
    return _POSSESSIVE_RE.sub("", token)


def _is_capitalized(token: str) -> bool:
    return bool(token) and token[0].isupper()


def _clip_context(sentence: str) -> str:
    sentence = " ".join(sentence.split())
    if len(sentence) <= _CONTEXT_MAX_CHARS:
        return sentence
    return sentence[: _CONTEXT_MAX_CHARS - 1] + "…"


def mine_candidates(
    text: str,
    min_freq: int,
    stopwords,
) -> list[dict]:
    """纯函数：full.txt 文本 -> 候选列表（count 降序，同频按 text 升序）。

    信号 1-4 与聚合语义见模块 docstring；句内先按 §7.4 折叠单大写字母段再
    统一计数。stopwords 为功能词可迭代对象（casefold 比较）。
    """
    if min_freq < 1:
        raise ValueError(f"min_freq 必须 >= 1，实际为 {min_freq}")
    stop = {str(word).casefold() for word in stopwords}

    # casefold 词序键 -> {total, caps, forms}；同一术语大小写形态合并
    stats: dict[tuple[str, ...], dict] = {}
    contexts: dict[tuple[str, ...], str] = {}

    def record(key: tuple[str, ...], raw: str, caps: int, context: str) -> None:
        entry = stats.get(key)
        if entry is None:
            stats[key] = {"total": 1, "caps": caps, "forms": Counter([raw])}
            contexts[key] = context
        else:
            entry["total"] += 1
            entry["caps"] = max(entry["caps"], caps)
            entry["forms"][raw] += 1

    for sentence in split_sentences(text):
        tokens = _TOKEN_RE.findall(sentence)
        if not tokens:
            continue
        context = _clip_context(sentence)

        # §7.4 匹配前折叠：连续单大写字母段（>= 2）折叠为单个 token
        run_at = {start: (end, folded) for start, end, folded in find_abbrev_runs(tokens)}
        stream: list[str] = []
        idx = 0
        while idx < len(tokens):
            if idx in run_at:
                end, folded = run_at[idx]
                stream.append(folded)
                idx = end
            else:
                stream.append(_normalized_word(tokens[idx]) or tokens[idx])
                idx += 1

        # token 信号（1/3/4 合一）：一次出现只记一条，大写证据旁路 stoplist
        for pos, raw in enumerate(stream):
            if len(raw) < 2:
                continue  # 单字母交给折叠信号（信号 3）
            key_word = raw.casefold()
            if raw.isupper():
                caps = _CAPS_ALL           # 全大写缩写证据不受句首限制
            elif _is_capitalized(raw) and pos > 0:
                caps = _CAPS_SOME          # 非句首首字母大写
            else:
                caps = _CAPS_NONE          # 纯频次（含句首 title case）
            if caps == _CAPS_NONE and key_word in stop:
                continue                   # stoplist 只挡纯频次记录
            record((key_word,), raw, caps, context)

        # n-gram 信号（2/4 合一）：2-4 词窗口，一次出现只记一条
        for i in range(len(stream)):
            for n in range(_MIN_NGRAM, _MAX_NGRAM + 1):
                end = i + n
                if end > len(stream):
                    break
                window = stream[i:end]
                if not all(_is_capitalized(word) for word in window):
                    # 纯频次 n-gram：任一功能词出现即放弃该窗口
                    if any(word.casefold() in stop for word in window):
                        break  # 窗口含功能词，更大窗口必然同样含它
                    record(
                        tuple(word.casefold() for word in window),
                        " ".join(window), _CAPS_NONE, context)
                else:
                    raw = " ".join(window)
                    caps = _CAPS_ALL if raw.isupper() else _CAPS_SOME
                    record(
                        tuple(word.casefold() for word in window),
                        raw, caps, context)

    candidates = []
    for key, entry in stats.items():
        if entry["total"] < min_freq:
            continue
        candidates.append({
            "text": entry["forms"].most_common(1)[0][0],
            "count": entry["total"],
            "caps": entry["caps"],
            "context": contexts[key],
            "words": list(key),
        })
    candidates = _prune_subsumed(candidates)
    for candidate in candidates:
        candidate["score"] = _SCORE_BY_CAPS[candidate.pop("caps")]
    candidates.sort(key=lambda c: (-c["count"], c["text"]))
    return candidates


def _prune_subsumed(candidates: list[dict]) -> list[dict]:
    """出现次数相等且词序列被更长候选包含的候选不单独保留（见模块 docstring）。"""
    kept: list[dict] = []
    for candidate in candidates:
        words = candidate["words"]
        subsumed = any(
            other["words"] != words
            and other["count"] == candidate["count"]
            and len(other["words"]) > len(words)
            and contains_word_window(other["words"], words)
            for other in candidates
        )
        if not subsumed:
            kept.append(candidate)
    return kept


def _mining_min_freq(cfg: dict) -> int:
    """读 mining.min_freq（R9：缺键/非法显式报错，禁止静默默认值）。"""
    try:
        value = cfg["mining"]["min_freq"]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            "config 缺少 mining.min_freq（R9：数值参数必须来自 config.yaml）") from exc
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"mining.min_freq 必须 >= 1 的 int，实际为 {value!r}")
    return value


def _mining_stopwords(cfg: dict) -> list[str]:
    """读 mining.stopwords（R9：缺键显式报错；条目必须为 str）。"""
    try:
        value = cfg["mining"]["stopwords"]
    except (KeyError, TypeError) as exc:
        raise ValueError(
            "config 缺少 mining.stopwords（R9：数值参数必须来自 config.yaml）") from exc
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"mining.stopwords 必须是 str 列表，实际为 {value!r}")
    return value


def mine_transcript(
    video: str,
    *,
    transcript_dir=None,
    cfg: dict | None = None,
) -> list[dict]:
    """读 TRANSCRIPT_DIR/<video>/full.txt -> 候选列表（附 video 字段）。

    transcript_dir / cfg 可注入（测试用）；缺省 TRANSCRIPT_DIR / load_config()。
    mining.min_freq 与 mining.stopwords 均来自 config.yaml（R9）。
    """
    base = Path(transcript_dir) if transcript_dir is not None else TRANSCRIPT_DIR
    cfg = cfg if cfg is not None else load_config()
    path = Path(base) / video / "full.txt"
    text = path.read_text(encoding="utf-8")
    candidates = mine_candidates(
        text, _mining_min_freq(cfg), _mining_stopwords(cfg))
    return [{**candidate, "video": video} for candidate in candidates]
