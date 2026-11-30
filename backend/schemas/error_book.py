"""板块二错题本 schema（对齐 openapi.yaml v1.6+ 错题本段）。

题本升格（D48）：错因（errorCause）+ 意图（intent）是**两个正交维度**——
- 错题 = 有错因标记；star 题 = 只有意图标记、无错因；
- 两者都进艾宾浩斯复习队列，但 **mastery 与归因只消费「有错因」的**；
- 返考措辞统一叫「复习 / 小测」，不叫「组卷」（用户会抵触）。
"""
from __future__ import annotations

from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field
from .common import APIModel

# 与契约 ErrorCause / ErrorIntent 枚举严格一致，不得另造取值
ERROR_CAUSES = (
    "concept_unclear",
    "calculation_error",
    "misreading",
    "careless",
    "knowledge_gap",
    "other",
)
ERROR_INTENTS = ("review", "good", "typical", "doubtful")
# 整理状态（契约 v1.26.0 ErrorRecordStage）：raw / organized。
# ⚠️ 不限制题目查看、分组或复习，也不改变 D48 掌握度归因（mastery 只看 error_cause）。
ERROR_STAGES = ("raw", "organized")


class ErrorRecordCreate(APIModel):
    model_config = ConfigDict(populate_by_name=True)

    subject: str
    raw_text: str = Field(..., alias="rawText")
    student_answer: str | None = Field(None, alias="studentAnswer")
    correct_answer: str | None = Field(None, alias="correctAnswer")
    error_type: str | None = Field(None, alias="errorType")
    error_note: str | None = Field(None, alias="errorNote")
    point_ids: List[str] = Field([], alias="pointIds")
    # D48 两正交维度 + D49 来源考试
    error_cause: str | None = Field(None, alias="errorCause")
    intent: str | None = Field(None, alias="intent")
    source_exam_id: str | None = Field(None, alias="sourceExamId")
    # 整理状态（契约 v1.26.0）：可省略；省略时按「有错因或意图 → organized，否则 raw」
    # 落库。显式 organized 须已有错因或意图（服务端 400，见 routes 校验）。
    stage: str | None = Field(None, alias="stage")
    # 可选原图附件：只传本人 key（POST /f/media 返回），不得传字节/外部 URL。
    # 保存前服务端验证归属（非本人 403）与存在性（不存在 400）；原图删除后
    # 不影响题面文字与复习结果（D55），服务端不自动清图。
    media_key: str | None = Field(None, alias="mediaKey", max_length=512)


class ErrorRecordUpdate(APIModel):
    model_config = ConfigDict(populate_by_name=True)

    error_type: str | None = Field(None, alias="errorType")
    error_note: str | None = Field(None, alias="errorNote", max_length=4000)
    status: str | None = None
    point_ids: List[str] | None = Field(None, alias="pointIds")
    error_cause: str | None = Field(None, alias="errorCause")
    intent: str | None = Field(None, alias="intent")
    # 传 null 表示清除关联；用 model_fields_set 区分「没传」与「显式传 null」
    source_exam_id: str | None = Field(None, alias="sourceExamId")
    # 显式 organized 须在更新后仍有错因或明确意图（否则 400）；未传 stage 且改动
    # 错因/意图时以更新后的值推导；仅更新其它字段则保留原状态。
    stage: str | None = Field(None, alias="stage")


class LinkedPoint(APIModel):
    model_config = ConfigDict(populate_by_name=True)

    point_id: str = Field(..., alias="pointId")
    name: str | None = None
    confidence: float | None = None


class ErrorExplanationSnapshot(APIModel):
    """讲解快照（契约 v1.26.0，附录 C 1C）：用户明确保存的可见讲解纯文本。

    不含对话引用（D46：不以消息 ID 为唯一来源）、媒体数据或隐式上下文；
    展示时按不可信文本处理（前端转义是防线，后端只存纯文本）。
    """

    model_config = ConfigDict(populate_by_name=True)

    text: str = Field(..., min_length=1, max_length=8000)


