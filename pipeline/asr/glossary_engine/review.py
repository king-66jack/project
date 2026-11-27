"""candidates.tsv 生成与编译（M8，审核点 1 / 2 表）。

generate_candidates_tsv: match.py 行 -> <course_dir>/candidates.tsv。
  - 表头注释行（# 开头）含审核指引（卡片指定）；
  - 列：kind / asr_text / suggested_term / score / count / context /
        tier_proposed / decision；
  - 按 count×score 降序（match.py 已排序，此处保序写出）；
  - decision 列留空待人工填写：y = 纳入（人审通过 -> Tier A），n = 剔除，
    留空 = 未审（纠错自动项保持 tier_proposed 处理、补充项不纳入）。

read_candidates_tsv: 表 -> 行 dict 列表（跳过 # 注释 / 空行 / 列头；
decision 原样保留，供 compile 消费）。

compile_candidates: 审核表 -> 编译后术语列表（纯函数，Phase 2 / Phase 3 共用）。
  - decision 严格取值 y / n / 留空（大小写不敏感，其余报错并附行号）；
  - 纠错 y：术语 tier 升 A（人审通过，§7.2），aliases += asr_text
    （casefold 去重；asr_text 与术语仅大小写差异时不加 alias，运行期
    casefold 匹配解决）；纠错 n / 留空：术语保持 pool 原状（不升 tier、
    不加 alias，n 与留空操作等价、统计分列）；
  - 补充 y：新增术语（tier A、source="candidates.tsv"、type="term"、
    definition/zh/policy 空串，走 validate_term 形状自检）；同一补充术语
    的多行 y 视为追加 alias 变体；补充 n / 留空：不纳入（供人审扩表语义）。

generate_zh_review_tsv / read_zh_review_tsv: 审核点 2 表（zh/policy 提案）。
  - 列：term / tier / policy_proposed / zh_proposed / decision；
  - 表头注释含审核指引：n = 弃用提案改用兜底（zh=term、policy=keep），
    y = 采纳（可先改写单元格），留空 = 未审（默认采纳提案）。

apply_zh_review（Phase 3，glossary.json 编译）: 决策 -> 最终 zh/policy。
  - y / 留空 = 采纳该行 policy_proposed / zh_proposed 单元格现值
    （y 可先改写单元格，按现值采纳；留空 = 未审默认采纳提案）；
  - n = 弃用提案 -> 机械兜底 zh=term、policy=keep（宁缺勿错，§7.1）；
    提案两格均为空且未审（LLM 失败）-> 同样兜底；
  - decision / policy 严格校验（大小写不敏感），zh 非空；
  - 表必须逐术语覆盖编译术语，缺失/重复行报错。

Windows 一律 pathlib，读写显式 encoding="utf-8"。
"""

from pathlib import Path

from glossary_engine.schema import validate_term

COLUMNS = [
    "kind", "asr_text", "suggested_term", "score", "count",
    "context", "tier_proposed", "decision",
]

_HEADER_COMMENTS = [
    "# candidates.tsv 审核点 1 —— 请填写 decision 列后回复 continue（禁止跳过）",
    "# decision 取值: y = 纳入（人审通过 -> Tier A）；n = 剔除；留空 = 未审",
    "# 未审的纠错自动项按 tier_proposed 处理（A=免审 apply / B=过全部门 apply / C=只 flag）；",
    "# 未审的补充项不纳入 glossary.json（补充候选仅供人审扩表）",
    "# 审核指引:",
    "#   - scrutinize 短/常见词别名与假别名（如 \"In IP\"、\"Core\"），疑似即 n",
    "#   - 补充候选里的人名/裸缩写（Nagle/Jacobson/TCP/UDP）确认拼写后 y",
    "#   - 裸缩写与专名（TCP/ECN/DCTCP/BBR/pFabric/MapReduce 等）确认拼写后 y；",
    "#     普通词与假别名 n；已有条目的重复命中 n",
]


def _tsv_cell(value) -> str:
    """TSV 单元格字符串化：float 保留 3 位小数；制表符/换行替换为空格（防串行）。"""
    if isinstance(value, float):
        text = f"{value:.3f}"
    else:
        text = "" if value is None else str(value)
    return text.replace("\t", " ").replace("\n", " ").replace("\r", " ")


