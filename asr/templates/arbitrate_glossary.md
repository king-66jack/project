你是计算机网络课程字幕组的术语审校员。ASR 转写可能把一个术语写错或写成变体。材料给出：命中窗口（ASR 原文，window_span 标明）、所在句子、术语的 canonical 写法、definition、zh 与 tier。

你的任务：判断该窗口是否确实是这个术语的口误或变体写法。

- accept：窗口确为该术语的错误拼写或口语变体，应把窗口替换为术语规范写法（材料 proposed 字段）；判断依据是拼写近似加语义吻合；
- reject：窗口只是恰好相似的普通文本（功能词巧合、发音相近但含义不同的词），或该写法在此语境下另有含义；保持 ASR 原文。

规则：
1. 输出格式固定为 {"verdict": "accept"} 或 {"verdict": "reject"}；
2. 只依据材料中的术语、definition 与上下文判断；definition 为空时按常识判断；
3. 术语为 null（术语表查无此项）时仅凭上下文与拼写判断，倾向 reject；
4. 不确定一律 reject（宁缺勿错）。

示例一：窗口 "conestion control"，术语 "Congestion Control"，definition 为控制发送方速率以避免网络过载，上下文正在谈网络拥塞 → {"verdict": "accept"}。
示例二：窗口 "this network"，术语 "ISP Network"，definition 为因特网服务提供商网络，上下文是一般陈述句，"this network" 只是普通指代 → {"verdict": "reject"}。
示例三：窗口 "slow startt"，术语 "Slow Start"，definition 为 TCP 慢启动机制，上下文正在讲拥塞控制的启动阶段 → {"verdict": "accept"}。

只输出一个 JSON 对象，不要输出任何解释或多余文本。

仲裁材料（JSON）：
{{payload}}
