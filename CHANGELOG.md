# 更新日志 (Changelog)

本文档记录 `IndexTTS-API` 项目的重要功能更新、优化与修复。

## [2026-12-10]

### 长文稿分段优化、音量控制与推理加速
- **新增带边界识别的长文本切片与流式音频拼接模块 ([`app/core/long_text_audio.py`](app/core/long_text_audio.py))**：
  - `chunk_text_with_boundaries()` 按空行（`paragraph_break`）、单换行（`paragraph`）、句末标点（`sentence`）、分句标点（`clause`）分级切分，附带引/括号归属修正与无标点超长句安全硬切兜底，避免句中硬插停顿与文本溢出。
  - `get_pause_ms()` 依据边界类型差异化控制停顿时长（替代固定等长静音）。
  - `trim_edge_silence()`、`apply_volume()`、`apply_edge_fades()` 实现首尾静音裁剪（保留 30ms 安全余量）、音量倍率增益及 0.95+ 软限幅防削波、8ms 首尾淡入淡出。
  - `StreamingWavStitcher` 边合成边流式写入目标 WAV 并即时清理临时分段文件，大幅降低长音频拼接峰值内存占用。
- **新增输出音量参数与请求参数调试日志 ([`app/api/schemas.py`](app/api/schemas.py), [`app/api/request_logging.py`](app/api/request_logging.py), [`app/api/v1_5/routes.py`](app/api/v1_5/routes.py), [`app/api/v2_0/routes.py`](app/api/v2_0/routes.py))**：
  - `TTSRequestV1_5` 与 `TTSRequestV2_0` 统一支持 `volume`（默认 `1.0`，范围 `0.0 ~ 5.0`）与 `interval_silence`（默认 `200` ms）。
  - 路由层新增除 `text` 外的全量入参调试日志（保留 `text_length` 与 `ignored_by_schema` 提示），方便排查前端传参。
- **推理链路与字幕进度心跳优化 ([`app/core/inference_worker.py`](app/core/inference_worker.py), [`app/core/subtitle/audio_transcriber.py`](app/core/subtitle/audio_transcriber.py), [`app/core/subtitle/subtitle_generator.py`](app/core/subtitle/subtitle_generator.py))**：
  - V1.5 优先启用 `infer_fast` 批处理加速；V2.0 透传 `config.yaml` 的 `use_cuda_kernel` / `use_deepspeed` 与 `models_root`，限制内部 `interval_silence` 上限防止与外层边界停顿叠加，并优化显式 `emo_text` 单次推理复用（同时避免 `/v2.0/emo_mode/generate` 将整篇大文本填入 `emo_text`）。
  - Whisper 音频转录阶段新增实时进度回调，避免万字长音频字幕对齐期间长时间无进展。
- **字幕文本对齐与规范化增强 ([`app/core/subtitle/text_aligner.py`](app/core/subtitle/text_aligner.py), [`app/core/subtitle/text_processor.py`](app/core/subtitle/text_processor.py))**：
  - 改进 `TextAligner` 连续相似度锚点回填对齐算法，优化 `TextProcessor._normalize_numbers` 以保持万/亿混合数字格式一致性；补充 `requirements.txt` 中的 `faster_whisper` 依赖及更新 `config.yaml` 默认保留设置，移除废弃 `setup_nssm.bat`。
- **单元测试 ([`tests/test_long_text_and_api.py`](tests/test_long_text_and_api.py))**：
  - 覆盖万字中文切片、音频后处理流式拼接、Whisper 进度回调、API 参数日志及 Worker 模拟推理全流程（7/7 通过）。

---

## [2026-11-15]

### 新增与优化
- 新增 Windows 批处理启动脚本 [`launcher.bat`](launcher.bat)：
  - 默认监听 `0.0.0.0:8001`，通过命令行参数直接覆盖 `config.yaml` 中的监听配置。
  - 支持 `--port` / `-port` / `-p` 以及位置参数快捷方式（如 `launcher.bat 8005`）指定端口。
  - 支持 `--listen` / `-listen` / `--host` / `-host` / `-ip` 指定监听 IP（仅传 `--listen` 不带值时保持 `0.0.0.0`）。
  - 透传其余参数（如 `-r` / `--reload`、`-h` / `--help`）至 `main.py`。
  - 自动按 `.venv` → 本地 `python3*`（如 `python3.11`）→ 系统 `python` 顺序探测运行环境并配置 `PATH`。
- 新增更新日志文档 [`CHANGELOG.md`](CHANGELOG.md)。
- 修复 `main.py` 中 Uvicorn 服务异常退出的错误码透传逻辑：
  - 当发生端口冲突或启动异常触发 `SystemExit` 时，完整透传非零退出码，避免异常被吞转为 `code 0` 导致上游服务管理器误判成功。

---

## [2026-11-11] (`3dfff20`)

### 架构与功能更新
- 实现 **0 显存 Web 主进程与 `spawn` GPU 子进程隔离**（新增 `app/core/inference_worker.py` 并重构 `app/core/queue_manager.py`）。
- 新增 `/free`、`/cancel`、`/model/*` 及复数列表等 API 路由，优化 `P8001.ps1`、`P10001.ps1`、`P8001.sh`、`config.yaml` 与 `README.md`。

---

## [2026-05-24] (`e78e226`)

### 修复与依赖
- 补充缺失依赖（`WeTextProcessing`、`opencc`、`thefuzz`）并修复 Linux 下 `OMP_NUM_THREADS` 环境变量问题。

---

## [2026-05-23] (`853782c` ~ `b14e30f`)

### 文档与修复
- 添加 `V1.5模型使用报告.md`，分析仅使用 V1.5 时的模型依赖。
- 修复 `config.yaml` 编码问题，并将 `P8001.sh` 注释统一为英文。