class ErrorRecord(APIModel):
    model_config = ConfigDict(populate_by_name=True)

    error_id: str = Field(..., alias="errorId")
    subject: str
    raw_text: str = Field(..., alias="rawText")
    student_answer: str | None = Field(None, alias="studentAnswer")
    correct_answer: str | None = Field(None, alias="correctAnswer")
    error_type: str | None = Field(None, alias="errorType")
    error_note: str | None = Field(None, alias="errorNote")
    status: str
    points: List[LinkedPoint] = []
    created_at: str = Field(..., alias="createdAt")
    last_reviewed_at: str | None = Field(None, alias="lastReviewedAt")
    # D48 两正交维度 + D49 来源考试（均为可空；无错因 = star 题，不喂 mastery）
    error_cause: str | None = Field(None, alias="errorCause")
    intent: str | None = Field(None, alias="intent")
    source_exam_id: str | None = Field(None, alias="sourceExamId")
    # 整理状态（契约 v1.26.0）：老记录未存时按「有错因或意图 → organized，
    # 否则 raw」读时推导（推导在 routes._to_item，本 schema 只承载输出）。
    stage: str = "raw"
    # 可选原图附件 key；原图删除后不影响题面文字与复习结果（D55）
    media_key: str | None = Field(None, alias="mediaKey")
    explanation_snapshot: ErrorExplanationSnapshot | None = Field(
        None,
        alias="explanationSnapshot",
    )


class ErrorPhotoExtractRequest(APIModel):
    """拍照抽取题面草稿的请求（契约 v1.26.0 ErrorPhotoExtractRequest）。

    只传本人已上传的 media key；不得传图片字节或外部 URL。
    """

    model_config = ConfigDict(populate_by_name=True)

    media_key: str = Field(..., alias="mediaKey", min_length=1, max_length=512)


class ErrorPhotoExtraction(APIModel):
    """抽取结果（契约 v1.26.0）：可校对的草稿或无法识别的说明。不落库。"""

    model_config = ConfigDict(populate_by_name=True)

    status: str  # ready / needs_retake（服务端校验后只会是这两个值）
    raw_text: str | None = Field(
        None, alias="rawText", max_length=4000,
        description="ready 时为可编辑的非空题面草稿；needs_retake 时为 null。不作为标准答案。",
    )
    warnings: List[str] = Field(
        default_factory=list,
        description="待人工核对的公式、图形或重新拍摄提示；最多 5 条，每条 ≤200 字。",
    )


class ErrorBookList(APIModel):
    model_config = ConfigDict(populate_by_name=True)

    items: List[ErrorRecord]
    pagination: dict


class ErrorRecordDeleted(APIModel):
    model_config = ConfigDict(populate_by_name=True)

    deleted: bool
    error_id: str = Field(..., alias="errorId")


class ReviewSubmit(APIModel):
    model_config = ConfigDict(populate_by_name=True)

    recall_correct: bool = Field(..., alias="recallCorrect")
    # v1.27.0：可选以兼容既有客户端（新全屏流程必传）。小写 UUID v4——
    # 同一用户、同一题、同一 ID 与评分重试返回原结果（不再写日志或重算）；
    # 同用户复用 ID 但题目或评分不同 → 409 REVIEW_ATTEMPT_CONFLICT。
    review_attempt_id: str | None = Field(
        None,
        alias="reviewAttemptId",
        min_length=36,
        max_length=36,
        pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
        description="小写 UUID v4；每道题的一次评分生成一次，同一次评分重试保持不变。",
    )


class ReviewResult(APIModel):
    model_config = ConfigDict(populate_by_name=True)

    correct: bool
    next_review_at: str = Field(..., alias="nextReviewAt")
    interval_days: int = Field(..., alias="intervalDays")


class ErrorReviewItem(APIModel):
    """复习批次的单题（契约 v1.27.0 ErrorReviewItem）。"""

    model_config = ConfigDict(populate_by_name=True)

    record: ErrorRecord
    due_date: str = Field(..., alias="dueDate", description="该题当前到期日（北京时间）")


class ErrorReviewBatch(APIModel):
    """复习批次（契约 v1.27.0 ErrorReviewBatch）。

    dueCount 是**同学科范围**的到期总数，不受 mode 或本轮 12 上限影响；
    不是 items 长度（前端据此显示「还剩 N 道」）。
    """

    model_config = ConfigDict(populate_by_name=True)

    items: List[ErrorReviewItem]
    due_count: int = Field(..., alias="dueCount", ge=0)
    as_of_date: str = Field(..., alias="asOfDate", description="本批计算基准的北京时间日期。")
