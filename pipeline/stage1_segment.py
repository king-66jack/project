"""Stage 1: subtitle lines -> semantic units.

Rules first (cheap, deterministic), then LLM for complex cleanup.
Output: units.json + units.srt in the work dir.

A semantic unit is one complete spoken thought. The teacher's stuttering
subtitles (one line per pause) are merged into full sentences here, BEFORE
TTS, so the voice speaks each thought in one go.

Owner contract (SPEC §6 / DESIGN §5): Stage1 is the ONLY owner of semantic
rewrite/shortening. TTS must never rewrite text. When C/A/B slot fitting
fails, the Runner calls ``shorten_text`` / ``shorten_units`` here and then
re-synthesizes; every decision is recorded in auditable JSON.

Measured parameters (I-06): speech rate and char budgets come from the
Stage0 survey (``<work-dir>/survey.json``), never from guessed constants.
A missing/invalid survey is a hard failure. Structural rule knobs
(``max_unit_seconds``, ``merge_gap_seconds``) live in pipeline/config.yaml
(F-05: config is the single source for numeric parameters).
"""

import argparse
import json
import os
import re
import sys
import urllib.request

TIME_RE = re.compile(
    r"(\d{2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{2}):(\d{2}):(\d{2})[,.](\d{3})"
)
# Chinese clause ending: sentence-final punctuation means a hard boundary.
END_PUNCT = "。！？；.!?;…"
# Clause-level punctuation: preserved as-is when merging (I-04).
SOFT_PUNCT = "，、,：:"
# Lines ending with these are almost certainly mid-sentence.
CONTINUE_WORDS = ("的", "了", "在", "和", "与", "或", "但", "而", "则", "是", "把", "被", "给", "从", "向", "对", "因为", "所以", "如果", "虽然", "然后")
# Discourse markers that start a NEW thought: never merge them into the
# previous unit (I-05 regression: next line "好，..." was swallowed).
DISCOURSE_STARTS = ("好的", "好", "那么", "接下来", "首先", "其次", "最后", "下面", "现在", "总之")
# Filler / false-start patterns (same set the LLM cleanup targets).
FILLER_RE = re.compile(r"嗯+|啊+|呃+|这个这个|就是就是|那个那个")
# Protected content (SPEC §6): numbers, latin terms, qualifier wording.
NUM_RE = re.compile(r"\d+(?:\.\d+)?")
TERM_RE = re.compile(r"[A-Za-z][A-Za-z0-9\-]*")
QUALIFIER_WORDS = ("当且仅当", "不超过", "不少于", "必须", "只有", "仅当", "至少", "至多", "最多", "最少", "除非", "不能", "不得", "禁止", "如果", "前提", "基本上", "通常", "大约", "可能")
# Existing Ollama generation cap (unchanged from the reference implementation).
NUM_PREDICT = 300


def parse_srt(path, bilingual=True):
    with open(path, "r", encoding="utf-8-sig") as f:
        content = f.read()
    items = []
    for block in re.split(r"\r?\n\r?\n", content.strip()):
        lines = [ln for ln in block.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        m = TIME_RE.search(lines[1])
        if not m:
            continue
        g = m.groups()
        start = int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3]) / 1000
        end = int(g[4]) * 3600 + int(g[5]) * 60 + int(g[6]) + int(g[7]) / 1000
        text = lines[-1].strip() if bilingual and len(lines) >= 4 else "".join(lines[2:]).strip()
        if text:
            items.append({"start": start, "end": end, "text": text})
    return items


# ---------------------------------------------------------------- survey ---

def load_survey(path):
    """Load the Stage0 survey. Missing/invalid survey is a hard error (I-06):
    Stage1 must not fall back to guessed speech-rate parameters."""
    if not os.path.exists(path):
        raise FileNotFoundError(
            f"survey not found: {path}; run pipeline/stage0_survey.py first "
            "(Stage1 parameters must come from measured survey data)")
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    rate = (data.get("subtitle") or {}).get("chars_per_sec_median")
    if not isinstance(rate, (int, float)) or rate <= 0:
        raise ValueError(
            f"invalid survey speech rate chars_per_sec_median={rate!r} in {path}; "
            "expected a positive measured value from Stage0")
    return data


