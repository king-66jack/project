"""CS168 课程插件（M7，ARCHITECTURE §7.5）。

fetch：git clone --depth 1 教材仓库并 pin clone 时 HEAD（经 build.py 写入 .version）。
extract：glossary.md 的 HTML <table>（Tier A）+ 各章节目录 .md 扫描（Tier B）→ list[Term]。

本文件是 cs168 专属逻辑的唯一居所；glossary_engine/ 保持零课程知识（§7.3）。
课程抽取参数（目录清单 / frequency_threshold）全部来自同目录 rules.yaml，
本文件不硬编码数值参数。

zh / policy 一律留空字符串（M8 职责，禁止在本插件生成译名或策略）。
"""

import os
import re
import shutil
import stat
import subprocess
from pathlib import Path

import yaml
from bs4 import BeautifulSoup
from markdown_it import MarkdownIt

from glossary_engine.base import CoursePlugin
from pipeline.schema import Term

_RULES_PATH = Path(__file__).resolve().parent / "rules.yaml"

_MD = MarkdownIt()  # 仅用于提取标题/加粗/链接结构，与渲染无关

# 条目归一化（§7.5，规则 1-4）
_SEE_PAREN_RE = re.compile(r"\s*\((?:see|See)\s+[^)]*\)\s*")       # (see …)
_BARE_ABBREV_RE = re.compile(r"^[A-Z][A-Z0-9]{1,5}$")              # 全大写 2-6 字符
_PAREN_SPLIT_RE = re.compile(r"^(.*?)\s*\(([^)]*)\)\s*$")
_SHORT_FOR_RE = re.compile(r"^Short for (.+)$")
_LEADING_THE_RE = re.compile(r"^The\s+(?=[A-Z])")

# 章节扫描（§7.5）
_FRONTMATTER_RE = re.compile(r"\A---\s*\n.*?\n---\s*\n?", re.S)
_FENCE_RE = re.compile(r"```.*?```", re.S)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_TEXTBF_RE = re.compile(r"\\textbf\{([^}]*)\}")
_TEXTIT_RE = re.compile(r"\\textit\{([^}]*)\}")
# 首字母大写短语（≥2 词）+ 全大写缩写，如 "Border Gateway Protocol (BGP)"
_ABBREV_PHRASE_RE = re.compile(
    r"\b([A-Z][A-Za-z0-9']*(?:[\s\-]+[A-Za-z][A-Za-z0-9']*){1,5})"
    r"\s*\(\s*([A-Z][A-Z0-9]{1,5})\s*\)")


# ---------------------------------------------------------------------------
# 通用小工具
# ---------------------------------------------------------------------------


def _collapse(text: str) -> str:
    """折叠所有空白为单空格并去首尾。"""
    return " ".join(text.split())


def _strip_frontmatter(text: str) -> str:
    """剥 Jekyll frontmatter（首个 ---...--- 块）；非 frontmatter 开头原样返回。"""
    if text.startswith("---"):
        match = _FRONTMATTER_RE.match(text)
        if match:
            return text[match.end():]
    return text


def _run_git(args: list[str], cwd=None) -> str:
    """执行 git 子命令（check=True），失败抛含 stderr 的 RuntimeError。"""
    try:
        proc = subprocess.run(
            ["git", *args], cwd=cwd, capture_output=True,
            text=True, encoding="utf-8", errors="replace", check=True)
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or exc.stdout or "").strip()
        raise RuntimeError(f"git {' '.join(args)} 失败: {detail}") from exc
    except FileNotFoundError as exc:
        raise RuntimeError("git 命令不可用（PATH 中无 git）") from exc
    return proc.stdout.strip()


def _rmtree_git_worktree(path: Path) -> None:
    """删除 git 工作区目录；.git 对象文件只读（Windows 需解除只读后重试）。"""

    def _onexc(func, file_path, exc):
        try:
            os.chmod(file_path, stat.S_IWRITE)
            func(file_path)
        except OSError:
            raise  # 解除只读仍失败：真实错误向上抛

    shutil.rmtree(path, onexc=_onexc)


# ---------------------------------------------------------------------------
# glossary.md HTML 表格解析与条目归一化（Tier A）
# ---------------------------------------------------------------------------


