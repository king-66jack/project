"""glossary 数据校验（M6，ARCHITECTURE §7.1）。

- validate_term / validate_term_pool / validate_glossary 三级校验，
  逐条复用 pipeline.schema.Term 的字段契约与报错格式。
- 生命周期分层：term_pool 为中间态，policy/zh 允许空串（M8 填充）；
  glossary.json 为运行期产物，zh 必须非空、policy 必须 ∈ keep|translate。
- 校验器风格：合法输入静默通过（返回 None），非法输入抛 ValueError，
  错误信息含字段名、层级下标与实际值。
"""

from pipeline.schema import TERM_POLICIES, Term


def validate_term(term: dict) -> None:
    """校验单条术语 dict（对齐 pipeline.schema.Term，§7.1）。

    非法输入抛 ValueError；字段缺失、未知字段、tier/policy 非法均由
    Term.from_dict 统一报错（信息含字段名与实际值）。
    """
    Term.from_dict(term)


def validate_term_pool(pool: dict) -> None:
    """校验 term_pool.json 顶层结构：course / source_repo / source_commit / terms。

    - course：非空 str；source_repo / source_commit：str（manual 插件允许空 repo）；
    - terms：list，逐项走 validate_term，报错附下标便于定位。
    """
    if not isinstance(pool, dict):
        raise ValueError(f"term_pool: 输入必须是 dict，实际为 {type(pool).__name__}")

    for key in ("course", "source_repo", "source_commit"):
        if key not in pool:
            raise ValueError(f"term_pool: 缺少必填字段 '{key}'")

    course = pool["course"]
    if not isinstance(course, str) or not course.strip():
        raise ValueError(f"term_pool.course 必须是非空 str，实际为 {course!r}")
    for key in ("source_repo", "source_commit"):
        value = pool[key]
        if not isinstance(value, str):
            raise ValueError(f"term_pool.{key} 必须是 str，实际为 {value!r}")

    terms = pool.get("terms")
    if not isinstance(terms, list):
        raise ValueError(f"term_pool.terms 必须是 list，实际为 {type(terms).__name__}")

    for index, term in enumerate(terms):
        try:
            validate_term(term)
        except ValueError as exc:
            raise ValueError(f"term_pool.terms[{index}]: {exc}") from exc


def validate_glossary(glossary: dict) -> None:
    """校验 glossary.json（编译产物，翻译期消费，§7.1）：terms[] 逐项合法。

    glossary 是翻译术语表，因此除 Term 契约外额外要求：
    zh 非空（命中术语必须使用 zh）且 policy ∈ keep|translate（§7.1）。
    """
    if not isinstance(glossary, dict):
        raise ValueError(f"glossary: 输入必须是 dict，实际为 {type(glossary).__name__}")

    terms = glossary.get("terms")
    if not isinstance(terms, list):
        raise ValueError(f"glossary.terms 必须是 list，实际为 {type(terms).__name__}")

    for index, term in enumerate(terms):
        try:
            validate_term(term)
            zh = term.get("zh")
            if not isinstance(zh, str) or not zh.strip():
                raise ValueError(f"zh 必须是非空 str，实际为 {zh!r}")
            policy = term.get("policy")
            if policy not in TERM_POLICIES:
                raise ValueError(
                    f"policy 必须是 {list(TERM_POLICIES)} 之一，实际为 {policy!r}")
        except ValueError as exc:
            raise ValueError(f"glossary.terms[{index}]: {exc}") from exc