def speech_rate(survey):
    """Measured chars/sec from Stage0 (baseline lecture18: 3.45, not 5)."""
    return float(survey["subtitle"]["chars_per_sec_median"])


def merge_char_budget(survey, max_unit_seconds):
    """Char cap derived from the measured rate, not a guessed 150 (I-06)."""
    return max(1, int(speech_rate(survey) * float(max_unit_seconds)))


# ----------------------------------------------------------------- merge ---

def _starts_new_thought(text):
    b = text.strip()
    for w in DISCOURSE_STARTS:
        if b.startswith(w):
            rest = b[len(w):]
            if not rest or rest[0] in "，,、。：:；;！？ ":
                return True
    return False


def should_merge(cur, nxt, max_chars, max_seconds, max_gap_sec):
    """Rule-based decision: merge two adjacent lines into one semantic unit.

    All numeric parameters are passed in by the caller: char budget from the
    survey rate, time/gap knobs from config (I-06 / F-05). No guessed defaults.
    """
    if not cur["text"] or not nxt["text"]:
        return False
    combined_len = len(cur["text"]) + len(nxt["text"])
    combined_sec = nxt["end"] - cur["start"]
    if combined_len > max_chars or combined_sec > max_seconds:
        return False
    a = cur["text"].strip()
    # hard boundary: current line ends with sentence-final punctuation
    if a and a[-1] in END_PUNCT:
        return False
    b = nxt["text"].strip()
    # hard boundary: next line starts with sentence-final punctuation
    if b and b[0] in END_PUNCT:
        return False
    # hard boundary: next line opens a new thought ("好，..." etc., I-05)
    if _starts_new_thought(b):
        return False
    # merge if current ends with a continuation word
    if any(a.endswith(w) for w in CONTINUE_WORDS):
        return True
    # merge if gap is small (config knob) and neither line ends with punctuation
    if nxt["start"] - cur["end"] < max_gap_sec:
        return True
    return False


def join_texts(a, b):
    """Merge two fragments WITHOUT losing punctuation or gluing clauses (I-04).

    - Existing trailing punctuation (soft or final) is preserved verbatim.
    - True mid-sentence continuations (ends with a continuation word) join
      directly, no separator inserted.
    - Otherwise a clause comma is inserted so TTS keeps the prosodic boundary
      instead of speaking two run-on clauses as one glued string.
    """
    a = a.rstrip()
    b = b.lstrip()
    if not a:
        return b
    if a[-1] in END_PUNCT or a[-1] in SOFT_PUNCT:
        return a + b
    if any(a.endswith(w) for w in CONTINUE_WORDS):
        return a + b
    return a + "，" + b


def rule_merge(items, max_chars, max_seconds, max_gap_sec):
    if not items:
        return []
    units = []
    cur = dict(items[0])
    for nxt in items[1:]:
        if should_merge(cur, nxt, max_chars, max_seconds, max_gap_sec):
            cur["text"] = join_texts(cur["text"], nxt["text"])
            cur["end"] = nxt["end"]
            cur["merged"] = True
        else:
            units.append(cur)
            cur = dict(nxt)
    units.append(cur)
    return units


# ------------------------------------------------------------- protected ---

def _protected(text):
    return (NUM_RE.findall(text), TERM_RE.findall(text),
            [w for w in QUALIFIER_WORDS if w in text])


def _preserves_content(orig, cand):
    """Return (ok, reason): numbers, latin terms, qualifier wording and the
    sentence-final punctuation must survive any rewrite (SPEC §6)."""
    if not cand:
        return False, "empty output"
    nums, terms, quals = _protected(orig)
    for n in nums:
        if n not in cand:
            return False, f"number lost: {n}"
    for t in terms:
        if t not in cand:
            return False, f"term lost: {t}"
    for q in quals:
        if q not in cand:
            return False, f"qualifier lost: {q}"
    if orig and orig[-1] in END_PUNCT and cand[-1] != orig[-1]:
        return False, "sentence-final punctuation changed"
    return True, ""