def _parse_glossary_rows(html_text: str) -> list[tuple[str, str]]:
    """按 HTML <tr>/<td> 解析术语表（禁止 md 表格解析器，§7.5）。

    遍历 <tbody> 内 <tr>；无 <tbody> 的退化表格直取 <tr> 并跳过 <thead> 内的行。
    每行第一个 <td>=术语、第二个 <td>=定义，get_text 后折叠空白；
    <td> 不足两个的行跳过。
    """
    soup = BeautifulSoup(html_text, "html.parser")
    rows: list[tuple[str, str]] = []
    for table in soup.find_all("table"):
        bodies = table.find_all("tbody")
        if bodies:
            trs = [tr for tbody in bodies for tr in tbody.find_all("tr")]
        else:
            trs = [tr for tr in table.find_all("tr")
                   if tr.find_parent("thead") is None]
        for tr in trs:
            tds = tr.find_all("td")
            if len(tds) < 2:
                continue
            term_text = _collapse(tds[0].get_text(" ", strip=True))
            definition_text = _collapse(tds[1].get_text(" ", strip=True))
            if term_text:
                rows.append((term_text, definition_text))
    return rows


def _judge_parentheses(segment: str) -> tuple[str, str | None, bool]:
    """规则 3：括号判定。返回 (term, alias 或 None, 是否缩写)。

    - 括号内是全大写 2-6 字符 → 缩写：term=缩写，alias=括号前部分；
    - 括号前是全大写缩写且括号内是多词短语 → 展开：term=缩写，alias=括号内；
    - 非缩写义项（如 Port (Logical)）→ 整段原样保留为 term。
    """
    match = _PAREN_SPLIT_RE.match(segment)
    if not match:
        return segment, None, False
    before = match.group(1).strip()
    inside = match.group(2).strip()
    if not before:
        return segment, None, False
    if _BARE_ABBREV_RE.match(inside):
        return inside, before, True
    if _BARE_ABBREV_RE.match(before) and len(inside.split()) >= 2:
        return before, inside, True
    return segment, None, False


def _expansion_from_definition(definition: str) -> str | None:
    """规则 4：从定义首段抽取缩写全称（尽力而为启发式）。

    - "Short for X." → X；
    - 或首个 [. , :] 之前若是大写多词短语（2-6 词）→ 取之。
    """
    text = _collapse(definition)
    if not text:
        return None
    head = re.split(r"[.,:]", text, maxsplit=1)[0].strip()
    match = _SHORT_FOR_RE.match(head)
    if match:
        return match.group(1).strip()
    words = head.split()
    if 2 <= len(words) <= 6 and all(
            w[:1].isalpha() and w[:1].isupper() for w in words):
        return head
    return None


def _normalize_glossary_row(term_text: str, definition: str) -> Term | None:
    """规则 1-5：单个 (术语, 定义) → 一个 Term（Tier A，source=glossary.md）。"""
    # 规则 1：剥 (see …)
    base = _collapse(_SEE_PAREN_RE.sub(" ", term_text))
    if not base:
        return None
    # 规则 2：斜杠拆变体（各段去空白）
    segments = [seg.strip() for seg in base.split("/") if seg.strip()]
    if not segments:
        return None
    # 规则 3：逐段括号判定
    processed = [_judge_parentheses(seg) for seg in segments]
    type_ = "term"
    aliases: list[str] = []
    if len(processed) == 1:
        term_final, seg_alias, is_abbrev = processed[0]
        if seg_alias:
            aliases.append(seg_alias)
        if is_abbrev:
            type_ = "acronym"
    else:
        abbrev_hits = [(idx, proc) for idx, proc in enumerate(processed) if proc[2]]
        if abbrev_hits:
            # 有缩写段：首个缩写段为主 term，其余段并入 aliases（歧义可接受，M8 人审过滤）
            first_idx, (term_final, seg_alias, _) = abbrev_hits[0]
            if seg_alias:
                aliases.append(seg_alias)
            for idx, (other_term, other_alias, _) in enumerate(processed):
                if idx == first_idx:
                    continue
                aliases.append(other_term)
                if other_alias:
                    aliases.append(other_alias)
            type_ = "acronym"
        else:
            # 无任何缩写段：原始整串保留为 term，各段作为 aliases
            term_final = base
            aliases = list(segments)
    # 规则 4：裸全大写缩写从定义首段取全称
    if _BARE_ABBREV_RE.match(term_final):
        expansion = _expansion_from_definition(definition)
        if expansion:
            aliases.append(expansion)
            type_ = "acronym"
    # 规则 5：组装（Tier A）；aliases 按 casefold 去重、去掉与 term 重合者
    deduped: list[str] = []
    seen = {term_final.casefold()}
    for alias in aliases:
        alias = alias.strip()
        if not alias:
            continue
        key = alias.casefold()
        if key in seen:
            continue
        seen.add(key)
        deduped.append(alias)
    return Term(term=term_final, aliases=deduped, type=type_, source="glossary.md",
                tier="A", definition=_collapse(definition), zh="", policy="")


