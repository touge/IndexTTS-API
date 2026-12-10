# -*- coding: utf-8 -*-
"""
长文本分段、流式拼接、音量调节、字幕进度及 API 传参日志自测。
"""

import json
import logging
import os
import queue
import sys
import tempfile
import types
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import numpy as np
import soundfile as sf
from pydantic import ValidationError
from starlette.requests import Request

from app.api.schemas import TTSRequestV1_5, TTSRequestV2_0
from app.api.v1_5.routes import generate_v1_5
from app.api.v2_0.routes import generate_v2_0, generate_v2_0_with_emo_mode
from app.core.inference_worker import worker_main
from app.core.long_text_audio import (
    StreamingWavStitcher,
    apply_edge_fades,
    apply_volume,
    chunk_text_with_boundaries,
    get_pause_ms,
    trim_edge_silence,
)
from app.core.subtitle.audio_transcriber import AudioTranscriber


def _run_coro(coro):
    """在无事件循环/无 socketpair 环境下同步驱动无挂起异步协程完成。"""
    try:
        coro.send(None)
    except StopIteration as stop:
        return stop.value
    raise AssertionError("Coroutine unexpectedly yielded")


def _make_json_request(path: str, payload: dict) -> Request:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    sent = False

    async def receive():
        nonlocal sent
        if not sent:
            sent = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "method": "POST",
        "path": path,
        "headers": [(b"content-type", b"application/json")],
    }
    return Request(scope, receive=receive)


class TestLongTextChunking(unittest.TestCase):
    def test_10k_chinese_script_with_paragraphs_and_quotes(self):
        para_a = "这是一个长文本测试段落，用来验证中文标点与引号的处理能力。“你确定这样切分不会把引号拆丢吗？”他问道。" * 6
        para_b = "第二自然段包含英文单词 IndexTTS-API 和数字 2026，以及较长的分句结构，用于检验句子合并与段落边界识别。" * 4
        long_no_punct = "无标点超长文本测试" * 90  # 810 字符无任何标点
        script = "\n".join([para_a, para_b, "", long_no_punct]) * 8  # > 10,000 字

        self.assertGreater(len(script), 10000)
        chunks = chunk_text_with_boundaries(script, max_chars=260)
        self.assertGreater(len(chunks), 35)

        for chunk_text, boundary in chunks:
            self.assertTrue(chunk_text.strip())
            self.assertLessEqual(len(chunk_text), 260)
            self.assertIn(
                boundary,
                {"paragraph_break", "paragraph", "sentence", "clause", "hard", "end"},
            )
            # 不应以孤立右引号/闭括号开头
            self.assertNotIn(chunk_text[0], "”’」』）)】》")

        self.assertEqual(chunks[-1][1], "end")
        # 确认无字符丢失（忽略空白字符）
        orig_compact = "".join(script.split())
        rebuilt_compact = "".join("".join(c for c, _ in chunks).split())
        self.assertEqual(orig_compact, rebuilt_compact)

        boundaries_seen = {b for _, b in chunks}
        self.assertIn("paragraph_break", boundaries_seen)
        self.assertIn("paragraph", boundaries_seen)
        self.assertIn("hard", boundaries_seen)

    def test_ascii_word_not_split_in_middle_when_space_available(self):
        text = ("word " * 70).strip()  # 349 chars
        chunks = chunk_text_with_boundaries(text, max_chars=200)
        self.assertEqual(len(chunks), 2)
        self.assertTrue(chunks[0][0].endswith("word"))
        self.assertTrue(chunks[1][0].startswith("word"))

    def test_differentiated_pauses(self):
        self.assertEqual(get_pause_ms("end", 200), 0)
        self.assertEqual(get_pause_ms("hard", 200), 0)
        self.assertEqual(get_pause_ms("clause", 200), 50)
        self.assertEqual(get_pause_ms("sentence", 200), 280)
        self.assertEqual(get_pause_ms("paragraph", 200), 560)
        self.assertEqual(get_pause_ms("paragraph_break", 200), 900)
        self.assertEqual(get_pause_ms("paragraph_break", 0), 0)


