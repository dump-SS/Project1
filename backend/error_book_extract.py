"""题本拍照抽取 · 一题题面草稿（LLM 视觉抄录，F 板块，契约 v1.26.0）。

附录 C 6（2026-11-26 Skyer 拍板）：「拍照录入保留，改多模态实现」。职责边界：

- 本模块只做「图片字节 → ErrorPhotoExtraction 草稿」这一步，**不落库、不建题本
  记录**——草稿给用户校对，校对后走 POST /error-book 正常录入（那里有敏感词
  阻断与 4000 字上限兜底）；
- 模型只抄录可辨识题面：不解题、不补写、不抽学生作答（prompt 硬性规则）；
- 只读本张照片，不携带题本、对话或知识库原始素材（契约 description）。

出域口径（A1 对齐，同 media_summary / worksheet_extract）：本张照片属用户内容，
``data_class=user_error_content``；开关关时由路由层要求 ``X-Egress-Confirm: 1``
一次性确认（归属与 A1 门控在 routes/f_media.py，本模块拿到的必是已授权的图）。

⚠️ context 必须是**字面量 dict** 且含 data_class 常量（egress AST 扫描约定）。
"""
from __future__ import annotations

import base64
import json
import logging
import os
import re

from llm_provider import get_provider
from schemas.error_book import ErrorPhotoExtraction

logger = logging.getLogger(__name__)

_MAX_RAW_LEN = 4000  # 契约 ErrorPhotoExtraction.rawText 上限
_MAX_WARNINGS = 5
_MAX_WARNING_LEN = 200


class ErrorBookExtractError(Exception):
    """LLM 不可用 / 输出解析不出。message 面向用户可读（映射 502 EXTRACT_FAILED）。"""


def _load_prompt() -> tuple[str, str]:
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "prompts", "error_book_extract.txt"), encoding="utf-8") as f:
        text = f.read()
    sys_match = re.search(r"(?m)^SYSTEM:\s*$", text)
    user_match = re.search(r"(?m)^USER:\s*$", text)
    if not sys_match or not user_match or user_match.start() <= sys_match.end():
        raise ValueError("error_book_extract.txt 缺少合法的 SYSTEM/USER 分段标记")
    return text[sys_match.end():user_match.start()].strip(), text[user_match.end():].strip()


def _parse_extraction(text: str) -> ErrorPhotoExtraction:
    """从 LLM 输出抠出 {"status", "rawText", "warnings"} 并归一化。

    解析不出结构 → ErrorBookExtractError（502 可重试，识别失败可恢复）。
    解析得出但语义不合规（ready 却无正文）同样按失败处理——不「猜」一个题面。
    """
    raw = (text or "").strip()
    start, end = raw.find("{"), raw.rfind("}")
    parsed = None
    for candidate in ([raw] if start == -1 else [raw[start:end + 1], raw]):
        try:
            parsed = json.loads(candidate)
            break
        except (ValueError, TypeError):
            continue
    if not isinstance(parsed, dict):
        raise ErrorBookExtractError("模型没有返回可解析的抄录结果")

    warnings = []
    for w in (parsed.get("warnings") or [])[:_MAX_WARNINGS]:
        w = str(w).strip()[:_MAX_WARNING_LEN]
        if w:
            warnings.append(w)

    status = str(parsed.get("status", "")).strip().lower()
    raw_text = parsed.get("rawText")
    if status == "needs_retake":
        # 无法确定 → 可操作提示，rawText 必空（契约：needs_retake 时为 null）
        return ErrorPhotoExtraction(status="needs_retake", raw_text=None, warnings=warnings)
    if status == "ready":
        if not isinstance(raw_text, str) or not raw_text.strip():
            raise ErrorBookExtractError("模型说抄好了但没给出题面")
        return ErrorPhotoExtraction(
            status="ready",
            raw_text=raw_text.strip()[:_MAX_RAW_LEN],
            warnings=warnings,
        )
    # status 不是约定取值 → 输出不合规，与解析失败同档（502），不静默降级
    raise ErrorBookExtractError("模型返回的抄录状态无法识别")


def extract_error_question(image_bytes: bytes, mime: str, user_id: str) -> ErrorPhotoExtraction:
    """取回后的图片字节 → 题面草稿。失败抛 ErrorBookExtractError（→502）。"""
    system, user_text = _load_prompt()
    provider = get_provider()

    image_ctx = {
        "image": {
            "mime": mime,
            "data_b64": base64.b64encode(image_bytes).decode("ascii"),
            "bytes": len(image_bytes),
        }
    }
    llm_text = provider.generate(
        user_text,
        context={
            "system": system,
            "scene": "error_book_extract",
            # ⚠️ data_class 必须是本 dict 里的**字面量**（AST 扫描约定）。
            #    用户主动抽取的本张照片 = user_error_content（A1 对齐，同
            #    media_summary / worksheet_extract）；门控在 routes/f_media.py。
            "data_class": "user_error_content",
            "user_id": user_id,
            "feature_tier": "multimodal",
            **image_ctx,
        },
    )
    if llm_text is None or not llm_text.strip():
        logger.warning("[ERROR_EXTRACT] LLM 无正文 user=%s mime=%s bytes=%d", user_id, mime, len(image_bytes))
        raise ErrorBookExtractError("这次没能从照片里认出题目，请重试一次")

    extraction = _parse_extraction(llm_text)
    logger.info(
        "[ERROR_EXTRACT] 抽取完成 user=%s status=%s warnings=%d bytes=%d",
        user_id, extraction.status, len(extraction.warnings), len(image_bytes),
    )
    return extraction


def error_book_extract_prompt_ok() -> bool:
    """冒烟自检：prompt 文件存在且分段合法。"""
    try:
        _load_prompt()
        return True
    except (OSError, ValueError):
        return False
