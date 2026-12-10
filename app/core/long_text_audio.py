# -*- coding: utf-8 -*-
"""
长文本分段与流式音频后处理拼接工具
==================================
设计原则：
1. 本模块严禁导入 torch / CUDA，可在主进程、Worker 子进程与单元测试中独立运行。
2. 切片保留边界类型（paragraph_break / paragraph / sentence / clause / hard / end），
   用于差异化停顿时长控制，并针对无标点超长句提供安全硬切兜底。
3. 音频拼接采用“首尾静音裁剪（保留安全余量） -> 音量增益与软限幅 -> 短淡入淡出 -> 流式写盘”，
   避免固定零值停顿叠加、Click/Pop 爆音及长音频内存飙升。
"""

import re
from typing import List, Optional, Tuple

import numpy as np
import soundfile as sf

# 紧跟在标点后的右引号/括号等附属符号，切分时不拆到下一段开头
_CLOSING_CHARS = "”’」』\"'）)】》"
_CLOSING_SET = set(_CLOSING_CHARS)
_SENTENCE_PUNCT_RE = re.compile(r"([。！？；!?…]+)")
_CLAUSE_PUNCT_RE = re.compile(r"([，、,:：]+)")
_ONLY_CLOSING_OR_PUNCT_RE = re.compile(rf"^[\s{re.escape(_CLOSING_CHARS)}。！？；!?…，、,:：.]+$")


def _split_keep_punct(text: str, punct_re: re.Pattern) -> List[str]:
    """按标点切分并保留尾部标点，同时把紧随标点后的右引号/闭括号归属到前一段。"""
    tokens = punct_re.split(text)
    segments: List[str] = []
    i = 0
    while i < len(tokens):
        part = tokens[i]
        punct = tokens[i + 1] if i + 1 < len(tokens) else ""
        combined = part + punct
        if combined:
            segments.append(combined)
        i += 2

    # 把下一段开头的右引号/闭括号（如 ” ））回贴到上一段末尾
    aligned: List[str] = []
    for seg in segments:
        idx = 0
        while idx < len(seg) and seg[idx] in _CLOSING_SET:
            idx += 1
        if idx > 0 and aligned:
            aligned[-1] += seg[:idx]
            rest = seg[idx:].strip()
            if rest:
                aligned.append(rest)
        else:
            cleaned = seg.strip()
            if cleaned:
                aligned.append(cleaned)
    return aligned


def _split_hard_safe(text: str, max_chars: int) -> List[str]:
    """对无标点超长文本做安全硬切，尽量不在 ASCII 英文单词/数字中间切断。"""
    parts: List[str] = []
    n = len(text)
    pos = 0
    while pos < n:
        end = min(pos + max_chars, n)
        if end < n and text[end - 1].isascii() and text[end - 1].isalnum() and text[end].isascii() and text[end].isalnum():
            # 在末尾 40 字符窗口内尝试回退到空白符，避免把英文单词/数字拆碎
            ws = text.rfind(" ", max(pos + 1, end - 40), end)
            if ws > pos:
                end = ws + 1
        piece = text[pos:end].strip()
        if piece:
            parts.append(piece)
        pos = end
    return parts