class TestAudioPostProcessing(unittest.TestCase):
    def test_trim_volume_fade_and_streaming_stitch(self):
        sr = 22050
        t = np.linspace(0, 0.2, int(sr * 0.2), endpoint=False, dtype=np.float32)
        tone = 0.4 * np.sin(2 * np.pi * 440.0 * t)
        # 首尾各加 300ms 静音
        pad = np.zeros(int(sr * 0.3), dtype=np.float32)
        raw = np.concatenate([pad, tone, pad])

        trimmed = trim_edge_silence(raw, sr, threshold_db=-45.0, margin_ms=30.0)
        # 200ms 有效音 + 2 * 30ms 余量 = ~260ms
        self.assertLess(len(trimmed), int(sr * 0.28))
        self.assertGreater(len(trimmed), int(sr * 0.24))

        boosted = apply_volume(trimmed, 3.0)
        self.assertLessEqual(float(np.max(np.abs(boosted))), 1.0)
        self.assertGreater(float(np.max(np.abs(boosted))), 0.9)

        muted = apply_volume(trimmed, 0.0)
        self.assertEqual(float(np.max(np.abs(muted))), 0.0)

        faded = apply_edge_fades(boosted, sr, fade_ms=8.0)
        self.assertAlmostEqual(float(faded[0]), 0.0, places=5)
        self.assertAlmostEqual(float(faded[-1]), 0.0, places=5)

        with tempfile.TemporaryDirectory() as tmpdir:
            c1 = os.path.join(tmpdir, "c1.wav")
            c2 = os.path.join(tmpdir, "c2.wav")
            out = os.path.join(tmpdir, "out.wav")
            sf.write(c1, raw, sr, subtype="PCM_16")
            sf.write(c2, raw, sr, subtype="PCM_16")

            with StreamingWavStitcher(out, volume=1.5, base_interval_ms=200) as stitcher:
                stitcher.append_file(c1, "paragraph")  # +560ms
                stitcher.append_file(c2, "end")        # +0ms

            final_audio, final_sr = sf.read(out, dtype="float32")
            self.assertEqual(final_sr, sr)
            # ~0.26s + 0.56s + ~0.26s = ~1.08s
            dur_s = len(final_audio) / final_sr
            self.assertGreater(dur_s, 1.00)
            self.assertLess(dur_s, 1.15)


class TestSubtitleProgressCallback(unittest.TestCase):
    def test_transcriber_emits_progress(self):
        fake_segments = [
            SimpleNamespace(start=0.0, end=25.0, text="第一句", words=[]),
            SimpleNamespace(start=25.0, end=60.0, text="第二句", words=[]),
            SimpleNamespace(start=60.0, end=100.0, text="第三句", words=[]),
        ]
        fake_info = SimpleNamespace(duration=100.0)
        fake_model = MagicMock()
        fake_model.transcribe.return_value = (iter(fake_segments), fake_info)
        fake_wm = MagicMock()
        fake_wm.get_model.return_value = fake_model

        events = []
        transcriber = AudioTranscriber(fake_wm)
        full_text, segs, _ = transcriber.transcribe(
            "dummy.wav",
            progress_callback=lambda pct, msg: events.append((pct, msg)),
        )
        self.assertEqual(full_text, "第一句第二句第三句")
        self.assertEqual(len(segs), 3)
        self.assertGreaterEqual(len(events), 2)
        self.assertEqual(events[-1][0], 99)