def generate_candidates_tsv(rows: list[dict], path) -> Path:
    """行列表 -> candidates.tsv（utf-8，制表符分隔，保序）。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        for line in _HEADER_COMMENTS:
            f.write(line + "\n")
        f.write("\t".join(COLUMNS) + "\n")
        for row in rows:
            f.write("\t".join(_tsv_cell(row.get(column, "")) for column in COLUMNS) + "\n")
    return path


def read_candidates_tsv(path) -> list[dict]:
    """读回 candidates.tsv -> 行 dict 列表（字符串值，decision 原样保留）。"""
    path = Path(path)
    rows: list[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if not line or line.startswith("#"):
                continue
            if line.startswith("kind\t"):
                continue  # 列头行
            cells = line.split("\t")
            rows.append(
                {column: cells[i] if i < len(cells) else ""
                 for i, column in enumerate(COLUMNS)})
    return rows


# ---------------------------------------------------------------------------
# M8 Phase 2：candidates.tsv 编译 + zh_review.tsv（审核点 2）
# ---------------------------------------------------------------------------

ZH_COLUMNS = ["term", "tier", "policy_proposed", "zh_proposed", "decision",
              "preserved_manual"]

_ZH_HEADER_COMMENTS = [
    "# zh_review.tsv 审核点 2 —— 请审译名后回复 continue（禁止跳过）",
    "# decision 取值: y = 采纳本行（可先改写 policy_proposed / zh_proposed 单元格）；",
    "#                 n = 弃用提案，改用兜底（zh=term 本身、policy=keep，宁缺勿错）；",
    "#                 留空 = 未审（默认采纳提案）",
    "# policy: keep = 字幕保留英文（缩写/品牌名）；translate = 字幕用中文译名",
    "# 缩写类术语已机械预填 keep/zh=term，无需审核；标 n 可改为人工翻译",
    "# preserved_manual=y：既有 glossary 的 zh/policy 与提案不同，已保留人工值",
]


def _fold(text: str) -> str:
    """casefold 归一（compile 内部 alias 去重键）。"""
    return text.strip().casefold()


def compile_candidates(rows: list[dict], pool_terms: list[dict]) -> tuple[list[dict], dict]:
    """candidates.tsv 审核行 + term_pool -> 编译术语列表（纯函数，不改输入）。

    返回 (compiled_terms, stats)；stats 记录 y/n/留空计数、tier 升 A 术语、
    新增 alias 数与新增术语表，供 CLI 汇总与完成报告的 y-n 计数。
    """
    by_term: dict[str, dict] = {}
    for term in pool_terms:
        # 浅拷贝 + 复制 aliases 列表，避免改写 pool 原数据（Phase 3 重编译需确定性）
        by_term[term["term"]] = {**term, "aliases": list(term.get("aliases", []))}

    stats = {
        "correction_y": 0, "correction_n": 0, "correction_blank": 0,
        "supplement_y": 0, "supplement_n": 0, "supplement_blank": 0,
        "promoted": [], "aliases_added": 0, "supplements_added": [],
    }

    for index, row in enumerate(rows, start=1):
        decision = row.get("decision", "").strip().casefold()
        if decision not in ("y", "n", ""):
            raise ValueError(
                f"candidates.tsv 第 {index} 数据行 decision 非法: "
                f"{decision!r}（只允许 y / n / 留空）")
        kind = row.get("kind", "")
        if kind == "correction":
            term_name = row.get("suggested_term", "")
            term = by_term.get(term_name)
            if decision == "y":
                if term is None:
                    raise ValueError(
                        f"candidates.tsv 第 {index} 数据行: 纠错行 suggested_term "
                        f"不在 term_pool: {term_name!r}（请先 --step extract 重建 pool）")
                term["tier"] = "A"  # 人审通过 -> Tier A（§7.2）
                stats["correction_y"] += 1
                stats["promoted"].append(term_name)
                asr_text = row.get("asr_text", "")
                known = {_fold(term["term"]), *(_fold(a) for a in term["aliases"])}
                if _fold(asr_text) and _fold(asr_text) not in known:
                    term["aliases"].append(asr_text)
                    stats["aliases_added"] += 1
            elif decision == "n":
                stats["correction_n"] += 1
            else:
                stats["correction_blank"] += 1
        elif kind == "supplement":
            if decision != "y":
                if decision == "n":
                    stats["supplement_n"] += 1
                else:
                    stats["supplement_blank"] += 1
                continue  # 未审/剔除的补充项不纳入（供人审扩表语义）
            term_name = row.get("suggested_term", "").strip()
            asr_text = row.get("asr_text", "").strip()
            if not term_name:
                raise ValueError(
                    f"candidates.tsv 第 {index} 数据行: supplement y 但 suggested_term 为空")
            existing = by_term.get(term_name)
            if existing is None:
                new_term = {
                    "term": term_name,
                    "aliases": [] if _fold(asr_text) == _fold(term_name) else [asr_text],
                    "type": "term",
                    "source": "candidates.tsv",
                    "tier": "A",
                    "definition": "",
                    "zh": "",
                    "policy": "",
                }
                validate_term(new_term)  # 形状自检（term_pool 中间态允许 zh/policy 空）
                by_term[term_name] = new_term
                stats["supplements_added"].append(term_name)
            elif existing.get("source") != "candidates.tsv":
                raise ValueError(
                    f"candidates.tsv 第 {index} 数据行: 补充术语已存在于 term_pool: "
                    f"{term_name!r}（重复补充请人工核对审核表）")
            else:
                # 同一补充术语的第二个 asr 变体行：追加 alias，不重复建条
                known = {_fold(existing["term"]), *(_fold(a) for a in existing["aliases"])}
                if _fold(asr_text) and _fold(asr_text) not in known:
                    existing["aliases"].append(asr_text)
                    stats["aliases_added"] += 1
            stats["supplement_y"] += 1
        else:
            raise ValueError(f"candidates.tsv 第 {index} 数据行 kind 非法: {kind!r}")

    return list(by_term.values()), stats


def generate_zh_review_tsv(terms: list[dict], proposals: dict[str, dict], path,
                           preserved: set[str] | None = None) -> Path:
    """编译术语 + zh/policy 提案 -> zh_review.tsv（保序：pool 顺序 + 追加补充）。

    proposals: {term: {"zh": str, "policy": str}}；缺失项按空单元格写出
    （提案失败项，由人工在表中填写）。
    """
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        for line in _ZH_HEADER_COMMENTS:
            f.write(line + "\n")
        f.write("\t".join(ZH_COLUMNS) + "\n")
        for term in terms:
            proposal = proposals.get(term["term"], {})
            row = {
                "term": term["term"],
                "tier": term["tier"],
                "policy_proposed": proposal.get("policy", ""),
                "zh_proposed": proposal.get("zh", ""),
                "decision": "",
                "preserved_manual": (
                    "y" if preserved and term["term"] in preserved else ""),
            }
            f.write("\t".join(_tsv_cell(row.get(column, "")) for column in ZH_COLUMNS) + "\n")
    return path


def read_zh_review_tsv(path) -> list[dict]:
    """读回 zh_review.tsv -> 行 dict 列表（字符串值，decision 原样保留）。"""
    path = Path(path)
    rows: list[dict] = []
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\r\n")
            if not line or line.startswith("#"):
                continue
            if line.startswith("term\t"):
                continue  # 列头行
            cells = line.split("\t")
            rows.append(
                {column: cells[i] if i < len(cells) else ""
                 for i, column in enumerate(ZH_COLUMNS)})
    return rows


def apply_zh_review(terms: list[dict], zh_rows: list[dict]) -> list[dict]:
    """zh_review.tsv 决策 -> 最终 zh/policy 应用到编译术语（纯函数，保序）。

    规则见模块 docstring（apply_zh_review 节）；不改输入列表，逐项浅拷贝。
    """
    by_term: dict[str, dict] = {}
    for index, row in enumerate(zh_rows, start=1):
        name = row.get("term", "").strip()
        if not name:
            raise ValueError(f"zh_review.tsv 第 {index} 数据行 term 为空")
        if name in by_term:
            raise ValueError(f"zh_review.tsv 第 {index} 数据行术语重复: {name!r}")
        by_term[name] = row

    out: list[dict] = []
    for term in terms:
        name = term["term"]
        row = by_term.get(name)
        if row is None:
            raise ValueError(
                f"zh_review.tsv 缺少术语行: {name!r}（表必须覆盖全部编译术语）")
        decision = row.get("decision", "").strip().casefold()
        if decision not in ("y", "n", ""):
            raise ValueError(
                f"zh_review.tsv 术语 {name!r} decision 非法: "
                f"{decision!r}（只允许 y / n / 留空）")
        zh = row.get("zh_proposed", "").strip()
        policy = row.get("policy_proposed", "").strip()
        if decision == "n" or (not zh and not policy):
            # 弃用提案 / 提案两格为空且未审（LLM 失败项）-> 机械兜底（宁缺勿错）
            final_zh, final_policy = name, "keep"
        else:
            if not zh:
                raise ValueError(
                    f"zh_review.tsv 术语 {name!r}: zh_proposed 为空但 "
                    f"policy_proposed={policy!r}（提案不完整，请人工补齐或标 n 走兜底）")
            if policy not in ("keep", "translate"):
                raise ValueError(
                    f"zh_review.tsv 术语 {name!r}: policy_proposed 非法: "
                    f"{policy!r}（只允许 keep / translate）")
            final_zh, final_policy = zh, policy
        out.append({**term, "zh": final_zh, "policy": final_policy})
    return out
