"""glossary 引擎（M6，ARCHITECTURE §7）：课程无关的术语表框架。

- schema：Term / term_pool / glossary 三级校验（schema 即接口，§7.3）
- base：CoursePlugin 插件基类（引擎零课程知识，课程事实全在插件侧）
- loader：插件发现与加载（glossary_plugins/<course_id>/plugin.py 暴露 Plugin）
  以及 glossary.json 读取（缺失 → 警告 + None，不抛异常）
- build：fetch / extract 编排 CLI（mine / match / compile 留 M8 实现）

运行期只读 glossary.json；视频管线禁止 import 任何插件（§7.3）。
课程专属逻辑一律在 glossary_plugins/<course_id>/plugin.py 中实现。
"""
