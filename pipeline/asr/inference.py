import subprocess
from pathlib import Path
import json
import os
import sys
import torch
from transformers import AutoProcessor, AutoModelForMultimodalLM, AutoModelForTokenClassification
from silero_vad import get_speech_timestamps, load_silero_vad
import soundfile as sf
import re

# M5/M10：文本精修与切分阶段（3.1/3.2/3.3/3.5 纯 CPU；3.4 LLM 仲裁走 Ollama；§5 插入点）
from pipeline import arbitrate, mapping, nlp_a, nlp_b, split, translate
from pipeline.config import load_config

# 代码目录：<project>/pipeline/asr/inference.py
# 模型目录：STUDYHACK_MODELS_DIR（安装态由 sidecar/Runner 注入）否则 <project>/models
# 运行数据：<project>/resource
SCRIPT_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = SCRIPT_DIR.parent.parent
MODELS_DIR_ENV = "STUDYHACK_MODELS_DIR"


def _models_root(default_root: Path) -> Path:
    """T-036 冻结契约 2：env 非空即唯一权威，绝不再猜测回退 repo/models。"""
    raw = (os.environ.get(MODELS_DIR_ENV) or "").strip()
    if raw:
        return Path(raw).expanduser()
    return default_root


MODELS_DIR = _models_root(PROJECT_ROOT / "models")
ALIGNER_MODEL_DIR = MODELS_DIR / "Qwen3-ForcedAligner-0.6B-hf"
ASR_MODEL_DIR = MODELS_DIR / "Qwen3-ASR-1.7B-hf"

RESOURCE_DIR = PROJECT_ROOT / "resource"
VIDEO_DIR = RESOURCE_DIR / "video"
AUDIO_DIR = RESOURCE_DIR / "audio"
SPLIT_DIR = RESOURCE_DIR / "split"
TRANSCRIPT_DIR = RESOURCE_DIR / "transcript"
ALIGNMENT_DIR = RESOURCE_DIR / "alignment"
SUBTITLE_DIR = RESOURCE_DIR / "subtitle"

# 顶层阶段配置：Stage0 VAD 参数（F-05/I-10）的读取位置。
STAGE_CONFIG_PATH = PROJECT_ROOT / "pipeline" / "config.yaml"

# VAD 段参数键（F-05/I-10）：唯一来源 config.yaml stage0_vad。
# 阈值、最短语音、静音合并、padding、分块时长与采样率一律从配置读取，
# 代码内不得重复硬编码（T-008 VAD 段）。
_VAD_KEYS = (
    "device",
    "dtype",
    "threshold",
    "min_speech_duration_ms",
    "min_silence_duration_ms",
    "speech_pad_ms",
    "chunk_target_seconds",
    "chunk_max_seconds",
    "chunk_min_seconds",
    "sample_rate",
)