# ------------------------------------------------------------------- llm ---

def _ollama_generate(cfg, system, payload):
    base = cfg["base_url"].rstrip("/")
    body = {
        "model": cfg["model"],
        "system": system,
        "prompt": json.dumps(payload, ensure_ascii=False),
        "stream": False,
        "format": "json",
        # T-066/SPEC §6: 阶段内驻留（config stage1_segment.llm.keep_alive，
        # 默认 5m），阶段末 _unload 显式卸载；不再每次请求 keep_alive=0。
        "keep_alive": cfg["keep_alive"],
        "options": {"num_predict": NUM_PREDICT, "thinking": False},
    }
    req = urllib.request.Request(
        base + "/api/generate",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    # Local Ollama only: bypass environment proxies (ISSUES: NO_PROXY '[::1]'
    # breaks local calls on some HTTP stacks).
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=cfg.get("timeout", 120)) as r:
        out = json.load(r)
    return json.loads(out["response"])


def _unload(cfg):
    """T-066/SPEC §6：阶段末显式卸载 —— POST /api/generate {"keep_alive": 0}。

    keep_alive 由 0 改为阶段内驻留值后，本阶段结束必须主动卸载，否则
    4B 模型会在显存里滞留到 keep_alive 到期，与紧随其后的 TTS/Compress
    阶段抢 8GB 显存。卸载失败只告警（不影响本阶段产物）。
    """
    base = cfg["base_url"].rstrip("/")
    req = urllib.request.Request(
        base + "/api/generate",
        data=json.dumps({"model": cfg["model"], "keep_alive": 0}).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=30) as r:
            r.read()
    except Exception as exc:  # noqa: BLE001 - 卸载失败不改变阶段结果
        print(f"  Ollama unload failed (ignored): {exc}", flush=True)


CLEAN_SYSTEM = (
    "你是中文字幕清洗助手。输入JSON只包含当前这一条字幕文本，输出JSON：{\"clean\":\"清洗后的文本\"}。"
    "规则：删除「嗯/啊/这个这个/就是就是」等无意义语气词和重复起头；"
    "保留全部术语、数字、公式、限定条件；"
    "保留原文标点，尤其是句末标点，不得删除或改写标点；"
    "严禁把相邻字幕的内容并入本句，严禁新增原文没有的字词，输出不得长于原文；"
    "不要把完整句子拆开；只输出JSON。"
)


def llm_cleanup(units, cfg):
    """LLM-based cleanup for merged units: fix filler words and false starts,
    but never touch technical terms/numbers, never drop punctuation, never
    absorb adjacent subtitles (I-05). Rejected outputs keep the original."""
    if not cfg.get("use", False):
        return units
    min_keep_ratio = cfg.get("min_keep_ratio")
    if min_keep_ratio is None:
        raise ValueError("stage1_segment.llm.min_keep_ratio missing in config (F-05: config is the single source)")
    for i, u in enumerate(units):
        # only clean units that were merged or contain obvious filler
        if not u.get("merged") and not FILLER_RE.search(u["text"]):
            continue
        orig = u["text"]
        try:
            data = _ollama_generate(cfg, CLEAN_SYSTEM, {"text": orig})
            cleaned = data.get("clean", "")
        except Exception as e:
            print(f"  LLM failed on unit {i+1}: {e}", flush=True)
            continue
        reason = ""
        if not cleaned or len(cleaned) < len(orig) * float(min_keep_ratio):
            reason = "output too short (possible over-deletion)"
        elif len(cleaned) > len(orig):
            reason = "output longer than input (possible adjacent-subtitle absorption)"
        else:
            ok, reason = _preserves_content(orig, cleaned)
        if reason:
            u["llm_rejected"] = reason
            print(f"  LLM rejected on unit {i+1}: {reason}", flush=True)
        else:
            u["text"] = cleaned
            u["llm_cleaned"] = True
        if (i + 1) % 20 == 0:
            print(f"  LLM cleaned {i+1}/{len(units)}", flush=True)
    return units


