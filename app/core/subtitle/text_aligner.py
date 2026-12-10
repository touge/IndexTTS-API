# -*- coding: utf-8 -*-
"""
文本-音频对齐器

使用模糊匹配算法将原始文本与 Whisper 转录结果对齐。
"""

import logging
from difflib import SequenceMatcher
from typing import List, Dict, Set, Tuple, Optional
from tqdm import tqdm

logger = logging.getLogger(__name__)


class TextAligner:
    """
    文本-音频对齐器
    
    使用滑动窗口与锚点回填算法,将原始文本句子与
    Whisper 转录的词序列进行对齐,获取每句话的时间轴。
    """
    
    def __init__(self, text_processor, match_threshold: int = 75):
        """
        初始化对齐器
        
        Args:
            text_processor: TextProcessor 实例
            match_threshold: 模糊匹配阈值 (0-100)
        """
        self.text_processor = text_processor
        self.match_threshold = match_threshold

    @staticmethod
    def _similarity(a: str, b: str) -> float:
        """计算两个规范化字符串的连续相似度 (0.0 - 100.0)。"""
        if not a or not b:
            return 0.0
        if a == b:
            return 100.0
        return SequenceMatcher(None, a, b).ratio() * 100.0

    def _find_best_match(
        self,
        norm_line: str,
        whisper_words: List[Dict],
        search_start: int,
        search_end: int,
    ) -> Tuple[float, Optional[Dict]]:
        """在指定词索引区间内搜索与目标句最匹配的连续词片段。"""
        target_len = len(norm_line)
        max_raw_chars = max(target_len * 2 + 12, 24)
        best_score = -1.0
        best_key = (-1.0, -10**9, -10**9)
        best_match_info: Optional[Dict] = None

        for i in range(search_start, search_end):
            raw_parts: List[str] = []
            raw_char_count = 0
            for j in range(i, search_end):
                w_text = whisper_words[j].get("word", "")
                raw_parts.append(w_text)
                raw_char_count += len(w_text.strip())

                # 提前剪枝过长片段，避免无效遍历
                if j > i and raw_char_count > max_raw_chars:
                    break

                normalized_sub = self.text_processor.normalize("".join(raw_parts))
                if not normalized_sub:
                    continue

                current_score = self._similarity(norm_line, normalized_sub)
                # 同分（或极接近）时优先：1) 长度接近目标句；2) 起始位置更靠前
                rank_key = (
                    round(current_score, 4),
                    -abs(len(normalized_sub) - target_len),
                    -i,
                )
                if rank_key > best_key:
                    best_key = rank_key
                    best_score = current_score
                    best_match_info = {
                        "words": whisper_words[i:j + 1],
                        "start_idx": i,
                        "end_idx": j + 1,
                    }

        return best_score, best_match_info

    def linear_align(
        self,
        target_lines: List[str],
        whisper_words: List[Dict],
        search_window_multiplier: int = 3,
        debug: bool = False
    ) -> Tuple[List[Dict], Set[int]]:
        """
        两阶段锚点对齐算法（高置信锚点定位 + 区间内回填与兜底插值）
        
        避免单句未达阈值时盲目跳跃游标导致后续句子级联丢失，并确保所有非空句子均保留时间轴。
        """
        entries: List[Dict] = []
        for line in target_lines:
            normalized_line = self.text_processor.normalize(line)
            if not normalized_line:
                logger.debug(f"Skipping empty line after normalization: '{line}'")
                continue
            entries.append({
                "text": line,
                "norm": normalized_line,
                "match": None,
            })

        if not entries or not whisper_words:
            return [], set()

        # Pass 1: 顺序搜索高置信锚点；失败时不盲目跳指针，仅累计未匹配字符预算以扩大下一句搜索窗
        whisper_idx = 0
        unmatched_chars = 0

        for entry in tqdm(entries, desc="Aligning text to audio"):
            norm_line = entry["norm"]
            search_start = whisper_idx
            if search_start >= len(whisper_words):
                if debug:
                    logger.debug(f"No more whisper words to search for line: '{entry['text']}'")
                continue

            base_window = max(len(norm_line) * search_window_multiplier + 20, 40)
            search_window_size = min(base_window + unmatched_chars * 2, 300)
            search_end = min(search_start + search_window_size, len(whisper_words))

            best_score, best_match_info = self._find_best_match(
                norm_line, whisper_words, search_start, search_end
            )

            if best_score >= self.match_threshold and best_match_info:
                entry["match"] = {
                    "start": best_match_info["words"][0]["start"],
                    "end": best_match_info["words"][-1]["end"],
                    "start_idx": best_match_info["start_idx"],
                    "end_idx": best_match_info["end_idx"],
                    "score": best_score,
                }
                whisper_idx = best_match_info["end_idx"]
                unmatched_chars = 0

                if debug:
                    logger.debug(
                        f"Matched '{entry['text']}' with score {best_score:.1f}, "
                        f"time: {entry['match']['start']:.2f}s - {entry['match']['end']:.2f}s"
                    )
            else:
                logger.warning(
                    f"Pass-1 below threshold for '{entry['text']}' "
                    f"(best score: {best_score:.1f}, threshold: {self.match_threshold}); "
                    f"will resolve via bounded gap alignment."
                )
                unmatched_chars += len(norm_line)

        # Pass 2: 对相邻锚点之间的未匹配区间做局部重对齐 + 比例时间插值保底，杜绝丢句
        relaxed_threshold = max(35.0, self.match_threshold * 0.55)
        n = len(entries)
        idx = 0
        while idx < n:
            if entries[idx]["match"] is not None:
                idx += 1
                continue

            gap_start = idx
            while idx < n and entries[idx]["match"] is None:
                idx += 1
            gap_end = idx  # [gap_start, gap_end)

            w_start = entries[gap_start - 1]["match"]["end_idx"] if gap_start > 0 else 0
            w_end = entries[gap_end]["match"]["start_idx"] if gap_end < n else len(whisper_words)

            # 2a. 在严格限定的 [w_start, w_end) 区间内用放宽阈值再匹配一次
            if w_start < w_end:
                local_idx = w_start
                for g_i in range(gap_start, gap_end):
                    if local_idx >= w_end:
                        break
                    best_score, best_match_info = self._find_best_match(
                        entries[g_i]["norm"], whisper_words, local_idx, w_end
                    )
                    if best_score >= relaxed_threshold and best_match_info:
                        entries[g_i]["match"] = {
                            "start": best_match_info["words"][0]["start"],
                            "end": best_match_info["words"][-1]["end"],
                            "start_idx": best_match_info["start_idx"],
                            "end_idx": best_match_info["end_idx"],
                            "score": best_score,
                        }
                        local_idx = best_match_info["end_idx"]

            # 2b. 对仍未匹配的连续子段，按左右边界时间与文本长度比例插值
            sub_idx = gap_start
            while sub_idx < gap_end:
                if entries[sub_idx]["match"] is not None:
                    sub_idx += 1
                    continue
                sub_start = sub_idx
                while sub_idx < gap_end and entries[sub_idx]["match"] is None:
                    sub_idx += 1
                sub_end = sub_idx

                left_w = entries[sub_start - 1]["match"]["end_idx"] if sub_start > 0 else 0
                right_w = entries[sub_end]["match"]["start_idx"] if sub_end < n else len(whisper_words)

                if sub_start > 0:
                    t_start = entries[sub_start - 1]["match"]["end"]
                elif left_w < len(whisper_words):
                    t_start = whisper_words[left_w]["start"]
                else:
                    t_start = 0.0

                if sub_end < n:
                    t_end = entries[sub_end]["match"]["start"]
                elif right_w > left_w:
                    t_end = whisper_words[right_w - 1]["end"]
                else:
                    t_end = t_start

                if t_end < t_start:
                    t_end = t_start

                weights = [max(1, len(entries[k]["norm"])) for k in range(sub_start, sub_end)]
                total_weight = sum(weights)
                span = t_end - t_start
                cursor_t = t_start

                for offset, k in enumerate(range(sub_start, sub_end)):
                    seg_dur = span * (weights[offset] / total_weight) if total_weight > 0 else 0.0
                    seg_end = t_end if offset == (sub_end - sub_start - 1) else (cursor_t + seg_dur)
                    entries[k]["match"] = {
                        "start": cursor_t,
                        "end": seg_end,
                        "start_idx": left_w,
                        "end_idx": right_w if offset == (sub_end - sub_start - 1) else left_w,
                        "score": 0.0,
                    }
                    logger.info(
                        f"Interpolated timing for '{entries[k]['text']}': "
                        f"{cursor_t:.2f}s - {seg_end:.2f}s"
                    )
                    cursor_t = seg_end

        aligned_results: List[Dict] = []
        used_word_indices: Set[int] = set()
        for entry in entries:
            m = entry["match"]
            if not m:
                continue
            aligned_results.append({
                "text": entry["text"],
                "start": m["start"],
                "end": m["end"],
            })
            for k in range(m["start_idx"], m["end_idx"]):
                used_word_indices.add(k)

        logger.info(
            f"Alignment complete: {len(aligned_results)}/{len(entries)} lines aligned"
        )

        return aligned_results, used_word_indices
