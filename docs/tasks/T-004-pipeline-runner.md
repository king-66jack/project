# T-004 统一 Pipeline Runner

> 修订冻结 2026-11-28，Lead 批准：音频为主/视频压缩方向。

- **ID**：T-004
- **标题**：统一 Pipeline Runner
- **状态**：DONE
- **负责 agent**：backend
- **并行组**：G1，位于 T-011 之后、G2 之前
- **改动边界**：只写 `server/` 的 Runner、任务存储、事件与进程管理代码；通过子进程调用既有流水线，不改 `pipeline/`、`web/`、`tests/` 或根文件。
- **依赖**：T-011；间接依赖 T-012、T-008、T-010。
- **输入**：`docs/DESIGN.md` §1–§6；`docs/SPEC.md` §4、§6；`pipeline/subtitle_to_audio.py`、`pipeline/stage3_compress.py`；`pipeline/asr/inference.py`。

## 目标

实现单线程 Runner、内存 FIFO 与 `job.json` 权威状态，按阶段序 asr→survey→stage1→tts→compress→render 串行驱动 ASR、Stage0 survey、完整单元自然 TTS、Compress 和 Render，提供原子幂等阶段、进度事件及真实取消。删除 C/A/B 塞槽和超槽回退编排。

## 验收项

1. 命令：`python -m pytest -q tests/server/test_runner_queue.py`。
   - 断言：单 worker/单线程、内存 FIFO；任何时刻最多一个推理子进程；API/Runner 主进程不持有模型；任务状态与事件原子落盘。
2. 命令：`python -m pytest -q tests/server/test_runner_retry.py`。
   - 断言：目录为 `resource/jobs/{id}/{input,work,output,job.json,events.jsonl}`；阶段原子替换、幂等重试，半成品不登记产物，重试不重复已完成阶段。
3. 命令：`python -m pytest -q tests/server/test_runner_pipeline_order.py`。
   - 断言：阶段序为 asr/survey/stage1/tts/compress/render，主链按完整单元自然 TTS → compress → render 执行；TTS 唯一生产调用为 `pipeline/subtitle_to_audio.py`，Compress 调用 `pipeline/stage3_compress.py`，Render 仅烧录/mux；不存在 C/A/B、超槽回退或 `apad` 编排。
4. 命令：`python -m pytest -q tests/server/test_runner_cancel_windows.py`。
   - 断言：**Windows 真实进程树取消实测**，启动含子进程和孙进程的真实任务后取消；`cancel.flag` 落盘，整个进程树被终止且无孤儿进程，最终状态 `cancelled`；不得以 mock 进程代替。
5. 命令：`python -m pytest -q tests/server/test_runner_events.py`。
   - 断言：进度单调、成功 100，失败/取消终态均写最终事件，payload 与任务查询契约同构且结构不变；`stage` 枚举包含 `compress`。

**验收测试由 verify 在 `tests/` 补，依赖本卡实现完成；Windows 实测由 verify 执行，backend 禁止写 `tests/`。**

## 禁止事项

- 禁止数据库、并行推理、API 内载模型或无上限后台线程。
- 禁止调用 `smart_dub.py` 作为生产入口，禁止恢复 C/A/B 塞槽、超槽回退、截断、无上限 stretch 或 `apad`。
- 禁止自动清理永久产物；只有用户自删。
- 禁止用状态轮询替代 SSE 事件输出或改变冻结 payload 结构。
