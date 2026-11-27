"""Stage 1: subtitle lines -> semantic units.

Rules first (cheap, deterministic), then LLM for complex cleanup.
Output: units.json + units.srt in the work dir.

A semantic unit is one complete spoken thought. The teacher's stuttering
subtitles (one line per pause) are merged into full sentences here, BEFORE
TTS, so the voice speaks each thought in one go.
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
# Lines ending with these are almost certainly mid-sentence.
CONTINUE_WORDS = ("的", "了", "在", "和", "与", "或", "但", "而", "则", "是", "把", "被", "给", "从", "向", "对", "因为", "所以", "如果", "虽然", "然后")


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


def should_merge(cur, nxt, max_chars=150, max_seconds=25):
    """Rule-based decision: merge two adjacent lines into one semantic unit."""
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
    # hard boundary: next line starts with a capital/label (rare in Chinese)
    b = nxt["text"].strip()
    if b and b[0] in "。！？；":
        return False
    # merge if current ends with a continuation word
    if any(a.endswith(w) for w in CONTINUE_WORDS):
        return True
    # merge if gap is small (< 0.6s) and neither line ends with punctuation
    if nxt["start"] - cur["end"] < 0.6:
        return True
    return False


def rule_merge(items, max_chars, max_seconds):
    units = []
    cur = dict(items[0])
    for nxt in items[1:]:
        if should_merge(cur, nxt, max_chars, max_seconds):
            cur["text"] += nxt["text"]
            cur["end"] = nxt["end"]
            cur["merged"] = True
        else:
            units.append(cur)
            cur = dict(nxt)
    units.append(cur)
    return units


def llm_cleanup(units, cfg):
    """LLM-based cleanup for merged units: keep only units that changed by rules,
    fix filler words and false starts, but never touch technical terms/numbers."""
    if not cfg.get("use", False):
        return units
    base = cfg["base_url"].rstrip("/")
    model = cfg["model"]
    timeout = cfg.get("timeout", 120)

    def call(text):
        body = {
            "model": model,
            "system": (
                "你是中文字幕清洗助手。输入一句字幕文本，输出JSON：{\"clean\":\"清洗后的文本\"}。"
                "规则：删除「嗯/啊/这个这个/就是就是」等无意义语气词和重复起头；"
                "保留全部术语、数字、公式、限定条件；不要把完整句子拆开；只输出JSON。"
            ),
            "prompt": json.dumps({"text": text}, ensure_ascii=False),
            "stream": False,
            "format": "json",
            "options": {"num_predict": 300, "thinking": False},
        }
        req = urllib.request.Request(
            base + "/api/generate",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json; charset=utf-8"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as r:
            out = json.load(r)
        data = json.loads(out["response"])
        return data.get("clean", text)

    for i, u in enumerate(units):
        # only clean units that were merged or contain obvious filler
        if not u.get("merged") and not re.search(r"嗯|啊|这个这个|就是就是|那个那个", u["text"]):
            continue
        try:
            cleaned = call(u["text"])
            if cleaned and len(cleaned) >= len(u["text"]) * 0.5:
                u["text"] = cleaned
                u["llm_cleaned"] = True
        except Exception as e:
            print(f"  LLM failed on unit {i+1}: {e}", flush=True)
        if (i + 1) % 20 == 0:
            print(f"  LLM cleaned {i+1}/{len(units)}", flush=True)
    return units


def fmt_ts(t):
    h = int(t // 3600)
    m = int((t % 3600) // 60)
    s = int(t % 60)
    ms = int(round((t - int(t)) * 1000))
    if ms == 1000:
        s += 1
        ms = 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--srt", required=True)
    ap.add_argument("--bilingual", action="store_true")
    ap.add_argument("--work-dir", required=True)
    ap.add_argument("--config", default="pipeline/config.yaml")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-llm", action="store_true")
    args = ap.parse_args()

    import yaml
    cfg = yaml.safe_load(open(args.config, encoding="utf-8"))
    s1 = cfg.get("stage1_segment", {})
    rules = s1.get("rules", {})

    os.makedirs(args.work_dir, exist_ok=True)
    items = parse_srt(args.srt, args.bilingual)
    if args.limit > 0:
        items = items[: args.limit]
    print(f"Loaded {len(items)} subtitle lines", flush=True)

    units = rule_merge(items, rules.get("max_unit_chars", 150), rules.get("max_unit_seconds", 25))
    print(f"Rule merge: {len(items)} -> {len(units)} units", flush=True)

    if not args.no_llm:
        llm_cfg = s1.get("llm", {})
        units = llm_cleanup(units, llm_cfg)

    json.dump(units, open(os.path.join(args.work_dir, "units.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    with open(os.path.join(args.work_dir, "units.srt"), "w", encoding="utf-8") as f:
        for i, u in enumerate(units, 1):
            f.write(f"{i}\n{fmt_ts(u['start'])} --> {fmt_ts(u['end'])}\n{u['text']}\n\n")
    print(f"Saved {len(units)} units to {args.work_dir}", flush=True)


if __name__ == "__main__":
    main()
