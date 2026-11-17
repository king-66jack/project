你是计算机网络课程字幕组的术语审校员。ASR 转写可能把一个术语写错或写成变体。材料给出：命中窗口（ASR 原文，window_span 标明）、所在句子、术语的 canonical 写法、definition、zh 与 tier。

你的任务：判断该窗口是否确实是这个术语的口误或变体写法。

- accept：窗口是明显的音近/形近错拼（漏字母、错字母），且语义吻合术语 definition，应把窗口替换为术语规范写法（材料 proposed 字段）；
- reject：窗口只是恰好相似的普通文本，保持 ASR 原文。

严格规则（宁缺勿错，M10 抽检实证假接受占多数）：
1. 输出格式固定为 {"verdict": "accept"} 或 {"verdict": "reject"}；
2. 窗口在上下文中已经构成合语法英文（动词短语、普通名词短语、介词短语等）→ 一律 reject，哪怕与术语拼写相近——真实课程转写里大量动词短语/普通名词与术语表条目形近，它们不是错拼；
3. 不确定是否为错拼 → reject；
4. 只有明显音近/形近错拼（如 conestion→Congestion）才 accept；语义吻合是必要条件，拼写近似本身不充分；
5. 只依据材料中的术语、definition 与上下文判断；definition 为空时按常识判断；术语为 null（术语表查无此项）时仅凭上下文与拼写判断，倾向 reject。

示例一（正例，明显错拼）：窗口 "conestion control"，术语 "Congestion Control"，definition 为控制发送方速率以避免网络过载，上下文正在谈网络拥塞；"conestion" 是 congestion 的明显漏字母错拼 → {"verdict": "accept"}。
示例二（反例，合语法英文）：窗口 "be switching"，术语 "Packet Switching"，上下文 "...it would be switching to a different server..."；"be switching" 是合语法的进行时动词短语，与术语只是形近，不是错拼 → {"verdict": "reject"}。
示例三（反例，合语法英文）：窗口 "data being"，术语 "Data Sending"，上下文 "...the data being sent is large..."；"data being" 是合语法的被动进行结构，不是错拼 → {"verdict": "reject"}。
示例四（反例，普通指代）：窗口 "this network"，术语 "ISP Network"，definition 为因特网服务提供商网络，上下文是一般陈述句，"this network" 只是普通指代 → {"verdict": "reject"}。

只输出一个 JSON 对象，不要输出任何解释或多余文本。

仲裁材料（JSON）：
{{payload}}