def chunk_text_with_boundaries(text: str, max_chars: int = 280) -> List[Tuple[str, str]]:
    """
    将长文本切分为 `(chunk_text, boundary_after)` 列表。

    boundary_after 取值：
    - "paragraph_break": 空行分段（\\n\\n+）
    - "paragraph": 单换行分段（\\n）
    - "sentence": 句末标点（。！？；!?…）
    - "clause": 句内分句标点（，、,:：）
    - "hard": 无标点超长句硬切
    - "end": 末尾最后一段（后续不再插静音）
    """
    if not text or not text.strip():
        return []

    max_chars = max(40, int(max_chars))
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")

    # 解析非空段落及其后的换行边界类型（单换行 vs 空行）
    paragraphs: List[Tuple[str, str]] = []
    lines = normalized.split("\n")
    idx = 0
    while idx < len(lines):
        line = lines[idx].strip()
        if not line:
            idx += 1
            continue
        blank_count = 0
        j = idx + 1
        while j < len(lines) and not lines[j].strip():
            blank_count += 1
            j += 1
        para_boundary = "paragraph_break" if blank_count >= 1 else "paragraph"
        paragraphs.append((line, para_boundary))
        idx = j

    results: List[Tuple[str, str]] = []
    for p_text, para_boundary in paragraphs:
        if len(p_text) <= max_chars:
            results.append((p_text, para_boundary))
            continue

        raw_sentences = _split_keep_punct(p_text, _SENTENCE_PUNCT_RE)
        para_chunks: List[Tuple[str, str]] = []
        current = ""

        for sent in raw_sentences:
            if _ONLY_CLOSING_OR_PUNCT_RE.match(sent):
                if current:
                    current += sent
                elif para_chunks:
                    prev_t, prev_b = para_chunks[-1]
                    para_chunks[-1] = (prev_t + sent, prev_b)
                else:
                    current = sent
                continue

            if len(current) + len(sent) <= max_chars:
                current += sent
                continue

            if current:
                para_chunks.append((current, "sentence"))
                current = ""

            if len(sent) <= max_chars:
                current = sent
                continue

            # 单句超过 max_chars：退化到逗号/顿号/冒号切分
            raw_clauses = _split_keep_punct(sent, _CLAUSE_PUNCT_RE)
            clause_pieces: List[Tuple[str, str]] = []
            sub_current = ""
            for clause in raw_clauses:
                if _ONLY_CLOSING_OR_PUNCT_RE.match(clause):
                    if sub_current:
                        sub_current += clause
                    elif clause_pieces:
                        pt, pb = clause_pieces[-1]
                        clause_pieces[-1] = (pt + clause, pb)
                    else:
                        sub_current = clause
                    continue

                if len(sub_current) + len(clause) <= max_chars:
                    sub_current += clause
                    continue

                if sub_current:
                    clause_pieces.append((sub_current, "clause"))
                    sub_current = ""

                if len(clause) <= max_chars:
                    sub_current = clause
                else:
                    # 单个从句仍超过 max_chars（无标点超长句）：安全硬切兜底
                    hard_parts = _split_hard_safe(clause, max_chars)
                    for h_idx, h_part in enumerate(hard_parts):
                        is_last_hard = h_idx == len(hard_parts) - 1
                        clause_pieces.append((h_part, "clause" if is_last_hard else "hard"))

            if sub_current:
                clause_pieces.append((sub_current, "sentence"))
            elif clause_pieces:
                last_t, _ = clause_pieces[-1]
                clause_pieces[-1] = (last_t, "sentence")

            # 把除了最后一段外都输出，最后一段若较短可继续参与后续句子合并或直接入列
            if clause_pieces:
                para_chunks.extend(clause_pieces[:-1])
                last_t, last_b = clause_pieces[-1]
                if last_b == "sentence" and len(last_t) <= max_chars:
                    current = last_t
                else:
                    para_chunks.append((last_t, last_b))

        if current:
            para_chunks.append((current, para_boundary))
        elif para_chunks:
            last_t, _ = para_chunks[-1]
            para_chunks[-1] = (last_t, para_boundary)

        results.extend(para_chunks)

    if results:
        last_t, _ = results[-1]
        results[-1] = (last_t, "end")

    return [(c, b) for c, b in results if c.strip()]


def get_pause_ms(boundary: str, base_interval_ms: int = 200) -> int:
    """根据切分边界类型与基准停顿配置，计算差异化静音时长（毫秒）。"""
    if base_interval_ms <= 0 or boundary in ("end", "hard"):
        return 0
    scale_map = {
        "clause": 0.25,          # 基准 200ms -> 50ms（微气口，不打断句意）
        "sentence": 1.4,         # 基准 200ms -> 280ms（加上首尾 30ms 余量约 340ms）
        "paragraph": 2.8,        # 基准 200ms -> 560ms（自然段停顿约 620ms）
        "paragraph_break": 4.5,  # 基准 200ms -> 900ms（空行/章节停顿约 960ms）
    }
    factor = scale_map.get(boundary, 1.0)
    return max(0, int(round(base_interval_ms * factor)))


def trim_edge_silence(
    audio: np.ndarray,
    sample_rate: int,
    threshold_db: float = -45.0,
    margin_ms: float = 30.0,
) -> np.ndarray:
    """裁剪音频首尾多余静音，同时保留 margin_ms 安全余量防止吞字或切掉尾音。"""
    if audio.size == 0:
        return audio

    amplitude = np.abs(audio) if audio.ndim == 1 else np.max(np.abs(audio), axis=1)
    threshold = 10.0 ** (threshold_db / 20.0)
    active = np.flatnonzero(amplitude > threshold)

    if active.size == 0:
        max_keep = min(audio.shape[0], max(1, int(sample_rate * 0.1)))
        return audio[:max_keep]

    margin_samples = max(0, int(sample_rate * margin_ms / 1000.0))
    start = max(0, int(active[0]) - margin_samples)
    end = min(audio.shape[0], int(active[-1]) + 1 + margin_samples)
    return audio[start:end]