# --------------------------------------------------------------- shorten ---

SHORTEN_SYSTEM = (
    "你是中文字幕缩短改写助手。输入JSON含 text、max_chars 和 must_keep，输出JSON：{\"shorten\":\"改写后的文本\"}。"
    "目标：不改变原意，把文本缩短到不超过 max_chars 个字符（含标点）。"
    "硬约束：保留全部术语（英文专有名词原样保留）、数字、公式；"
    "输入 must_keep 列出的词必须逐字出现在输出中；"
    "限定条件措辞（如 必须/只有/仅当/至少/不超过/除非/如果/基本上/通常 等）原样保留；"
    "保留句末标点；严禁新增原文没有的信息，严禁并入相邻字幕内容；"
    "只可删除冗余、合并重复表述、精简措辞；若输入含 feedback，必须修正其中指出的问题；只输出JSON。"
)


def _strip_fillers(text):
    """Deterministic fallback: remove fillers/false starts only (no truncation)."""
    out = FILLER_RE.sub("", text)
    out = re.sub(r"，{2,}", "，", out)
    out = re.sub(r"^，+", "", out)
    return out.strip()


def shorten_text(text, slot_sec, survey, llm_cfg=None):
    """Shorten one unit to fit its slot under the measured speech-rate budget
    (I-07). Stage1 is the only rewrite owner; TTS never edits text.

    Returns an auditable decision dict. ``ok=False`` means the text could not
    be shortened without losing protected content: the Runner must fail the
    task per SPEC §6 — never truncate text or stretch audio beyond the limit.
    """
    rate = speech_rate(survey)
    budget = max(1, int(float(slot_sec) * rate))
    decision = {
        "original_text": text,
        "text": text,
        "original_chars": len(text),
        "slot_sec": float(slot_sec),
        "chars_per_sec": rate,
        "budget_chars": budget,
        "ok": len(text) <= budget,
        "method": "none",
        "reason": "",
    }
    if decision["ok"]:
        return decision
    if llm_cfg and llm_cfg.get("use", False):
        nums, terms, quals = _protected(text)
        must_keep = sorted(set(nums + terms + quals))
        feedback = None
        for attempt in (1, 2):  # one retry with guard feedback, still fully validated
            payload = {"text": text, "max_chars": budget, "must_keep": must_keep}
            if feedback:
                payload["feedback"] = feedback
            try:
                data = _ollama_generate(llm_cfg, SHORTEN_SYSTEM, payload)
                cand = (data.get("shorten") or "").strip()
            except Exception as e:
                decision["llm_error"] = str(e)
                break
            if not cand:
                feedback = "输出为空"
                continue
            if len(cand) > budget:
                feedback = f"仍超字数预算：{len(cand)} > {budget}"
            else:
                ok, reason = _preserves_content(text, cand)
                if ok:
                    decision.update(text=cand, ok=True, method="llm")
                    decision["llm_attempts"] = attempt
                    return decision
                feedback = reason
            decision["llm_rejected"] = feedback
            decision["llm_attempts"] = attempt
    cand = _strip_fillers(text)
    if cand and len(cand) <= budget:
        ok, reason = _preserves_content(text, cand)
        if ok:
            decision.update(text=cand, ok=True, method="rule")
            return decision
        decision["rule_rejected"] = reason
    decision.update(
        ok=False, method="failed",
        reason="cannot fit speech-rate budget without losing terms/numbers/qualifiers; "
               "Runner must fail the task (no truncation, no over-limit stretch)")
    return decision


def shorten_units(entries, survey, llm_cfg=None):
    """Batch shorten for the Runner's over-slot re-synthesis loop.

    ``entries``: [{"id", "text", "slot_sec"}, ...] -> decision dicts with id.
    """
    out = []
    for e in entries:
        d = shorten_text(e["text"], e["slot_sec"], survey, llm_cfg)
        d["id"] = e.get("id")
        out.append(d)
    return out


