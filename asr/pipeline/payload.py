"""prompt 预算 guard（Part 0，M10a 膨胀回归防线）。

M10a 实证（§13）：候选枚举使边界类 prompt 膨胀至 10512 字符，顶穿
num_ctx 窗口后指令被截断、模型退化为无界索引回声，耗费一整轮修正。
本模块提供无 tokenizer 依赖的保守 token 估算与预算断言，供回归测试与
M11/M12 块预算复用；不引入任何新依赖。

估算口径（保守：估算 >= 真实）：
- CJK 字符（含中文标点/全角形式）按 1.0 token/字——Qwen 实测约
  1.0-1.2 字/token，取偏大的一侧；
- 其余字符按 2.3 字符/token——M10b 边界类 compact prompt 实测
  3348 字符 / prompt_eval_count 1805，其中 CJK 633、其余 2715 字符，
  其余段真实密度 = 2715 / (1805-633) ≈ 2.31 字符/token，取 2.3。

校准锚：同一形态 prompt（3428 字符，CJK 633 + 其余 2795）估算 1849
vs 真实参照 1805（+2.4%，保守成立）。
"""

# 保守估算常数（R9 精神：常数入代码须有实测依据并在 docstring 记录；
# 预算阈值本身在 config llm.max_prompt_tokens）
ASCII_CHARS_PER_TOKEN = 2.3
CJK_TOKENS_PER_CHAR = 1.0
# 2.3 的精确分数表示（23/10），ceil(other / 2.3) == ceil(other*10 / 23)，
# 全程整数运算避免浮点误差（如 230/2.3 在 IEEE754 下 > 100 导致多估 1）
_ASCII_NUM = 23
_ASCII_DEN = 10


def _is_cjk(ch: str) -> bool:
    """CJK 统一表意 + 中文标点 + 全角形式（后者与汉字同样约 1 token/字）。"""
    return (
        "\u4e00" <= ch <= "\u9fff"      # CJK 统一表意
        or "\u3000" <= ch <= "\u303f"   # CJK 标点
        or "\uff00" <= ch <= "\uffef"   # 全角形式
    )


def estimate_tokens(text: str) -> int:
    """保守估算 text 的 token 数（向上取整，估算 >= 真实）。"""
    cjk = sum(1 for ch in text if _is_cjk(ch))
    other = len(text) - cjk
    return cjk + (other * _ASCII_DEN + _ASCII_NUM - 1) // _ASCII_NUM


def assert_budget(text: str, max_tokens: int, label: str = "prompt") -> int:
    """text 估算 token 超过 max_tokens 抛 ValueError；返回估算值供审计。

    label 用于错误信息定位（如 "boundary prompt" / "translate block 3"）。
    """
    est = estimate_tokens(text)
    if est > int(max_tokens):
        raise ValueError(
            f"{label} 超出 prompt 预算: 估算 {est} token > 上限 {int(max_tokens)}"
            f"（{len(text)} 字符；M10a 膨胀回归防线，§13）")
    return est