def apply_volume(audio: np.ndarray, volume: float = 1.0) -> np.ndarray:
    """应用输出音量倍率，超过 0.95 阈值部分做对称软限幅，避免 PCM16 削波爆音。"""
    if audio.size == 0:
        return audio
    vol = float(volume)
    if vol <= 0.0:
        return np.zeros_like(audio, dtype=np.float32)
    if abs(vol - 1.0) < 1e-6:
        return np.clip(audio.astype(np.float32, copy=False), -1.0, 1.0)

    scaled = audio.astype(np.float32, copy=True) * vol
    knee = 0.95
    abs_s = np.abs(scaled)
    over = abs_s > knee
    if np.any(over):
        headroom = 1.0 - knee
        scaled[over] = np.sign(scaled[over]) * (
            knee + headroom * np.tanh((abs_s[over] - knee) / headroom)
        )
    return np.clip(scaled, -1.0, 1.0)


def apply_edge_fades(
    audio: np.ndarray,
    sample_rate: int,
    fade_ms: float = 8.0,
) -> np.ndarray:
    """在音频首尾施加短线性淡入淡出，消除片段拼接点的波形突变杂音。"""
    n = audio.shape[0]
    if n < 8:
        return audio

    fade_samples = min(int(sample_rate * fade_ms / 1000.0), n // 4)
    if fade_samples <= 1:
        return audio

    out = audio.astype(np.float32, copy=True)
    fade_in = np.linspace(0.0, 1.0, fade_samples, dtype=np.float32)
    fade_out = np.linspace(1.0, 0.0, fade_samples, dtype=np.float32)

    if out.ndim == 1:
        out[:fade_samples] *= fade_in
        out[-fade_samples:] *= fade_out
    else:
        out[:fade_samples] *= fade_in[:, None]
        out[-fade_samples:] *= fade_out[:, None]
    return out


class StreamingWavStitcher:
    """流式 WAV 拼接写入器，避免长文稿所有音频同时驻留内存。"""

    def __init__(
        self,
        output_path: str,
        volume: float = 1.0,
        base_interval_ms: int = 200,
        trim_silence: bool = True,
        fade_ms: float = 8.0,
    ):
        self.output_path = output_path
        self.volume = float(volume)
        self.base_interval_ms = int(base_interval_ms)
        self.trim_silence = trim_silence
        self.fade_ms = fade_ms
        self._writer: Optional[sf.SoundFile] = None
        self.sample_rate: Optional[int] = None
        self.channels: Optional[int] = None
        self.chunks_written: int = 0

    def append_file(self, chunk_path: str, boundary_after: str) -> None:
        audio, sr = sf.read(chunk_path, dtype="float32")
        if audio.size == 0:
            return

        channels = 1 if audio.ndim == 1 else audio.shape[1]
        if self._writer is None:
            self.sample_rate = sr
            self.channels = channels
            self._writer = sf.SoundFile(
                self.output_path,
                mode="w",
                samplerate=sr,
                channels=channels,
                subtype="PCM_16",
            )
        elif sr != self.sample_rate or channels != self.channels:
            # 防御性兜底：若采样率/声道数异常不一致，做最基本的声道对齐
            if channels != self.channels:
                if channels > 1 and self.channels == 1:
                    audio = np.mean(audio, axis=1)
                elif channels == 1 and self.channels and self.channels > 1:
                    audio = np.repeat(audio[:, None], self.channels, axis=1)

        sr_use = self.sample_rate or sr
        if self.trim_silence:
            audio = trim_edge_silence(audio, sr_use)
        audio = apply_volume(audio, self.volume)
        audio = apply_edge_fades(audio, sr_use, fade_ms=self.fade_ms)

        self._writer.write(audio)
        self.chunks_written += 1

        pause_ms = get_pause_ms(boundary_after, self.base_interval_ms)
        if pause_ms > 0:
            sil_samples = int(sr_use * pause_ms / 1000.0)
            if sil_samples > 0:
                if (self.channels or 1) == 1:
                    silence = np.zeros(sil_samples, dtype=np.float32)
                else:
                    silence = np.zeros((sil_samples, self.channels), dtype=np.float32)
                self._writer.write(silence)

    def close(self) -> None:
        if self._writer is not None:
            self._writer.close()
            self._writer = None

    def __enter__(self) -> "StreamingWavStitcher":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()
