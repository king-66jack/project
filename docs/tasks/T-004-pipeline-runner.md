# T-004 统一 Pipeline Runner

- **ID**：T-004
- **标题**：统一 Pipeline Runner
- **状态**：TODO
- **负责 agent**：backend
- **并行组**：G1，位于 T-011 之后、G2 之前
- **改动边界**：只写 `server/` 的 Runner、任务存储、事件与进程管理代码；通过子进程调用既有流水线，不改 `pipeline/`、`web/`、`tests/` 或根文件。
- **依赖**：T-011；间接依赖 T-008、T-010。
- **输入**：`docs/DESIGN.md` §1–§5（进程/目录/数据/模型/TTS）；`docs/SPEC.md` §6（质量红线）；`pipeline/asr/inference.py`；`pipeline/subtitle_to_audio.py`。

## 目标

实现单线程 Runner、内存 FIFO 与 `job.json` 权威状态，串行驱动 ASR/TTS 双 venv 子进程和 Render，提供原子幂等阶段、进度事件、超槽回退及真实取消。

## 验收项

1. 命令：`python -m pytest -q tests/server/test_runner_queue.py`。
   - 断言：单 worker/单线程、内存 FIFO；任何时刻最多一个推理子进程；API/Runner 主进程不持有模型；任务状态与事件原子落盘。
2. 命令：`python -m pytest -q tests/server/test_runner_retry.py`。
   - 断言：目录为 `resource/jobs/{id}/{input,work,output,job.json,events.jsonl}`；阶段原子替换、幂等重试，半成品不登记产物，重试不重复已完成阶段。
3. 命令：`python -m pytest -q tests/server/test_runner_over_slot.py`。
   - 断言：TTS 唯一生产调用为 `pipeline/subtitle_to_audio.py`；C/A/B 后超槽由 Runner 调 Stage1 缩短并重合成，最终失败即任务失败；TTS 不改文本。
4. 命令：`python -m pytest -q tests/server/test_runner_cancel_windows.py`。
   - 断言：**Windows 真实进程树取消实测**，启动含子进程和孙进程的真实任务后取消；`cancel.flag` 落盘，整个进程树被终止且无孤儿进程，最终状态 `cancelled`；不得以 mock 进程代替。
5. 命令：`python -m pytest -q tests/server/test_runner_events.py`。
   - 断言：进度单调、成功 100，失败/取消终态均写最终事件，payload 与任务查询契约同构。

**验收测试由 verify 在 `tests/` 补，依赖本卡实现完成；Windows 实测由 verify 执行，backend 禁止写 `tests/`。**

## 禁止事项

- 禁止数据库、并行推理、API 内载模型或无上限后台线程。
- 禁止调用 `smart_dub.py` 作为生产入口，禁止截断/无上限 stretch 解决超槽。
- 禁止自动清理永久产物；只有用户自删。
- 禁止用状态轮询替代 SSE 事件输出。