# ---------------------------------------------------------------------------
# 章节扫描（Tier B）
# ---------------------------------------------------------------------------


def _plain_inline_text(inline_token) -> str:
    """标题行纯文本（仅取 text 子节点，跳过代码/标记）。"""
    parts = []
    for child in inline_token.children or []:
        if child.type == "text":
            parts.append(child.content)
        elif child.type in ("softbreak", "hardbreak"):
            parts.append(" ")
    return "".join(parts)


def _collect_emphasis(children) -> tuple[list[str], list[str]]:
    """收集一个 inline 令牌内的加粗与链接文本（跨节点拼接，软换行计空格）。"""
    strong_buf: list[str] = []
    link_buf: list[str] = []
    strong_parts: list[str] = []
    link_parts: list[str] = []
    strong_active = link_active = False
    for child in children or []:
        kind = child.type
        if kind == "strong_open":
            strong_active = True
            strong_buf = []
        elif kind == "strong_close":
            if strong_active:
                strong_parts.append("".join(strong_buf))
            strong_active = False
        elif kind == "link_open":
            link_active = True
            link_buf = []
        elif kind == "link_close":
            if link_active:
                link_parts.append("".join(link_buf))
            link_active = False
        elif kind == "text":
            if strong_active:
                strong_buf.append(child.content)
            if link_active:
                link_buf.append(child.content)
        elif kind in ("softbreak", "hardbreak"):
            if strong_active:
                strong_buf.append(" ")
            if link_active:
                link_buf.append(" ")
    strongs = [_collapse(s) for s in strong_parts if _collapse(s)]
    links = [_collapse(s) for s in link_parts if _collapse(s)]
    return strongs, links


def _extract_md_fragments(text: str) -> tuple[list[str], list[str], list[str]]:
    """markdown-it-py 提取 ##/### 标题文本、加粗文本、链接文本。"""
    tokens = _MD.parse(text)
    headings: list[str] = []
    strongs: list[str] = []
    links: list[str] = []
    for idx, tok in enumerate(tokens):
        if (tok.type == "heading_open" and tok.tag in ("h2", "h3")
                and idx + 1 < len(tokens) and tokens[idx + 1].type == "inline"):
            heading_text = _collapse(_plain_inline_text(tokens[idx + 1]))
            if heading_text:
                headings.append(heading_text)
        elif tok.type == "inline":
            prev = tokens[idx - 1] if idx > 0 else None
            if prev is not None and prev.type == "heading_open":
                continue  # 标题行已处理，其内强调不计入正文
            strongs_here, links_here = _collect_emphasis(tok.children)
            strongs.extend(strongs_here)
            links.extend(links_here)
    return headings, strongs, links


def _iter_chapter_files(textbook: Path, rules: dict) -> list[tuple[str, str]]:
    """遍历各章节目录的 .md（相对路径, 文本），路径任一层命中排除目录即跳过。"""
    exclude_dirs = set(rules.get("exclude_dirs") or [])
    files: list[tuple[str, str]] = []
    for chapter in rules.get("chapter_dirs") or []:
        chapter_root = textbook / chapter
        if not chapter_root.is_dir():
            print(f"警告: 章节目录缺失，跳过: {chapter_root}")
            continue
        for md_path in sorted(chapter_root.rglob("*.md")):
            relative = md_path.relative_to(textbook)
            if any(parent.name in exclude_dirs for parent in relative.parents):
                continue
            files.append((relative.as_posix(),
                          md_path.read_text(encoding="utf-8")))
    return files


# ---------------------------------------------------------------------------
# 插件本体
# ---------------------------------------------------------------------------


