# 更新日志 (Changelog)

本文档记录 `IndexTTS-API` 项目的重要功能更新、优化与修复。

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