# ---------------------------------------------------------------- output ---

def fmt_ts(t):
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    ms = int(round((t - int(t)) * 1000))
    if ms == 1000:
        s += 1
        ms = 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _atomic_write(path, content):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(content)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--srt")
    ap.add_argument("--bilingual", action="store_true")
    ap.add_argument("--work-dir", required=True)
    ap.add_argument("--config", default="pipeline/config.yaml")
    ap.add_argument("--survey", default=None,
                    help="survey.json path (default: <work-dir>/survey.json)")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--shorten-input", default=None,
                    help='JSON list of {"id","text","slot_sec"} for over-slot shortening')
    ap.add_argument("--shorten-output", default=None,
                    help="decision JSON output (default: <work-dir>/shorten_decisions.json)")
    args = ap.parse_args()

    import yaml
    with open(args.config, encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    s1 = cfg.get("stage1_segment", {})
    llm_cfg = {} if args.no_llm else s1.get("llm", {})
    if llm_cfg.get("use", False) and "keep_alive" not in llm_cfg:
        # T-066/SPEC §6：驻留值只来自 config（F-05：config 是唯一来源，
        # 不猜默认、不硬编码）。
        raise ValueError(
            "stage1_segment.llm.keep_alive missing in pipeline/config.yaml "
            "(F-05: config is the single source; T-066 阶段内驻留值)")

    os.makedirs(args.work_dir, exist_ok=True)
    survey_path = args.survey or os.path.join(args.work_dir, "survey.json")
    survey = load_survey(survey_path)  # hard failure if missing (I-06)
    rate = speech_rate(survey)

    if args.shorten_input:
        with open(args.shorten_input, encoding="utf-8") as f:
            entries = json.load(f)
        try:
            decisions = shorten_units(entries, survey, llm_cfg)
        finally:
            if llm_cfg.get("use", False):
                _unload(llm_cfg)
        out_path = args.shorten_output or os.path.join(args.work_dir, "shorten_decisions.json")
        _atomic_write(out_path, json.dumps(decisions, ensure_ascii=False, indent=2))
        n_ok = sum(1 for d in decisions if d["ok"])
        print(f"Shorten: {n_ok}/{len(decisions)} fit budget (rate={rate} chars/s) -> {out_path}", flush=True)
        return

    if not args.srt:
        ap.error("--srt is required unless --shorten-input is given")
    rules = s1.get("rules", {})
    max_seconds = rules.get("max_unit_seconds")
    max_gap_sec = rules.get("merge_gap_seconds")
    if max_seconds is None or max_gap_sec is None:
        raise ValueError(
            "stage1_segment.rules must define max_unit_seconds and merge_gap_seconds "
            "in pipeline/config.yaml (F-05: config is the single source; no guessed defaults)")
    max_chars = merge_char_budget(survey, max_seconds)

    items = parse_srt(args.srt, args.bilingual)
    if args.limit > 0:
        items = items[: args.limit]
    print(f"Loaded {len(items)} subtitle lines; survey rate={rate} chars/s, "
          f"unit budget={max_chars} chars / {max_seconds}s, merge gap<{max_gap_sec}s", flush=True)

    units = rule_merge(items, max_chars, max_seconds, max_gap_sec)
    print(f"Rule merge: {len(items)} -> {len(units)} units", flush=True)

    if llm_cfg.get("use", False):
        try:
            units = llm_cleanup(units, llm_cfg)
        finally:
            _unload(llm_cfg)  # T-066/SPEC §6：阶段末显式卸载

    _atomic_write(os.path.join(args.work_dir, "units.json"),
                  json.dumps(units, ensure_ascii=False, indent=2))
    srt = "".join(f"{i}\n{fmt_ts(u['start'])} --> {fmt_ts(u['end'])}\n{u['text']}\n\n"
                  for i, u in enumerate(units, 1))
    _atomic_write(os.path.join(args.work_dir, "units.srt"), srt)
    print(f"Saved {len(units)} units to {args.work_dir}", flush=True)


if __name__ == "__main__":
    main()