def _stage_config() -> dict:
    """读取顶层阶段配置 pipeline/config.yaml。"""
    import yaml

    try:
        with STAGE_CONFIG_PATH.open("r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except FileNotFoundError as exc:
        raise ValueError(f"缺少阶段配置 {STAGE_CONFIG_PATH}（F-05）") from exc
    if data is None:
        raise ValueError(f"阶段配置为空: {STAGE_CONFIG_PATH}（F-05）")
    if not isinstance(data, dict):
        raise ValueError(f"阶段配置顶层必须是映射: {STAGE_CONFIG_PATH}")
    return data


def _vad_params() -> dict:
    """VAD 参数：唯一来源 pipeline/config.yaml 的 stage0_vad 段（F-05/I-10）。

    缺文件 / 缺段 / 缺键一律抛 ValueError，不回落代码内硬编码默认值。
    """
    section = _stage_config().get("stage0_vad")
    if not isinstance(section, dict):
        raise ValueError(
            "pipeline/config.yaml 缺少 stage0_vad 段（F-05：数值参数必须来自 config）")
    missing = [key for key in _VAD_KEYS if key not in section]
    if missing:
        raise ValueError(f"config stage0_vad 缺键: {missing}（F-05）")
    return section


def _resolve_vad_device(name) -> str:
    """显式解析 VAD 设备：auto -> CUDA 可用则 cuda，否则 cpu（F-05）。"""
    value = str(name).strip().lower()
    if value == "auto":
        return "cuda" if torch.cuda.is_available() else "cpu"
    if value == "cuda" and not torch.cuda.is_available():
        raise ValueError("config stage0_vad.device=cuda 但当前环境无可用 CUDA")
    if value in ("cpu", "cuda"):
        return value
    raise ValueError(f"config stage0_vad.device 非法: {name!r}（仅 auto/cpu/cuda）")


def _resolve_vad_dtype(name) -> torch.dtype:
    """显式解析 VAD dtype；Silero VAD 权重为 float32，仅支持 float32。"""
    value = str(name).strip().lower()
    if value in ("float32", "fp32", "torch.float32"):
        return torch.float32
    raise ValueError(
        f"config stage0_vad.dtype 非法: {name!r}（Silero VAD 仅支持 float32）")


def release_vad_cache() -> None:
    """显式清理 VAD 用完后的适用缓存（DESIGN §4 / I-08）。

    调用方需先解除模型引用；本函数只做 gc + CUDA 缓存回收，
    正常/异常路径都必须在退出 VAD 段前执行。
    """
    import gc

    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def detect_speech_intervals(
    audio: torch.Tensor,
    vad_model,
    sample_rate: int | None = None,
) -> list[dict]:
    """Silero VAD 检测语音区间，返回采样点索引 [{start, end}]（严格递增）。

    参数与 `get_chunk_boundaries` 共用 config stage0_vad（F-05/I-10）。
    同一段音频只跑一次 VAD：切分与区间落盘共用本函数的返回值。
    """
    params = _vad_params()
    if sample_rate is None:
        sample_rate = int(params["sample_rate"])
    return get_speech_timestamps(
        audio,
        vad_model,
        sampling_rate=sample_rate,
        threshold=float(params["threshold"]),
        min_speech_duration_ms=int(params["min_speech_duration_ms"]),
        min_silence_duration_ms=int(params["min_silence_duration_ms"]),
        speech_pad_ms=int(params["speech_pad_ms"]),
        return_seconds=False,
    )


def _spans_from_samples(spans: list[dict], sample_rate: int) -> list[dict]:
    """采样点区间 -> 秒区间（合并重叠/相邻，时间向上取整到毫秒）。"""
    ordered = sorted(
        ({"start": int(s["start"]), "end": int(s["end"])}
         for s in spans if int(s["end"]) > int(s["start"])),
        key=lambda s: s["start"])
    merged = []
    for span in ordered:
        if merged and span["start"] <= merged[-1]["end"]:
            merged[-1]["end"] = max(merged[-1]["end"], span["end"])
        else:
            merged.append(dict(span))
    return [
        {"start": round(s["start"] / sample_rate, 3), "end": round(s["end"] / sample_rate, 3)}
        for s in merged
    ]


def silence_intervals(speech: list[dict], duration_seconds: float) -> list[dict]:
    """由语音区间导出非语音区间（[0, duration] 内补集），供 Compress 判纯空白。"""
    silence = []
    cursor = 0.0
    for span in speech:
        if span["start"] > cursor + 1e-6:
            silence.append({"start": round(cursor, 3), "end": round(span["start"], 3)})
        cursor = max(cursor, span["end"])
    duration_seconds = round(float(duration_seconds), 3)
    if duration_seconds > cursor + 1e-6:
        silence.append({"start": round(cursor, 3), "end": duration_seconds})
    return silence


def build_vad_intervals(
    speech_samples: list[dict],
    total_samples: int,
    sample_rate: int,
    audio_path: Path | None = None,
) -> dict:
    """源侧 VAD 区间载荷（T-008 落盘，T-012 Compress 消费）。"""
    duration = total_samples / sample_rate if sample_rate else 0.0
    speech = _spans_from_samples(speech_samples, sample_rate)
    return {
        "schema_version": 1,
        "method": "silero_vad",
        "audio": str(audio_path) if audio_path is not None else None,
        "sample_rate": sample_rate,
        "duration_seconds": round(duration, 3),
        "speech": speech,
        "silence": silence_intervals(speech, duration),
    }


def write_vad_intervals(path: Path, payload: dict) -> None:
    """原子落盘 VAD 区间 JSON（同目录临时文件 -> 替换）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


def get_chunk_boundaries(
    audio: torch.Tensor,
    vad_model,
    target_seconds: int | None = None,
    max_seconds: int | None = None,
    sample_rate: int | None = None,
    speech: list[dict] | None = None,
) -> list[int]:
    """用 Silero VAD 检测语音区间，规划 WAV 的切分边界（采样点索引）。

    切分策略：
        1. 相邻两段语音之间的静音，取中点作为候选切点；
        2. 每个块目标长度 target_seconds，但绝不超过 max_seconds；
        3. 在 [当前块起点 + 60 秒, 当前块起点 + max_seconds] 范围内，
           挑最接近“目标切点”的静音中点；
        4. 范围内没有静音中点时，退化为在目标位置硬切，并打印警告；
        5. 最后一块的结束位置固定为音频总长度。

    参数：
        audio:          单声道波形，shape (N,)，dtype 任意（VAD 内部会处理）
        vad_model:      已加载并 eval() 的 Silero VAD 模型
        target_seconds: 每块的目标时长；None 时取 config stage0_vad.chunk_target_seconds
        max_seconds:    每块的硬上限；None 时取 config stage0_vad.chunk_max_seconds
        sample_rate:    采样率；None 时取 config stage0_vad.sample_rate，
                        必须与 audio 实际采样率一致
        speech:         预先算好的语音区间（detect_speech_intervals 结果）；
                        None 时本函数自行调用 VAD，避免同一段音频重复跑 VAD

    返回：
        采样点索引列表，严格递增，最后一个元素一定是 len(audio)。
        例如 [480000, 960000, 1440000] 表示切成 3 块：
        [0:480000]、[480000:960000]、[960000:1440000]。
    """
    params = _vad_params()
    if target_seconds is None:
        target_seconds = int(params["chunk_target_seconds"])
    if max_seconds is None:
        max_seconds = int(params["chunk_max_seconds"])
    if sample_rate is None:
        sample_rate = int(params["sample_rate"])

    if speech is None:
        speech = detect_speech_intervals(audio, vad_model, sample_rate)

    silence_points = [
        (a["end"] + b["start"]) // 2
        for a, b in zip(speech, speech[1:])
        if b["start"] > a["end"]
    ]

    if not speech:
        print("警告：没有检测到语音，将使用固定长度切分")

    target = target_seconds * sample_rate
    max_size = max_seconds * sample_rate
    min_size = int(params["chunk_min_seconds"]) * sample_rate

    boundaries = []
    start = 0

    while len(audio) - start > target:
        ideal = start + target
        limit = min(start + max_size, len(audio))

        candidates = [
            p for p in silence_points
            if start + min_size <= p <= limit
        ]

        boundary = (
            min(candidates, key=lambda p: abs(p - ideal))
            if candidates else min(ideal, limit)
        )

        if speech and not candidates:
            print("警告：附近没有合适的静音位置，将在语音中间切分")

        boundaries.append(boundary)
        start = boundary

    return boundaries + [len(audio)]


def split_wav(
    wav_files: list[Path],
    target_seconds: int | None = None,
    max_seconds: int | None = None,
) -> list[Path]:
    """
    批量切分 WAV 文件：每个文件用 VAD 规划边界，按边界切片另存。

    每个输入文件 wav_file 的处理流程：
        1. 读成 float32 单声道，校验采样率必须是 16kHz；
        2. 空音频直接跳过；
        3. 调 get_chunk_boundaries 拿到切分边界；
        4. 在 SPLIT_DIR / <原文件名> / 下写出 chunk_0001.wav、chunk_0002.wav……

    参数：
        wav_files:      待切分的 WAV 文件路径列表
        target_seconds: 每块目标时长；None 时取 config stage0_vad.chunk_target_seconds
        max_seconds:    每块硬上限；None 时取 config stage0_vad.chunk_max_seconds

    返回：
        所有生成的分块 WAV 路径列表，顺序与写入顺序一致。

    副作用：
        - 在 SPLIT_DIR 下创建子目录并写文件；
        - 在 <SPLIT_DIR>/<stem>/vad_intervals.json 原子落盘语音/非语音区间（T-008）；
        - 打印每个文件的切分进度和每块的时长。

    生命周期（DESIGN §4 / I-08）：
        VAD 设备与 dtype 显式取自 config；VAD 段结束（正常或异常）时
        解除模型引用并清理适用缓存，再进入 ASR/Aligner 阶段。
    """
    params = _vad_params()
    sample_rate = int(params["sample_rate"])
    device = _resolve_vad_device(params["device"])
    dtype = _resolve_vad_dtype(params["dtype"])
    print(f"VAD 设备: {device} / dtype: {dtype}（config stage0_vad）", flush=True)

    vad_model = None
    all_chunks = []

    try:
        vad_model = load_silero_vad(onnx=False)
        vad_model = vad_model.to(device=device, dtype=dtype)
        vad_model.eval()

        for wav_file in wav_files:
            print(f"\n开始切分: {wav_file.name}")

            audio, sr = sf.read(wav_file, dtype="float32")

            if sr != sample_rate:
                raise ValueError(f"{wav_file.name} 采样率错误: {sr}")

            if audio.ndim == 2:
                audio = audio.mean(axis=1)

            if len(audio) == 0:
                print(f"跳过空音频: {wav_file.name}")
                continue

            audio_on_device = torch.from_numpy(audio).to(device=device, dtype=dtype)
            # 同一段音频只跑一次 VAD：切分边界与区间落盘共用 speech
            speech = detect_speech_intervals(audio_on_device, vad_model, sample_rate)
            boundaries = get_chunk_boundaries(
                audio_on_device,
                vad_model,
                target_seconds,
                max_seconds,
                sample_rate,
                speech=speech,
            )
            audio_on_device = None  # 逐文件释放设备侧音频，避免显存随文件累积

            output_dir = SPLIT_DIR / wav_file.stem
            output_dir.mkdir(parents=True, exist_ok=True)

            # T-008：持久化 VAD 语音/非语音区间，供 T-012 Compress 判纯空白/语音段
            write_vad_intervals(
                output_dir / "vad_intervals.json",
                build_vad_intervals(speech, len(audio), sample_rate, wav_file),
            )
            speech = None

            start = 0

            for i, end in enumerate(boundaries, 1):
                output_path = output_dir / f"chunk_{i:04d}.wav"
                chunk = audio[start:end]

                sf.write(output_path, chunk, sample_rate, subtype="PCM_16")

                print(f"生成 {output_path.name} | 时长: {len(chunk) / sample_rate:.2f} 秒")

                all_chunks.append(output_path)
                start = end
    finally:
        # 显式卸载：正常与异常路径都释放 VAD 并清适用缓存，再进入后续模型阶段
        vad_model = None
        # 解除循环里残留的设备侧音频张量引用，保证显存真正回落到加载前水平
        audio_on_device = None
        boundaries = None
        speech = None
        release_vad_cache()
        print(f"VAD 已卸载（device={device}），缓存已清理", flush=True)

    print(f"\n总共生成 {len(all_chunks)} 个音频分块")

    return all_chunks


def extract_audio(mp4_path: Path, output_wav_path: Path) -> None:
    """从 MP4 提取 16kHz 单声道 WAV，适配 ASR 模型"""
    output_wav_path.parent.mkdir(parents=True, exist_ok=True)  # 确保输出目录存在
    cmd = [
        "ffmpeg",
        "-y",                 # 覆盖已存在的输出文件
        "-i", str(mp4_path),  # 输入文件
        "-vn",                # 不要视频
        "-ac", "1",           # 单声道
        "-ar", "16000",       # 采样率 16kHz
        "-c:a", "pcm_s16le",  # PCM 16-bit 编码
        str(output_wav_path),
    ]
    subprocess.run(cmd, check=True)


def extract_wav_from_video(mp4_files: list[Path]) -> list[Path]:
    """从 video 文件夹里把所有 MP4 的音频提取出来，wav 文件名与 mp4 对齐"""
    wav_files = []
    for mp4_path in mp4_files:
        # 关键：用 stem 对齐文件名，a.mp4 -> a.wav
        output_wav_path = AUDIO_DIR / f"{mp4_path.stem}.wav"
        extract_audio(mp4_path, output_wav_path)
        wav_files.append(output_wav_path)
        print(f"{mp4_path.name} -> {output_wav_path.name}")
    return wav_files


def get_video_files(video_files: Path) -> list[Path]:
    """得到所有的视频文件路径，返回一个 Path 列表"""
    if not video_files.is_dir():
        raise FileNotFoundError(f"目录不存在: {video_files}")

    return sorted(
        p for p in video_files.iterdir()
        if p.is_file() and p.suffix.lower() == ".mp4"
    )

def load_asr_model(model_dir: Path):
    """加载 ASR 模型"""

    processor = AutoProcessor.from_pretrained(str(model_dir))

    if torch.cuda.is_available():
        dtype = (
            torch.bfloat16
            if torch.cuda.is_bf16_supported()
            else torch.float16
        )
    else:
        dtype = torch.float32

    model = AutoModelForMultimodalLM.from_pretrained(
        str(model_dir),
        dtype=dtype,
        device_map="auto",
    )

    model.eval()

    print(
        f"ASR Model loaded on {model.device}, "
        f"dtype={model.dtype}"
    )

    return processor, model

def transcribe_chunk(
    chunk_path: Path,
    processor,
    model,
    language: str | None = None,
    max_new_tokens: int = 2048,
) -> dict:
    """识别单个 WAV，返回识别文本和语言"""

    inputs = processor.apply_transcription_request(
        audio=str(chunk_path),
        language=language,
    ).to(model.device, model.dtype)

    with torch.inference_mode():
        output_ids = model.generate(
            **inputs,
            max_new_tokens=max_new_tokens,
        )

    # 去掉输入部分，只保留生成结果
    generated_ids = output_ids[:, inputs["input_ids"].shape[1]:]

    # 解析识别结果
    result = processor.decode(
        generated_ids,
        return_format="parsed",
    )[0]

    return {
        "language": result.get("language"),
        "transcription": result["transcription"].strip(),
    }

def save_transcription(
    chunk_path: Path,
    result: dict,
    output_path: Path,
) -> None:
    """保存单个 chunk 的 ASR 结果"""

    output_path.parent.mkdir(parents=True, exist_ok=True)

    data = {
        "video_name": chunk_path.parent.name,
        "chunk_name": chunk_path.stem,
        "language": result["language"],
        "transcription": result["transcription"],
    }

    with output_path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)

def merge_transcriptions(
    chunk_files: list[Path],
) -> dict[str, Path]:
    """只合并本次处理的 chunk，生成完整 TXT"""

    grouped = {}
    transcript_paths = {}

    for chunk_path in sorted(
        chunk_files,
        key=lambda p: (p.parent.name, p.name),
    ):
        video_name = chunk_path.parent.name

        grouped.setdefault(video_name, [])

        json_path = (
            TRANSCRIPT_DIR
            / video_name
            / f"{chunk_path.stem}.json"
        )

        if not json_path.exists():
            print(f"警告：缺少 ASR 结果: {json_path}")
            continue

        with json_path.open("r", encoding="utf-8") as f:
            data = json.load(f)

        text = data.get("transcription", "").strip()

        if text:
            grouped[video_name].append(text)

    for video_name, transcriptions in grouped.items():

        output_path = TRANSCRIPT_DIR / video_name / "full.txt"
        output_path.parent.mkdir(parents=True, exist_ok=True)

        output_path.write_text(
            "\n".join(transcriptions),
            encoding="utf-8",
        )

        transcript_paths[video_name] = output_path

        print(f"合并完成: {output_path}")

    return transcript_paths

def transcribe_chunks(
    chunk_files: list[Path],
    processor,
    model,
    language: str | None = None,
    max_new_tokens: int = 2048,
) -> dict[str, Path]:
    """批量识别所有音频块"""

    chunk_files = sorted(
        chunk_files,
        key=lambda p: (p.parent.name, p.name),
    )

    for index, chunk_path in enumerate(chunk_files, 1):

        video_name = chunk_path.parent.name

        output_path = (
            TRANSCRIPT_DIR
            / video_name
            / f"{chunk_path.stem}.json"
        )

        print(
            f"\n[{index}/{len(chunk_files)}] "
            f"ASR: {video_name}/{chunk_path.name}"
        )

        # 已有识别结果则跳过，支持断点续跑
        if output_path.exists():
            print(f"识别结果已存在，跳过: {output_path.name}")
            continue

        result = transcribe_chunk(
            chunk_path,
            processor,
            model,
            language,
            max_new_tokens,
        )

        save_transcription(
            chunk_path,
            result,
            output_path,
        )

        print(f"识别语言: {result['language']}")
        print(f"识别字符数: {len(result['transcription'])}")
        print(f"保存结果: {output_path}")

    # 所有 chunk 处理完成后合并
    return merge_transcriptions(chunk_files)

def load_aligner_model(model_dir: Path):
    """加载 Qwen3-ForcedAligner 模型"""

    processor = AutoProcessor.from_pretrained(str(model_dir))

    if torch.cuda.is_available():
        dtype = (
            torch.bfloat16
            if torch.cuda.is_bf16_supported()
            else torch.float16
        )
    else:
        dtype = torch.float32

    model = AutoModelForTokenClassification.from_pretrained(
        str(model_dir),
        dtype=dtype,
        device_map="auto",
    )

    model.eval()

    print(
        f"Aligner loaded on {model.device}, "
        f"dtype={model.dtype}"
    )

    return processor, model

def align_chunk(
    chunk_path: Path,
    transcript: str,
    language: str,
    processor,
    model,
) -> list[dict]:
    """对单个音频块进行 Forced Alignment"""

    aligner_inputs, word_lists = (
        processor.prepare_forced_aligner_inputs(
            audio=str(chunk_path),
            transcript=transcript,
            language=language,
        )
    )

    aligner_inputs = aligner_inputs.to(
        model.device,
        model.dtype,
    )

    with torch.inference_mode():
        outputs = model(**aligner_inputs)

    timestamps = processor.decode_forced_alignment(
        logits=outputs.logits,
        input_ids=aligner_inputs["input_ids"],
        word_lists=word_lists,
        timestamp_token_id=model.config.timestamp_token_id,
    )[0]

    return timestamps

def save_alignment(
    chunk_path: Path,
    timestamps: list[dict],
    chunk_start_seconds: float,
    transcript_data: dict,
    output_path: Path,
) -> None:
    """保存单个 chunk 的时间戳"""

    output_path.parent.mkdir(parents=True, exist_ok=True)

    words = []

    for item in timestamps:

        start_time = float(item["start_time"])
        end_time = float(item["end_time"])

        words.append({
            "text": item["text"],
            "start_time": start_time,
            "end_time": end_time,
            "global_start_time": chunk_start_seconds + start_time,
            "global_end_time": chunk_start_seconds + end_time,
        })

    data = {
        "video_name": chunk_path.parent.name,
        "chunk_name": chunk_path.stem,
        "language": transcript_data["language"],
        "transcription": transcript_data["transcription"],
        "chunk_start_seconds": chunk_start_seconds,
        "words": words,
    }

    with output_path.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)

def merge_alignments(
    chunk_files: list[Path],
) -> dict[str, Path]:
    """只合并本次处理的 chunk，生成每个视频的 full.json"""

    alignment_paths = {}
    grouped = {}

    for chunk_path in sorted(
        chunk_files,
        key=lambda p: (p.parent.name, p.name),
    ):
        video_name = chunk_path.parent.name

        # 每个视频独立维护语言和词级时间戳
        grouped.setdefault(
            video_name,
            {
                "languages": set(),
                "words": [],
            },
        )

        json_path = (
            ALIGNMENT_DIR
            / video_name
            / f"{chunk_path.stem}.json"
        )

        if not json_path.exists():
            print(f"警告：缺少对齐结果: {json_path}")
            continue

        with json_path.open("r", encoding="utf-8") as f:
            data = json.load(f)

        language = data.get("language")

        if language:
            grouped[video_name]["languages"].add(language)

        grouped[video_name]["words"].extend(
            data.get("words", [])
        )

    for video_name, group in grouped.items():

        all_words = group["words"]
        languages = sorted(group["languages"])

        all_words.sort(
            key=lambda item: item["global_start_time"]
        )

        # 一个视频暂时按一种语言处理
        language = languages[0] if len(languages) == 1 else None

        if len(languages) > 1:
            print(
                f"警告：{video_name} 检测到多种语言: {languages}，"
                "当前字幕分段暂不支持混合语言"
            )

        output_path = ALIGNMENT_DIR / video_name / "full.json"
        output_path.parent.mkdir(parents=True, exist_ok=True)

        result = {
            "video_name": video_name,
            "language": language,
            "languages": languages,
            "words": all_words,
        }

        with output_path.open("w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=4)

        alignment_paths[video_name] = output_path

        print(
            f"合并完成: {output_path} | "
            f"词数: {len(all_words)}"
        )

    return alignment_paths

def align_chunks(
    chunk_files: list[Path],
    processor,
    model,
) -> dict[str, Path]:
    """批量执行 Forced Alignment"""

    chunk_files = sorted(
        chunk_files,
        key=lambda p: (p.parent.name, p.name),
    )

    current_video = None
    chunk_start_seconds = 0.0

    for index, chunk_path in enumerate(chunk_files, 1):

        video_name = chunk_path.parent.name

        # 切换视频时，重新计算起始时间
        if video_name != current_video:
            current_video = video_name
            chunk_start_seconds = 0.0

        # 获取当前 chunk 的实际时长
        audio_info = sf.info(chunk_path)

        duration = audio_info.frames / audio_info.samplerate

        transcript_path = (
            TRANSCRIPT_DIR
            / video_name
            / f"{chunk_path.stem}.json"
        )

        output_path = (
            ALIGNMENT_DIR
            / video_name
            / f"{chunk_path.stem}.json"
        )

        print(
            f"\n[{index}/{len(chunk_files)}] "
            f"Alignment: {video_name}/{chunk_path.name}"
        )

        # 检查 ASR 结果
        if not transcript_path.exists():
            print(f"警告：找不到 ASR 结果: {transcript_path}")
            chunk_start_seconds += duration
            continue

        # 已有对齐结果则跳过
        if output_path.exists():
            print(f"对齐结果已存在，跳过: {output_path.name}")
            chunk_start_seconds += duration
            continue

        with transcript_path.open("r", encoding="utf-8") as f:
            transcript_data = json.load(f)

        transcript = transcript_data["transcription"]
        language = transcript_data.get("language")

        # 空文本或缺少语言信息时不进行对齐
        if not transcript.strip() or not language:
            print("警告：识别文本为空或缺少语言信息，跳过")
            chunk_start_seconds += duration
            continue

        # 执行对齐
        timestamps = align_chunk(
            chunk_path,
            transcript,
            language,
            processor,
            model,
        )

        # 保存结果
        save_alignment(
            chunk_path,
            timestamps,
            chunk_start_seconds,
            transcript_data,
            output_path,
        )

        print(f"对齐词数: {len(timestamps)}")
        print(f"Chunk 起始时间: {chunk_start_seconds:.2f}s")
        print(f"保存结果: {output_path}")

        # 累计下一个 chunk 的起始时间
        chunk_start_seconds += duration

    return merge_alignments(chunk_files)

def format_timestamp(seconds: float) -> str:
    """将秒转换成 SRT 时间格式 HH:MM:SS,mmm"""

    total_ms = max(0, round(seconds * 1000))

    hours, remainder = divmod(total_ms, 3600000)
    minutes, remainder = divmod(remainder, 60000)
    seconds, milliseconds = divmod(remainder, 1000)

    return (
        f"{hours:02d}:"
        f"{minutes:02d}:"
        f"{seconds:02d},"
        f"{milliseconds:03d}"
    )

_LEGACY_SRT_KEYS = (
    "max_chars_cjk", "max_chars_default", "max_duration", "max_gap")


def _legacy_srt_params() -> dict:
    """旧版 Stage 4 分组参数：唯一来源 config.yaml legacy_srt 段（F-05/I-10）。

    缺文件/缺段/缺键一律抛 ValueError：数值参数禁止回落到代码内硬编码。
    """
    try:
        section = load_config()["legacy_srt"]
    except (FileNotFoundError, KeyError, TypeError) as exc:
        raise ValueError(
            "config.yaml 缺少 legacy_srt 段（F-05：数值参数必须来自 config）") from exc
    if not isinstance(section, dict):
        raise ValueError("config legacy_srt 必须是映射（F-05）")
    missing = [key for key in _LEGACY_SRT_KEYS if key not in section]
    if missing:
        raise ValueError(f"config legacy_srt 缺键: {missing}（F-05）")
    return section


def group_words_into_subtitles(
    words: list[dict],
    language: str,
    max_chars: int | None = None,
    max_duration: float | None = None,
    max_gap: float | None = None,
) -> list[dict]:
    """将词级时间戳组合成字幕片段，保留零时长词的文本

    上限默认值全部来自 config.yaml legacy_srt（F-05/I-10），显式传参优先；
    None 表示"用 config 值"，不再有代码内默认常量。
    """

    cjk_languages = {"Chinese", "Japanese", "Cantonese"}

    if max_chars is None or max_duration is None or max_gap is None:
        params = _legacy_srt_params()
        if max_chars is None:
            max_chars = int(
                params["max_chars_cjk"]
                if language in cjk_languages
                else params["max_chars_default"])
        if max_duration is None:
            max_duration = float(params["max_duration"])
        if max_gap is None:
            max_gap = float(params["max_gap"])

    closing_punctuation = set(
        ",.!?;:%)]}，。！？；：、）》」』】"
    )

    opening_punctuation = set(
        "([{（「『【"
    )

    sentence_endings = set("。！？!?.")

    def join_tokens(tokens: list[str]) -> str:
        result = ""

        for token in tokens:
            if not token:
                continue

            if not result:
                result = token

            elif language in cjk_languages:
                result += token

            elif (
                token[0] in closing_punctuation
                or token.startswith("'")
                or result[-1] in opening_punctuation
            ):
                result += token

            else:
                result += " " + token

        return result

    # ==================================
    # Step 1: 整理词语和时间戳
    # ==================================

    words = sorted(
        words,
        key=lambda item: item["global_start_time"],
    )

    units = []
    pending_tokens = []

    zero_count = 0
    negative_count = 0

    for item in words:

        token = item["text"].strip()

        if not token:
            continue

        start = float(item["global_start_time"])
        end = float(item["global_end_time"])

        if end < start:
            negative_count += 1
            print(f"警告：反向时间戳，跳过: {token}")
            continue

        # 零时长词先缓存，不直接丢弃
        if end == start:

            zero_count += 1

            # 标点优先附加到前一个有效单元
            if units and token[0] in closing_punctuation:
                units[-1]["tokens"].append(token)
            else:
                pending_tokens.append(token)

            continue

        # 遇到正常时间戳，将缓存的词附加到当前词之前
        tokens = pending_tokens + [token]
        pending_tokens = []

        units.append({
            "tokens": tokens,
            "start_time": start,
            "end_time": end,
        })

    # 处理音频结尾剩余的零时长词
    if pending_tokens:

        if units:
            units[-1]["tokens"].extend(pending_tokens)

        else:
            print(
                f"警告：没有有效时间戳，"
                f"{len(pending_tokens)} 个词无法定位"
            )

    print(
        f"词语预处理完成 | "
        f"零时长词保留: {zero_count} | "
        f"反向时间戳: {negative_count}"
    )

    # ==================================
    # Step 2: 字幕分组
    # ==================================

    subtitles = []

    current_tokens = []
    current_start = 0.0
    current_end = 0.0

    def flush():

        nonlocal current_tokens, current_start, current_end

        if not current_tokens:
            return

        text = join_tokens(current_tokens)

        if text.strip() and current_end > current_start:

            subtitles.append({
                "text": text,
                "start_time": current_start,
                "end_time": current_end,
            })

        elif text.strip():

            print(f"警告：字幕组没有有效时间区间: {text}")

        current_tokens = []

    for unit in units:

        tokens = unit["tokens"]

        start = unit["start_time"]
        end = unit["end_time"]

        if not current_tokens:

            current_tokens = tokens.copy()
            current_start = start
            current_end = end

            continue

        candidate_tokens = current_tokens + tokens
        candidate_text = join_tokens(candidate_tokens)

        gap = start - current_end
        duration = end - current_start

        should_split = (
            gap > max_gap
            or duration > max_duration
            or len(candidate_text) > max_chars
        )

        if should_split:

            flush()

            current_tokens = tokens.copy()
            current_start = start
            current_end = end

        else:

            current_tokens.extend(tokens)
            current_end = max(current_end, end)

        current_text = join_tokens(current_tokens)

        if current_text.rstrip().endswith(tuple(sentence_endings)):
            flush()

    flush()

    print(f"字幕分组完成 | 字幕数量: {len(subtitles)}")

    return subtitles

def write_srt(
    subtitles: list[dict],
    output_path: Path,
) -> None:
    """将字幕列表保存为 SRT 文件"""

    output_path.parent.mkdir(parents=True, exist_ok=True)

    with output_path.open("w", encoding="utf-8") as f:

        for index, item in enumerate(subtitles, 1):

            start = format_timestamp(item["start_time"])
            end = format_timestamp(item["end_time"])

            f.write(f"{index}\n")
            f.write(f"{start} --> {end}\n")
            f.write(f"{item['text']}\n\n")

    print(f"SRT 保存完成: {output_path}")

def generate_srt_files(
    alignment_paths: dict[str, Path],
) -> dict[str, Path]:
    """根据本次 Alignment 结果批量生成 SRT"""

    srt_paths = {}

    for video_name, alignment_path in sorted(alignment_paths.items()):

        if not alignment_path.exists():
            print(f"找不到对齐文件: {alignment_path}")
            continue

        print(f"\n开始生成字幕: {video_name}")

        with alignment_path.open("r", encoding="utf-8") as f:
            data = json.load(f)

        words = data.get("words", [])
        language = data.get("language")

        if not words:
            print(f"没有对齐结果，跳过: {video_name}")
            continue

        if not language:
            print(f"语言缺失或存在多语言混合，跳过: {video_name}")
            continue

        subtitles = group_words_into_subtitles(
            words,
            language=language,
        )

        input_word_count = sum(
            len(re.findall(r"[a-z0-9]+(?:'[a-z0-9]+)*", item["text"].lower()))
            for item in words
        )

        output_word_count = sum(
            len(re.findall(r"[a-z0-9]+(?:'[a-z0-9]+)*", item["text"].lower()))
            for subtitle in subtitles
            for item in [subtitle]
        )

        print(f"Alignment 单词数: {input_word_count}")
        print(f"SRT 单词数: {output_word_count}")

        if output_word_count < input_word_count:
            print(
                f"警告：仍然有 "
                f"{input_word_count - output_word_count} 个词未进入 SRT"
            )
        output_path = SUBTITLE_DIR / f"{video_name}.srt"

        write_srt(subtitles, output_path)

        srt_paths[video_name] = output_path

        print(f"字幕数量: {len(subtitles)}")

    return srt_paths

def summarize_subtitle_outputs(
    video_names,
    *,
    use_legacy_grouping: bool,
) -> int:
    """E：逐视频汇总 en.srt / <video>.srt 实际状态并返回进程退出码。

    0 = 当前模式的期望产物全部存在；2 = 有降级但仍有部分字幕；
    1 = 没有任何字幕产物。仅检查磁盘事实，不修改 Stage 1–4 产物。
    """
    rows: list[tuple[str, bool, bool, bool]] = []
    any_subtitle = False
    all_expected = True
    for video_name in sorted(video_names):
        en_path = SUBTITLE_DIR / f"{video_name}.en.srt"
        bilingual_path = SUBTITLE_DIR / f"{video_name}.srt"
        en_ok = en_path.exists()
        bilingual_ok = bilingual_path.exists()
        any_subtitle = any_subtitle or en_ok or bilingual_ok
        expected_ok = (
            bilingual_ok if use_legacy_grouping else (en_ok and bilingual_ok)
        )
        all_expected = all_expected and expected_ok
        rows.append((video_name, en_ok, bilingual_ok, expected_ok))

    print("\n========== 字幕产物汇总 ==========")
    if not rows:
        print("  无待汇总视频")
    for video_name, en_ok, bilingual_ok, expected_ok in rows:
        print(
            f"  {video_name}: en.srt={'存在' if en_ok else '缺失'}，"
            f".srt={'存在' if bilingual_ok else '缺失'}，"
            f"{'达标' if expected_ok else '降级'}"
        )

    if not any_subtitle:
        print("退出码 1：未产出任何字幕")
        return 1
    if all_expected:
        print("退出码 0：全部期望字幕已产出")
        return 0
    print("退出码 2：存在降级，但已产出部分字幕")
    return 2


def main():

    # ==========================
    # Stage 1: Audio Preprocessing
    # ==========================

    mp4_files = get_video_files(VIDEO_DIR)
    print(f"找到 {len(mp4_files)} 个 MP4 文件")

    wav_files = extract_wav_from_video(mp4_files)
    print(f"生成 {len(wav_files)} 个 WAV 文件")

    split_files = split_wav(wav_files)
    print(f"生成 {len(split_files)} 个音频分块")

    # ==========================
    # Stage 2: ASR
    # ==========================

    asr_processor, asr_model = load_asr_model(ASR_MODEL_DIR)

    transcript_paths = transcribe_chunks(
        split_files,
        asr_processor,
        asr_model,
        language=None,
        max_new_tokens=2048,
    )

    print("\n========== ASR 完成 ==========")

    for video_name, path in transcript_paths.items():
        print(f"{video_name} -> {path}")

    # 释放 ASR 模型
    del asr_model, asr_processor

    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    # ==========================
    # Stage 3: Forced Alignment
    # ==========================

    aligner_processor, aligner_model = load_aligner_model(
        ALIGNER_MODEL_DIR
    )

    alignment_paths = align_chunks(
        split_files,
        aligner_processor,
        aligner_model,
    )

    print("\n========== Alignment 完成 ==========")

    for video_name, path in alignment_paths.items():
        print(f"{video_name} -> {path}")

    # 释放 Aligner 模型
    del aligner_model, aligner_processor

    if torch.cuda.is_available():
        torch.cuda.empty_cache()

    # ==========================
    # Stage 3.5: 文本精修与切分（3.1 mapping -> 3.2 nlp_a -> 3.3 nlp_b ->
    #             3.4 LLM 仲裁（Ollama 保温） -> 3.5 split）
    # ==========================

    # T-066 / SPEC §6：Ollama 阶段内驻留（config llm.keep_alive=5m，阶段开始
    # 加载一次、阶段内复用），且阶段结束必须显式卸载——正常、legacy
    # （use_legacy_grouping=true）与异常路径都走 finally，阶段内不再反复
    # 加载/卸载（F-04/I-09 的“不得依赖保温过期”由 finally 兜底承担）。
    try:
        for video_name in sorted(alignment_paths):
            try:
                mapping.process_video(video_name)
                nlp_a.process_video(video_name)
                nlp_b.process_video(video_name)
                # 3.4 LLM 仲裁（§11）：阶段内复用已加载模型，阶段末统一卸载；
                # 前置检查未通过（Ollama 不可达 / 模型未拉取）按 R12 降级跳过
                try:
                    arbitrate.process_video(video_name)
                except RuntimeError as exc:
                    print(f"警告：3.4 LLM 仲裁跳过（R12 降级，不中断管线）: {video_name}: {exc}")
                split.process_video(video_name)
                # 3.6 LLM 翻译（§10/§11）：translation.json 缓存 + blocks 审计 +
                # 指标 + <video>.srt 双语产物；卸载统一在循环外的 finally
                # （翻译是最后一个 Ollama 阶段）；前置检查未通过按 R12 降级跳过，
                # 其余异常由外层 R12 兜底（合并断言例外不变）
                try:
                    translate.process_video(video_name)
                except RuntimeError as exc:
                    print(f"警告：3.6 LLM 翻译跳过（R12 降级，不中断管线）: {video_name}: {exc}")
            except ValueError as exc:
                if "合并断言" in str(exc):
                    raise  # §2.2 合并断言：R12 唯一允许中断的例外
                print(f"警告：精修阶段失败（R12 降级，不中断管线）: {video_name}: {exc}")
            except FileNotFoundError as exc:
                print(f"警告：精修阶段失败（R12 降级，不中断管线）: {video_name}: {exc}")
    finally:
        # 显式卸载：legacy 分支与异常路径此前会漏（F-04），此处统一兜底
        try:
            translate.unload_model()
        except (RuntimeError, ValueError) as exc:
            print(f"警告：Ollama 模型卸载跳过（R12 降级，不影响产物）: {exc}")

    # ==========================
    # Stage 4: SRT Generation（config pipeline.use_legacy_grouping 控制）
    # ==========================

    try:
        use_legacy_grouping = bool(load_config()["pipeline"]["use_legacy_grouping"])
    except (FileNotFoundError, KeyError, TypeError):
        print("警告：config 读取失败，Stage 4 默认走旧版分组")
        use_legacy_grouping = True

    if use_legacy_grouping:
        srt_paths = generate_srt_files(alignment_paths)

        print("\n========== SRT 生成完成 ==========")

        for video_name, path in srt_paths.items():
            if not Path(path).exists():
                print(f"警告：旧版 SRT 未落盘: {video_name} -> {path}")
                continue
            print(f"{video_name} -> {path}")
    else:
        print("\nconfig pipeline.use_legacy_grouping=false：跳过旧版 Stage 4 词级分组")
        for video_name in sorted(alignment_paths):
            en_path = SUBTITLE_DIR / f"{video_name}.en.srt"
            if en_path.exists():
                print(f"{video_name}: 英文 en.srt 已由精修阶段（split）产出；"
                      f"双语 <video>.srt 由 3.6 翻译缓存产出")
            else:
                print(f"警告: {video_name}: 英文 en.srt 缺失（split 未产出）；"
                      f"双语 <video>.srt 由 3.6 翻译缓存产出")
            try:
                path = translate.write_bilingual_srt_for_video(video_name)
            except (FileNotFoundError, ValueError) as exc:
                print(f"警告：双语 SRT 跳过（R12 降级，不中断管线）: {video_name}: {exc}")
                continue
            if not Path(path).exists():
                print(f"警告：双语 SRT 未落盘: {video_name} -> {path}")
                continue
            print(f"{video_name} -> {path}")

    return summarize_subtitle_outputs(
        alignment_paths, use_legacy_grouping=use_legacy_grouping)


if __name__ == "__main__":
    sys.exit(main())
    


