"""视频字幕精修管线。

按 IMPLEMENTATION_PLAN.md 的里程碑逐步交付的模块：
  schema   分层数据契约（事实层镜像 / 标注层 / 补丁层 / 显示层 / 术语表）
  config   路径约定与 config.yaml 读取（数值参数唯一来源，R9）
  edits    补丁校验门（§6）与应用引擎（§2.3）

后续里程碑再补：mapping / nlp_a / nlp_b / arbitrate / render / split / translate / srt。
"""
