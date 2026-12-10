# -*- coding: utf-8 -*-
"""
API 请求参数调试日志辅助工具
==============================
用于清晰输出接口接收到的所有参数（自动剔除大文本 `text` 字段，仅保留 `text_length`），
方便观察前端与网关实际传参；不需要时只需注释掉调用处即可。
"""

import json
import logging
from typing import Any, Dict, Optional
from fastapi import Request


async def log_tts_request_params(
    log: logging.Logger,
    endpoint_tag: str,
    raw_request: Optional[Request],
    parsed_params: Dict[str, Any],
) -> None:
    """输出原始请求参数与解析后参数（剔除 text，保留 text_length）。"""
    raw_summary: Optional[Dict[str, Any]] = None
    if raw_request is not None:
        try:
            body_bytes = await raw_request.body()
            if body_bytes:
                raw_json = json.loads(body_bytes)
                if isinstance(raw_json, dict):
                    raw_summary = {k: v for k, v in raw_json.items() if k != "text"}
                    if "text" in raw_json:
                        raw_summary["text_length"] = len(raw_json.get("text") or "")
        except Exception:
            raw_summary = None

    parsed_summary = {k: v for k, v in parsed_params.items() if k != "text"}
    parsed_summary["text_length"] = len(parsed_params.get("text") or "")

    if raw_summary is not None:
        extra_ignored = sorted(set(raw_summary.keys()) - set(parsed_summary.keys()) - {"speaker", "emotion", "text_length"})
        log.info(
            f"[{endpoint_tag} 入参调试] raw={raw_summary} | parsed={parsed_summary}"
            + (f" | ignored_by_schema={extra_ignored}" if extra_ignored else "")
        )
    else:
        log.info(f"[{endpoint_tag} 入参调试] parsed={parsed_summary}")