class TestApiRoutesVolumeAndParamLogging(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.spk_path = os.path.join(self.tmpdir.name, "spk.wav")
        sf.write(self.spk_path, np.zeros(1600, dtype=np.float32), 16000)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_v15_and_v20_volume_and_param_logging(self):
        submitted = []

        class FakeQM:
            async def submit_task(self, task_type, params, **kwargs):
                submitted.append((kwargs.get("engine_version"), dict(params)))
                return "fake-task-id"

        qm = FakeQM()

        with patch("app.api.v1_5.routes.resolve_audio_prompt", return_value=self.spk_path), \
             patch("app.api.v2_0.routes.resolve_audio_prompt", return_value=self.spk_path):

            payload_v15 = {
                "text": "这是一段用于测试的大文本内容。" * 10,
                "speaker": "老赫氣泡音版",
                "volume": 1.6,
                "interval_silence": 180,
                "max_text_tokens_per_segment": 80,
                "max_mel_tokens": 800,
                "temperature": 0.75,
                "top_k": 25,
                "top_p": 0.75,
                "repetition_penalty": 10.0,
                "use_random": True,
                "generate_subtitle": True,
            }
            req_model_v15 = TTSRequestV1_5(**payload_v15)
            raw_req_v15 = _make_json_request("/v1.5/generate", payload_v15)
            with self.assertLogs("app.api.v1_5.routes", level=logging.INFO) as cm_v15:
                resp1 = _run_coro(generate_v1_5(req_model_v15, raw_req_v15, qm=qm, token="123456"))

            self.assertEqual(resp1.data.task_id, "fake-task-id")
            log_v15 = "\n".join(cm_v15.output)
            self.assertIn("[V1.5 入参调试]", log_v15)
            self.assertIn("'volume': 1.6", log_v15)
            self.assertIn("'text_length':", log_v15)
            self.assertIn("ignored_by_schema=['use_random']", log_v15)
            self.assertNotIn("这是一段用于测试的大文本内容", log_v15)

            payload_v20 = {
                "text": "测试文本驱动模式不把整篇原文填入 emo_text。" * 20,
                "speaker": "老赫氣泡音版",
                "emotion_mode": "text_driven",
                "volume": 0.85,
                "generate_subtitle": False,
            }
            req_model_v20 = TTSRequestV2_0(**payload_v20)
            raw_req_v20 = _make_json_request("/v2.0/emo_mode/generate", payload_v20)
            with self.assertLogs("app.api.v2_0.routes", level=logging.INFO) as cm_v20:
                resp2 = _run_coro(generate_v2_0_with_emo_mode(req_model_v20, raw_req_v20, qm=qm, token="123456"))

            self.assertEqual(resp2.data.task_id, "fake-task-id")
            log_v20 = "\n".join(cm_v20.output)
            self.assertIn("[V2.0 emo_mode 入参调试]", log_v20)
            self.assertIn("'volume': 0.85", log_v20)
            self.assertNotIn("测试文本驱动模式不把整篇原文填入", log_v20)

            payload_v20_raw = {
                "text": "纯参数模式测试。",
                "speaker": "老赫氣泡音版",
                "volume": 1.25,
            }
            req_model_v20_raw = TTSRequestV2_0(**payload_v20_raw)
            raw_req_v20_raw = _make_json_request("/v2.0/generate", payload_v20_raw)
            with self.assertLogs("app.api.v2_0.routes", level=logging.INFO) as cm_v20_raw:
                resp3 = _run_coro(generate_v2_0(req_model_v20_raw, raw_req_v20_raw, qm=qm, token="123456"))

            self.assertEqual(resp3.data.task_id, "fake-task-id")
            self.assertIn("'volume': 1.25", "\n".join(cm_v20_raw.output))

            with self.assertRaises(ValidationError):
                TTSRequestV2_0(text="hello", speaker="老赫氣泡音版", volume=9.9)

        self.assertEqual(len(submitted), 3)
        self.assertEqual(submitted[0][0], "V1.5")
        self.assertEqual(submitted[0][1]["volume"], 1.6)
        self.assertEqual(submitted[1][0], "V2.0")
        self.assertEqual(submitted[1][1]["volume"], 0.85)
        self.assertNotIn("emo_text", submitted[1][1])
        self.assertEqual(submitted[2][1]["volume"], 1.25)


class TestWorkerMainFlow(unittest.TestCase):
    def test_worker_v15_infer_fast_volume_and_v20_emo_cache(self):
        project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        sr = 22050
        t = np.linspace(0, 0.12, int(sr * 0.12), endpoint=False, dtype=np.float32)
        sample_wave = 0.25 * np.sin(2 * np.pi * 440.0 * t)

        v15_calls = []
        v20_calls = []
        qwen_calls = []

        class FakeV15Model:
            def __init__(self, **kwargs):
                self.init_kwargs = kwargs

            def infer_fast(self, **kwargs):
                v15_calls.append(kwargs)
                sf.write(kwargs["output_path"], sample_wave, 24000, subtype="PCM_16")

            def release_resources(self):
                pass

        class FakeQwenEmo:
            def inference(self, emo_text):
                qwen_calls.append(emo_text)
                return {
                    "happy": 0.8, "angry": 0.0, "sad": 0.0, "afraid": 0.0,
                    "disgusted": 0.0, "melancholic": 0.0, "surprised": 0.1, "calm": 0.1,
                }

        class FakeV20Model:
            def __init__(self, **kwargs):
                self.init_kwargs = kwargs
                self.qwen_emo = FakeQwenEmo()

            def infer(self, **kwargs):
                v20_calls.append(kwargs)
                sf.write(kwargs["output_path"], sample_wave, sr, subtype="PCM_16")

            def release_resources(self):
                pass

        class FakeSubtitleGenerator:
            def generate(self, audio_path, original_text, output_srt_path, progress_callback=None):
                if progress_callback:
                    progress_callback(50, "正在转录字幕音频 (50%)")
                    progress_callback(96, "正在对齐字幕时间轴...")
                with open(output_srt_path, "w", encoding="utf-8") as f:
                    f.write("1\n00:00:00,000 --> 00:00:01,000\n测试字幕\n\n")
                return output_srt_path

        fake_v15_mod = types.ModuleType("app.core.indextts.infer")
        fake_v15_mod.IndexTTS = FakeV15Model
        fake_v20_mod = types.ModuleType("app.core.indextts.infer_v2")
        fake_v20_mod.IndexTTS2 = FakeV20Model
        fake_sub_mod = types.ModuleType("app.core.subtitle.subtitle_generator")
        fake_sub_mod.SubtitleGenerator = FakeSubtitleGenerator

        with tempfile.TemporaryDirectory() as tmpdir:
            out_v15 = os.path.join(tmpdir, "v15.wav")
            out_v20 = os.path.join(tmpdir, "v20.wav")
            cmd_q = queue.Queue()
            evt_q = queue.Queue()

            # 两段长文（包含换行分段），验证多 chunk 切分、音量增益、字幕进度及 V2.0 emo_text 缓存
            long_text = ("第一自然段内容足够长用于触发切分。" * 15) + "\n\n" + ("第二自然段继续测试。" * 15)

            cmd_q.put({
                "cmd": "run_tts",
                "task_id": "task-v15",
                "engine_version": "V1.5",
                "params": {
                    "text": long_text,
                    "spk_audio_prompt": "dummy.wav",
                    "output_path": out_v15,
                    "volume": 2.0,
                    "interval_silence": 200,
                    "max_text_tokens_per_segment": 80,
                    "temperature": 0.75,
                    "top_k": 25,
                    "top_p": 0.75,
                    "max_mel_tokens": 800,
                    "generate_subtitle": True,
                },
            })
            cmd_q.put({
                "cmd": "run_tts",
                "task_id": "task-v20",
                "engine_version": "V2.0",
                "params": {
                    "text": long_text,
                    "spk_audio_prompt": "dummy.wav",
                    "output_path": out_v20,
                    "volume": 1.5,
                    "interval_silence": 200,
                    "use_emo_text": True,
                    "emo_text": "开心激昂",
                    "generate_subtitle": False,
                },
            })
            cmd_q.put({"cmd": "shutdown"})

            with patch.dict(sys.modules, {
                "app.core.indextts.infer": fake_v15_mod,
                "app.core.indextts.infer_v2": fake_v20_mod,
                "app.core.subtitle.subtitle_generator": fake_sub_mod,
            }):
                worker_main(cmd_q, evt_q, project_root)

            events = []
            while not evt_q.empty():
                events.append(evt_q.get())

            done_events = [e for e in events if e.get("type") == "done"]
            err_events = [e for e in events if e.get("type") == "error"]
            self.assertEqual(err_events, [])
            self.assertEqual(len(done_events), 2)

            # V1.5 走了 infer_fast，输出波形振幅被 2.0x 放大且无临时 chunk 残留
            self.assertGreaterEqual(len(v15_calls), 2)
            self.assertTrue(os.path.exists(out_v15))
            self.assertTrue(os.path.exists(out_v15.replace(".wav", ".srt")))
            wav_v15, sr_v15 = sf.read(out_v15, dtype="float32")
            self.assertEqual(sr_v15, 24000)
            self.assertGreater(float(np.max(np.abs(wav_v15))), 0.45)

            # 字幕阶段产生了多条递增进度心跳
            sub_progress = [
                e for e in events
                if e.get("task_id") == "task-v15" and e.get("type") == "progress" and e.get("whisper_loaded")
            ]
            self.assertGreaterEqual(len(sub_progress), 3)

            # V2.0 对显式短 emo_text 只调用了 1 次 QwenEmotion，且内部 interval_silence 限制在 <=150ms
            self.assertGreaterEqual(len(v20_calls), 2)
            self.assertEqual(len(qwen_calls), 1)
            self.assertEqual(qwen_calls[0], "开心激昂")
            for call in v20_calls:
                self.assertEqual(call["interval_silence"], 150)
                self.assertFalse(call["use_emo_text"])
                self.assertIsNotNone(call["emo_vector"])

            # 确认临时 chunk 文件已清理
            leftover = [f for f in os.listdir(tmpdir) if "_chunk_" in f]
            self.assertEqual(leftover, [])


if __name__ == "__main__":
    unittest.main()
