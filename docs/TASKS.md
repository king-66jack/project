# 任务列表

> 冻结 2026-11-28，Lead 批准。状态：TODO / IN_PROGRESS / DONE / BLOCKED。详细契约见对应任务卡。

## 总览

| ID | 标题 | 负责 | 状态 | 依赖 | 并行组 |
|---|---|---|---|---|---|
| T-001 | 30 秒真实链路 smoke | verify | DONE | 无 | 历史 |
| T-002 | 路径与文档契约 | architect | DONE | 无 | 历史 |
| T-010 | Stage1 语义切分与缩短 | pipeline | TODO | 无 | G0，最先 |
| T-008 | TTS 入槽质量与 VAD/TTS 卸载 | pipeline | TODO | T-010 | G0→G1 串行桥 |
| T-009 | 参数收口与 Ollama 生命周期 | pipeline | TODO | 无 | G0，与 T-006 并行 |
| T-006 | 一键安装与启动 | backend | TODO | 无 | G0，与 T-009 并行 |
| T-011 | Render 双语烧录与媒体校验 | pipeline | TODO | T-008 | G1 |
| T-004 | 统一 Pipeline Runner | backend | TODO | T-011 | G1 |
| T-003 | Web API 与任务状态 | backend | TODO | T-004 | G2，与 T-005 并行 |
| T-005 | 前端操作界面 | frontend | TODO | T-004；按冻结 API 契约开发 | G2，与 T-003 并行 |
| T-007 | 新 Runner 验收与真实回归 | verify | TODO | T-003、T-005、T-006、T-009 | G3 |

## 调度契约

- 主链：**T-010 → T-008 → T-011 → T-004**，随后进入 **G2：T-003 ∥ T-005**，最后 **G3：T-007**。
- **G0**：T-010 最先；T-009/T-006 为可并行工作流。T-008 必须等待 T-010。
- **G1**：T-011 → T-004；**G2**：T-003 与 T-005 并行，T-005 不等待 T-003 实现完成；**G3**：T-007 汇总真实回归。
- `pipeline/` 同目录卡（T-010、T-008、T-009、T-011）即使属于逻辑并行组，也由调度串行派发，避免写冲突。
- 所有实现卡的新增/修改验收测试由 verify 在 `tests/` 补；实现 agent 禁止写 `tests/`。verify 的测试落地依赖对应实现卡完成。
- T-007 必须使用新 Runner 生成真实产物，禁止复用旧手工产物。

## 历史卡

### T-001 30 秒真实链路 smoke

- 状态：DONE
- 验收：从已有视频截取 30 秒，完成 ASR→翻译→TTS→FFmpeg 合成，检查音视频时长与非静音音频。
- 证据：`workspace/smoke30/output/smoke30_dubbed.mp4`；详见 `docs/tasks/T-001-smoke30.md`。

### T-002 路径与文档契约

- 状态：DONE
- 验收：代码、测试、环境、模型、音色迁移到约定目录；建立 MAP/SPEC/DESIGN/TASKS/ISSUES 渐进式文档。

## 当前卡验收摘要

### T-010 Stage1 语义切分与缩短
修复 I-04～I-07：保留标点、prompt 防吞句、读取 survey；缩短保术语/数字/限定条件。详见任务卡。

### T-008 TTS 入槽质量与 VAD/TTS 卸载
收敛唯一生产 TTS 入口，落实 C/A/B、真 B≤1.1、峰值 0.7、retimed 一致和 VAD/TTS 卸载。详见任务卡。

### T-009 参数收口与 Ollama 生命周期
负责所属范围数值配置与 `keep_alive=0`；不得修改 `pipeline/config.yaml:38-46`。详见任务卡。

### T-006 一键安装与启动
一行命令覆盖双 venv、前端依赖安装与启动、TTS 锁文件、模型/Ollama 检查；FFmpeg 只检查。脚本只落 `server/`。

### T-011 Render 双语烧录与媒体校验
包含 `pipeline/config.yaml:38-46` 烧录修正，直接烧录英上中下，落实编码、静音补足、三时长和抽帧验收。

### T-004 统一 Pipeline Runner
内存 FIFO、job.json/events.jsonl、阶段原子幂等、Stage1 超槽回退、SSE 事件源和取消；取消验收含 Windows 进程树终止实测。

### T-003 Web API 与任务状态
按 DESIGN §7 冻结路径与字段实现上传、查询、取消、音色、SSE 和白名单产物文件服务；API 不载模型。

### T-005 前端操作界面
实现上传→音色→SSE→预览→下载及失败/取消，隔离 api/demo client 与命名空间。

### T-007 新 Runner 验收与真实回归
补齐自动化并由新 Runner 真实 smoke；验证三时长、抽帧字幕、质量红线和旧产物隔离。