class Plugin(CoursePlugin):
    """CS168 教材插件：物料获取 + glossary/章节挖掘（§7.5 全部事实）。"""

    course_id = "cs168"
    source_repo = "berkeley-cs168/textbook"
    repo_url = "https://github.com/berkeley-cs168/textbook.git"

    def __init__(self):
        with _RULES_PATH.open("r", encoding="utf-8") as f:
            self.rules = yaml.safe_load(f) or {}

    # -- fetch ----------------------------------------------------------------

    def fetch(self, dest, force: bool = False) -> str:
        """clone --depth 1 <repo_url> 到 dest/textbook，返回 clone 时 HEAD hash。

        - dest/textbook 已是 git 仓库且非 force → 直接返回当前 HEAD（幂等）；
        - force → 删除现有 textbook 后重新 clone（刷新 pin）；
        - 克隆失败抛 RuntimeError（含 git stderr）。
        """
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        textbook = dest / "textbook"
        if force and textbook.exists():
            _rmtree_git_worktree(textbook)
        if (textbook / ".git").is_dir():
            return _run_git(["rev-parse", "HEAD"], cwd=textbook)
        _run_git(["clone", "--depth", "1", self.repo_url, str(textbook)])
        return _run_git(["rev-parse", "HEAD"], cwd=textbook)

    # -- extract --------------------------------------------------------------

    def extract(self, materials_dir) -> list[Term]:
        """glossary（Tier A）+ 章节扫描（Tier B）→ 去重合并后的 list[Term]。"""
        materials_dir = Path(materials_dir)
        textbook = materials_dir / "textbook"
        if not textbook.is_dir():
            raise FileNotFoundError(
                f"未找到教材目录 {textbook}，请先运行 build --step fetch（或人工放置物料）")
        terms: list[Term] = []
        glossary_path = textbook / self.rules.get("glossary_file", "glossary.md")
        if glossary_path.is_file():
            terms.extend(self._glossary_terms(glossary_path))
        else:
            print(f"警告: 教材仓库缺少 {glossary_path.name}，跳过 glossary 来源（仅章节扫描）")
        terms.extend(self._chapter_terms(textbook))
        return self._merge_terms(terms)

    # -- Tier A：glossary.md ---------------------------------------------------

    def _glossary_terms(self, glossary_path: Path) -> list[Term]:
        text = _strip_frontmatter(glossary_path.read_text(encoding="utf-8"))
        terms = []
        for term_text, definition in _parse_glossary_rows(text):
            term = _normalize_glossary_row(term_text, definition)
            if term is not None:
                terms.append(term)
        return terms

    # -- Tier B：章节目录 -------------------------------------------------------

    def _chapter_terms(self, textbook: Path) -> list[Term]:
        threshold = int(self.rules.get("frequency_threshold", 2))
        candidates: dict[str, dict] = {}

        def register(term: str, kind: str, relpath: str, alias: str | None = None):
            text = term.strip()
            if not text or not any(ch.isalnum() for ch in text):
                return  # 空串/纯符号不入池
            entry = candidates.setdefault(
                text.casefold(),
                {"term": text, "kinds": set(), "aliases": [], "files": set(),
                 "first": relpath})
            entry["kinds"].add(kind)
            entry["files"].add(relpath)
            if alias:
                alias_key = alias.casefold()
                if alias_key not in {entry["term"].casefold(),
                                     *(a.casefold() for a in entry["aliases"])}:
                    entry["aliases"].append(alias)

        for relpath, raw in _iter_chapter_files(textbook, self.rules):
            text = _strip_frontmatter(raw)
            text = _FENCE_RE.sub(" ", text)      # 围栏代码块
            text = _INLINE_CODE_RE.sub(" ", text)  # 行内代码
            headings, strongs, links = _extract_md_fragments(text)
            latex_hits = _TEXTBF_RE.findall(text) + _TEXTIT_RE.findall(text)
            latex_clean = _TEXTIT_RE.sub(r"\1", _TEXTBF_RE.sub(r"\1", text))
            for fragment in headings:
                register(fragment, "heading", relpath)
            for fragment in strongs + links + latex_hits:
                register(fragment, "emphasis", relpath)
            for phrase, abbrev in _ABBREV_PHRASE_RE.findall(latex_clean):
                phrase = _LEADING_THE_RE.sub("", _collapse(phrase))
                register(abbrev, "abbrev", relpath, alias=phrase)

        terms: list[Term] = []
        for entry in candidates.values():
            always = entry["kinds"] & {"heading", "abbrev"}
            if not always and len(entry["files"]) < threshold:
                continue  # 纯强调来源且未达频率阈值
            terms.append(Term(
                term=entry["term"],
                aliases=list(entry["aliases"]),
                type="acronym" if "abbrev" in entry["kinds"] else "term",
                source=entry["first"],
                tier="B",
                definition="",
                zh="",
                policy=""))
        return terms

    # -- A/B 合并 --------------------------------------------------------------

    @staticmethod
    def _merge_terms(terms: list[Term]) -> list[Term]:
        """按 casefold(term) 去重合并 aliases；A 在前，代表字段以先到者为准。"""
        merged: dict[str, Term] = {}
        order: list[str] = []
        for term in terms:
            key = term.term.casefold()
            existing = merged.get(key)
            if existing is None:
                merged[key] = term
                order.append(key)
                continue
            seen = {existing.term.casefold()}
            seen.update(alias.casefold() for alias in existing.aliases)
            for alias in term.aliases:
                alias_key = alias.casefold()
                if alias_key not in seen:
                    existing.aliases.append(alias)
                    seen.add(alias_key)
        return [merged[key] for key in order]
