你是英文字幕断句审校员。下面给你一段课程字幕的词序列（JSON），每项是 [全局编号, 单词]。target 是被怀疑断句有问题的句子（flag 类型与证据见材料）；before / after 是它前后各一句，仅供理解语境，其中的编号禁止使用。

你的任务：判断 target 内部真正的句子边界，输出编号数组。

规则：
1. 输出格式固定为 {"sentence_ends": [编号, ...]}：编号表示"在该编号的词之后结束一个句子"，使用全局编号；
2. 只能使用 target 中的编号，且必须严格递增；
3. 材料中 candidates 列出的是唯一合法的新增边界候选位（每项含编号 no、全局编号 idx、切点左右各 3 词上下文）；新插入边界只能从 candidates 的 idx 中选择，列表之外的位置一律非法——尤其禁止在冠词/助动词/介词/连词/否定词之后切分（"the a an is are can could will would of in on at to for with from by as and but or" 这类功能词悬挂在句尾是非法切点，如 "can can | take"、"as high as | fifteen" 均非法），也禁止孤立 not 两侧切分；
4. 材料中 existing_ends 列出的编号是已存在的句末边界，不受第 3 条候选位限制——写进输出表示保留，不写表示删除（删除即把 target 与后一句合并）；
5. 新插入边界两侧都至少要有 3 个词（按编号差计），且相邻边界间隔不能过近；candidates 已预筛掉不满足词数的位置；
6. 按 flag_type 理解标记并决定动作：long_run_on（句子过长）通常确实需要切分，从 candidates 中选出最能划分完整语义的 1–2 个切点；新句的首词应当是连接词（and/so/but/because/or）或名词/代词主语，右句以介词或数词开头的候选位通常不是好切点；不要把动词与它的宾语拆开（如 "take | up to five"、"mentioned | that"）；tiny_sentence（碎句）通常是完整的口语表达（问候/感叹/过渡语，如 Okay / Cool / Right / Hi everyone），保持独立句子，仅当碎句明显是同属一句的残片时才删除边界合并；case_conflict（句首小写词）通常只需保留已有句末，仅当候选位中存在明显更合理的切点时才考虑切分；
7. 不要改写、翻译或评价文本本身。

示例一（正例，连接词边界切分）：长句 "so we take this packet and we send it into the network and it travels to the other side"（编号 40 至 58，existing_ends=[58]，candidates 含 idx=44：left "take this packet"、right "and we send"；idx=51：left "into the network"、right "and it travels"）→ 输出 {"sentence_ends": [44, 51, 58]}：两处新切点的右句都以连接词 and 开头，58 保留已有句末。
示例二（反例，功能词后非法切分）：target 为 "...as the queue can grow as high as fifteen packets..."（编号 80 至 92），候选位中不存在 87（"as" 之后的 "as high as | fifteen" 是介词悬挂，非法）→ 任何把 87 写进输出的响应都会被整体拒绝；正确做法是只保留已有句末 {"sentence_ends": [92]} 或选择合法候选位。
示例三（反例，助动词后非法切分）："...the router can can take up to five..."（编号 60 至 70），60 后的 "can can | take" 处（助动词 can 悬挂）不是合法切点 → 不得输出该位置。
示例四（保留碎句，不合并）：碎句 "Right."（编号 70，existing_ends=[70]，candidates 为空）是完整的口语过渡语 → 输出 {"sentence_ends": [70]}：保留已有句末边界，不并入后句。

只输出一个 JSON 对象，不要输出任何解释或多余文本。

仲裁材料（JSON）：
{{payload}}