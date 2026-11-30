"""板块二错题本 API（PRD 12.3.2，契约 v1.5 错题本 5 条 + 复习 1 条；v1.26.0 增量）。

- GET    /error-book                    列表（subject/status 过滤，软删过滤）
- POST   /error-book                    录入（原文只本地；录入前敏感词检测；pointIds 直接关联；
                                        可选 stage / mediaKey——见 v1.26.0 段）
- GET    /error-book/{errorId}          详情
- PATCH  /error-book/{errorId}          改错因/状态/关联点/整理状态
- PUT    /error-book/{errorId}/explanation-snapshot   讲解快照（覆盖式，契约 v1.26.0）
- DELETE /error-book/{errorId}          软删（deleted_at）
- POST   /error-book/{errorId}/review   复习（recallCorrect → 更新间隔 + review log）

合规：rawText/studentAnswer/correctAnswer/errorNote 属 knowledge_raw，
永不出域；EgressGuard 黑名单独立校验，本模块不调用云端 LLM。
讲解快照同样只在本人未删记录上写纯文本，不调模型、不写主对话（附录 C 1C）。
"""
from __future__ import annotations

import hashlib
import uuid
from datetime import datetime, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import r2_storage
from database import get_db
from models.knowledge import (
    ErrorPoint as ErrorPointORM,
    ErrorRecord as ErrorRecordORM,
    KnowledgePoint as KnowledgePointORM,
    ReviewLog as ReviewLogORM,
)
from privacy_filter import contains_sensitive_info
from schemas.error_book import (
    ERROR_CAUSES,
    ERROR_INTENTS,
    ERROR_STAGES,
    ErrorBookList,
    ErrorExplanationSnapshot,
    ErrorRecord,
    ErrorRecordCreate,
    ErrorRecordDeleted,
    ErrorRecordUpdate,
    ErrorReviewBatch,
    ErrorReviewItem,
    LinkedPoint,
    ReviewResult,
    ReviewSubmit,
)
from schemas.user import User
from .deps import current_user
from .f_media import _assert_owner

logger = __import__("logging").getLogger(__name__)

router = APIRouter(prefix="/error-book", tags=["错题本"])

MAX_RAW_LEN = 4000  # PRD 12.3.2：raw_text ≤4000 字

# 艾宾浩斯间隔（回忆正确依次进入下一档；错误回到 1 天）
REVIEW_INTERVALS = [1, 2, 4, 7, 15]

#: 北京时间固定偏移（契约 v1.27.0：到期/回包均按北京时间自然日）
BEIJING_OFFSET = timedelta(hours=8)

#: 每轮最多题数（契约 v1.27.0 ErrorReviewBatch.items.maxItems）
REVIEW_BATCH_LIMIT = 12

#: 评分幂等冲突错误码（契约 v1.27.0 review 409）
REVIEW_ATTEMPT_CONFLICT = "REVIEW_ATTEMPT_CONFLICT"


def _utcnow() -> datetime:
    """当前 UTC naive 时间。独立函数是为了让测试能冻结时钟（跨午夜用例）。"""
    return datetime.utcnow()


def _beijing_date(utc_dt: datetime) -> "date":
    """UTC naive 时间 → 北京时间日期（契约：到期/回包均按北京时间自然日）。"""
    return (utc_dt + BEIJING_OFFSET).date()


def _next_interval(last: "ReviewLogORM | None", recall_correct: bool) -> int:
    """契约 v1.27.0 的间隔规则：首次评分一律 1 天；之后答对升级一档、答错回 1 天。

    ⚠️ 与 v1.26.0 及更早实现的行为差异：旧实现首次答对会直接进到 2 天档
    （`cur = last or 1` 再升一档）；契约明确「首次评分的间隔为 1 天」。
    老客户端不传 reviewAttemptId 也走这里的同一套规则（legacy 评分兼容）。
    """
    if last is None:
        return REVIEW_INTERVALS[0]
    if not recall_correct:
        return REVIEW_INTERVALS[0]
    cur = last.interval_days
    idx = REVIEW_INTERVALS.index(cur) if cur in REVIEW_INTERVALS else 0
    return REVIEW_INTERVALS[min(idx + 1, len(REVIEW_INTERVALS) - 1)]


def _attempt_log_id(user_id: str, attempt_id: str) -> str:
    """reviewAttemptId → 确定性 review log 主键（契约 v1.27.0，不改表方案）。

    不新增列、把幂等键承载在**现有 kb_review_logs 主键**上：
    - **用户范围**：user_id 参与哈希输入——不同用户即便用同一 UUID 也落到不同主键，
      不存在跨用户混叠；同用户复用同一 ID 才可能命中既有行；
    - **确定性**：同一 (user_id, attempt_id) 永远映射同一主键——重试/并发都落到
      同一行，靠主键唯一性而非进程内缓存来保证「只写一条」；
    - **碰撞可控**：sha256 取前 32 hex（128 bit）。生日界下 n 条记录碰撞概率约
      n²/2^129；pilot 单目数量级约 1e4 条 → 概率 < 1e-30。即便真碰撞，唯一性
      约束会让写入失败并走「冲突重读」路径，不会静默覆盖别人的记录。

    ``rva_`` 前缀标记「attempt 派生 id」（legacy 随机 id 保持 ``rvl_``，同表共存）。
    """
    digest = hashlib.sha256(f"{user_id}:{attempt_id}".encode("utf-8")).hexdigest()[:32]
    return f"rva_{digest}"


def _replay_or_conflict(
    existing: ReviewLogORM,
    error_id: str,
    payload: ReviewSubmit,
    user_id: str,
) -> ReviewResult:
    """同 attemptId 命中既有日志：一致则**重放原结果**，不一致则 409。

    重放结果必须与首次提交完全一致（契约「按提交时刻稳定回包」）：
    nextReviewAt 用既有日志的 reviewed_at（首次提交时刻）按北京时间自然日 +
    interval_days 重算——不用「现在」，否则隔天重试会得到不同的日期。
    """
    if (
        existing.error_id == error_id
        and existing.user_id == user_id
        and existing.recall_correct == payload.recall_correct
    ):
        next_at = (
            _beijing_date(existing.reviewed_at) + timedelta(days=existing.interval_days)
        ).isoformat()
        return ReviewResult(
            correct=existing.recall_correct,
            nextReviewAt=next_at,
            intervalDays=existing.interval_days,
        )
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "code": REVIEW_ATTEMPT_CONFLICT,
            "message": "同一评分 ID 已用于不同的题目或评分结果",
            "field": "reviewAttemptId",
        },
    )


def _gen(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _derive_stage(error_cause: str | None, intent: str | None) -> str:
    """整理状态读时推导（契约 v1.26.0 ErrorRecord.stage）：有错因或意图 → organized。

    ⚠️ stage 不参与 D48 掌握度归因：mastery 仍只看 error_cause（附录 C D48 行），
    本函数的输出只用于展示与录入默认值，绝不当 mastery 输入。
    """
    return "organized" if (error_cause is not None or intent is not None) else "raw"


def _validate_stage(stage: str | None, error_cause: str | None, intent: str | None) -> None:
    """显式 stage 的合法性（契约：显式 organized 须已有错因或意图）。

    - 非法枚举值 → 400；显式 organized 但无错因且无意图 → 400（否则「整理好」
      状态会被用来伪装成已完成录入，复习列表里出现看起来可复习实际没题面的条目）；
    - 显式 raw 不拦：把一条有错因的题标回 raw 是用户自由（状态不限制任何行为）。
    """
    if stage is None:
        return
    if stage not in ERROR_STAGES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "VALIDATION_FAILED",
                "message": f"stage 取值非法，可选：{'、'.join(ERROR_STAGES)}",
                "field": "stage",
            },
        )
    if stage == "organized" and error_cause is None and intent is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "VALIDATION_FAILED",
                "message": "标记为 organized 前请先补充错因或意图",
                "field": "stage",
            },
        )


def _validate_media_key(key: str | None, user_id: str, db: Session) -> None:
    """录入/更新时的原图附件校验（契约 v1.26.0：保存前验证归属与存在性）。

    - 归属：与 GET/DELETE /f/media 同一套 `_assert_owner`（非本人 403，
      不泄露 key 是否存在；越权请求不触达 R2）；
    - 存在性：R2 读取验证（不存在/已删 400；R2 未配置 503——部署问题不该
      被伪装成用户输入错误）。
    """
    if key is None:
        return
    _assert_owner(key, user_id)
    try:
        r2_storage.get_object(key)
    except r2_storage.R2NotConfigured as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "R2_NOT_CONFIGURED", "message": "对象存储未配置，请联系管理员"},
        ) from e
    except r2_storage.R2Error as e:
        if e.status == 404:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={
                    "code": "VALIDATION_FAILED",
                    "message": "原图不存在或已被删除，请重新上传后再保存",
                    "field": "mediaKey",
                },
            ) from e
        logger.warning("[ERROR_BOOK] mediaKey 存在性检查失败 user=%s key=%s: %s", user_id, key, e)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "STORAGE_FAILED", "message": "图片读取失败，请稍后再试"},
        ) from e


def _to_item(row: ErrorRecordORM, db: Session) -> dict:
    pts = db.execute(
        select(ErrorPointORM, KnowledgePointORM)
        .join(KnowledgePointORM, KnowledgePointORM.id == ErrorPointORM.point_id)
        .where(ErrorPointORM.error_id == row.id)
    ).all()
    snapshot = None
    if row.explanation_snapshot_text:
        snapshot = ErrorExplanationSnapshot(text=row.explanation_snapshot_text).model_dump(
            by_alias=True
        )
    return {
        "errorId": row.id,
        "subject": row.subject,
        "rawText": row.raw_text,
        "studentAnswer": row.student_answer,
        "correctAnswer": row.correct_answer,
        "errorType": row.error_type,
        "errorNote": row.error_note,
        "status": row.status,
        "points": [
            LinkedPoint.model_validate(
                {"pointId": p.id, "name": p.name, "confidence": e.confidence}
            ).model_dump(by_alias=True)
            for e, p in pts
        ],
        "createdAt": row.created_at.isoformat() if row.created_at else None,
        "lastReviewedAt": row.last_reviewed_at.isoformat() if row.last_reviewed_at else None,
        # D48 两正交维度：errorCause（结构化错因）/ intent（主观意图）
        # 无错因即 star 题——照样在题本里、照样复习，但不喂 mastery。
        "errorCause": row.error_cause,
        "intent": row.intent,
        "sourceExamId": row.source_exam_id,
        # 整理状态（v1.26.0）：落库值优先；老记录（NULL）读时推导
        "stage": row.stage if row.stage in ERROR_STAGES else _derive_stage(row.error_cause, row.intent),
        # 可选原图附件（v1.26.0）：只回引用；原图是否已删不影响本题展示（D55）
        "mediaKey": row.media_key,
        "explanationSnapshot": snapshot,
    }


def _validate_dimensions(error_cause: str | None, intent: str | None) -> None:
    """校验 D48 两维度取值（契约 ErrorCause / ErrorIntent 枚举）。

    非法值直接 400，不静默丢弃——静默丢弃会让「用户以为存了错因、其实没存」，
    进而导致 mastery 少算样本，这种偏差事后极难排查。
    """
    if error_cause is not None and error_cause not in ERROR_CAUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "VALIDATION_FAILED",
                "message": f"errorCause 取值非法，可选：{'、'.join(ERROR_CAUSES)}",
                "field": "errorCause",
            },
        )
    if intent is not None and intent not in ERROR_INTENTS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "VALIDATION_FAILED",
                "message": f"intent 取值非法，可选：{'、'.join(ERROR_INTENTS)}",
                "field": "intent",
            },
        )


def _check_sensitive(payload: ErrorRecordCreate) -> None:
    """录入前敏感词检测（PRD 12.10 / gap §3.2）：命中阻断，不静默脱敏。"""
    for field, value in (
        ("rawText", payload.raw_text),
        ("errorNote", payload.error_note),
    ):
        if value:
            hit, names = contains_sensitive_info(value)
            if hit:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "code": "VALIDATION_FAILED",
                        "message": f"文本可能含敏感信息（{'、'.join(names)}），请去除后再提交",
                        "field": field,
                    },
                )


@router.get("", response_model=ErrorBookList, summary="错题列表")
def list_errors(
    subject: str | None = None,
    status_filter: str | None = Query(None, alias="status"),
    error_cause: str | None = Query(None, alias="errorCause"),
    intent: str | None = Query(None, alias="intent"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=50),
    db: Session = Depends(get_db),
    _user: User = Depends(current_user),
) -> ErrorBookList:
    """题本列表。D48 两维度可按错因 / 意图单独或组合筛选（两维度正交，组合是「且」）。"""
    if error_cause is not None and error_cause not in ERROR_CAUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "VALIDATION_FAILED",
                "message": f"errorCause 取值非法，可选：{'、'.join(ERROR_CAUSES)}",
                "field": "errorCause",
            },
        )
    if intent is not None and intent not in ERROR_INTENTS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "VALIDATION_FAILED",
                "message": f"intent 取值非法，可选：{'、'.join(ERROR_INTENTS)}",
                "field": "intent",
            },
        )

    q = select(ErrorRecordORM).where(
        ErrorRecordORM.user_id == _user.user_id,
        ErrorRecordORM.deleted_at.is_(None),
    )
    if subject:
        q = q.where(ErrorRecordORM.subject == subject)
    if status_filter:
        q = q.where(ErrorRecordORM.status == status_filter)
    if error_cause:
        q = q.where(ErrorRecordORM.error_cause == error_cause)
    if intent:
        q = q.where(ErrorRecordORM.intent == intent)

    total = db.execute(
        select(func.count()).select_from(q.subquery())
    ).scalar_one()
    rows = db.execute(
        q.order_by(ErrorRecordORM.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    ).scalars().all()
    return ErrorBookList(
        items=[ErrorRecord.model_validate(_to_item(r, db)) for r in rows],
        pagination={"page": page, "pageSize": page_size, "total": total},
    )


@router.post(
    "",
    response_model=ErrorRecord,
    status_code=status.HTTP_201_CREATED,
    summary="错题录入（原文不出域）",
)
def create_error(
    payload: ErrorRecordCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    _user: User = Depends(current_user),
) -> ErrorRecord:
    if len(payload.raw_text) > MAX_RAW_LEN:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "KB_TEXT_TOO_LONG", "message": "错题文本过长，请精简到 4000 字以内", "field": "rawText"},
        )
    _check_sensitive(payload)
    _validate_dimensions(payload.error_cause, payload.intent)
    # v1.26.0：显式 organized 须已有错因或意图；省略时按推导值落库
    _validate_stage(payload.stage, payload.error_cause, payload.intent)
    # v1.26.0：原图附件保存前验证归属（403）与存在性（400）——在写库之前做，
    # 失败即整次录入失败，不留半截记录
    _validate_media_key(payload.media_key, _user.user_id, db)

    err = ErrorRecordORM(
        id=_gen("err"),
        user_id=_user.user_id,
        subject=payload.subject,
        raw_text=payload.raw_text,
        student_answer=payload.student_answer,
        correct_answer=payload.correct_answer,
        error_type=payload.error_type,
        error_note=payload.error_note,
        status="open",
        # D48 两正交维度 + D49 来源考试（sourceExamId 不校验考试是否存在——
        # exams 属 C 板块，跨板块不读别人的表；只存 ID，由 C 侧接口负责展示）
        error_cause=payload.error_cause,
        intent=payload.intent,
        source_exam_id=payload.source_exam_id,
        # v1.26.0：stage 省略时按「有错因或意图 → organized，否则 raw」落库；
        # mediaKey 只存引用（归属/存在性已在上方验证）
        stage=payload.stage if payload.stage is not None else _derive_stage(payload.error_cause, payload.intent),
        media_key=payload.media_key,
    )
    db.add(err)
    db.flush()

    # 有错因才算「错题」：无错因（star 题）也要关联知识点，但不喂 mastery（D48）
    has_cause = payload.error_cause is not None

    for pid in payload.point_ids or []:
        if db.get(KnowledgePointORM, pid) is not None:
            db.add(ErrorPointORM(id=_gen("erp"), error_id=err.id, point_id=pid, confidence=1.0))

    db.commit()

    # 触发式 mastery 重算（PRD 12.3.4）：只有「有错因」的才重算
    # （gather_inputs 侧还有一层同样的过滤，这里是省掉无意义的计算）
    if has_cause:
        from .mastery import recompute_and_store
        for pid in payload.point_ids or []:
            recompute_and_store(db, _user.user_id, pid)
        db.commit()

    # 异步 embedding + 候选知识点匹配（v2.1-B6；embed off 时任务为空操作）
    background_tasks.add_task(_async_embed_error, err.id)

    return ErrorRecord.model_validate(_to_item(err, db))


def _async_embed_error(error_id: str) -> None:
    """后台任务：对错题原文做 embedding 并写 kb_embeddings 引用 + 向量索引。

    **强制本地模型**（source=EMBED_SRC_USER）——错题原文永不出域（PRD 12.6）。
    本地模型不可用即静默降级（宁缺毋滥、不造数，D34）：录入已成功，匹配走
    name_fuzzy，不阻断。绝不用 KB_EMBED_MODE=api 把错题原文发出去。
    """
    from database import SessionLocal
    from embedding_service import (
        EMBED_SRC_USER,
        embed_mode_for,
        embed_text,
        user_content_api_opt_in,
    )
    from models.knowledge import EmbeddingRef as EmbedRef

    db = SessionLocal()
    try:
        row = db.get(ErrorRecordORM, error_id)
        if row is None:
            return
        # D41：只有该用户在设置里显式 opt-in，用户内容才可能跟随 KB_EMBED_MODE=api 出域；
        # 默认（含无 settings 行）恒为 local。**本地失败也不会改走 api**（宁缺毋滥，D34）。
        opt_in = user_content_api_opt_in(db, row.user_id)
        mode = embed_mode_for(EMBED_SRC_USER, user_api_opt_in=opt_in)
        if mode == "off":
            return
        vec = embed_text(row.raw_text, source=EMBED_SRC_USER, user_api_opt_in=opt_in)
        if vec is None:
            return
        ref_id = _gen("ve")
        db.add(EmbedRef(
            vector_id=ref_id, ref_type="error", ref_id=error_id,
            model=mode, dim=len(vec),
        ))
        row.vector_id = ref_id
        db.commit()
        # 向量本体入本地 FAISS 索引（引用表不含向量，落盘才能检索）。
        # 🔴 必须写用户独立命名空间（store="user"）：错题原文属用户内容，
        # 写进 KB 共享索引会污染生产检索（2026-10-06 开关冲突案 · 方案 B 物理隔离）。
        from vector_store import STORE_USER
        from vector_store import add as vector_add

        vector_add(vec, ref_id, "error", error_id, mode, len(vec), store=STORE_USER)
    except Exception as e:  # noqa: BLE001
        logger.warning("[ERROR_BOOK] 异步 embedding 失败: %s", e)
    finally:
        db.close()


@router.get(
    "/review-batch",
    response_model=ErrorReviewBatch,
    summary="获取今日到期或主动加练队列（契约 v1.27.0）",
)
def get_review_batch(
    mode: str = Query(..., description="today=今日到期；extra=主动加练"),
    subject: str | None = None,
    db: Session = Depends(get_db),
    _user: User = Depends(current_user),
) -> ErrorReviewBatch:
    """只读批次：不创建会话、不写复习记录。

    ⚠️ 本路由**必须在** ``/{error_id}`` 之前注册：否则 ``review-batch`` 会被
    当成 error_id 吃掉（FastAPI 按注册顺序匹配固定段优先）。

    规则（契约 v1.27.0 description 逐条）：
    - 只取本人未删除、status=open 的题；**不按整理状态（stage）、错因或意图过滤**
      ——raw 题照常进队列（整理状态不限制复习）；
    - 到期日按**北京时间自然日**：未复习题 = 录入次日；已复习题 = 最新有效
      复习日志的北京日期 + intervalDays；相同日志时间按日志 ID 降序破平（确定性）；
    - today：仅到期日 ≤ 今日；先到期者优先，同日按创建时间再按题 ID 升序；
    - extra：先到期题 → 未复习题 → 其他题，各组沿用相同稳定排序；
    - 每轮最多 12 道且同题只出现一次；dueCount 是**同学科范围**到期总数，
      不受 mode 与上限影响。
    """
    if mode not in ("today", "extra"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={
                "code": "VALIDATION_FAILED",
                "message": "mode 仅支持 today / extra",
                "field": "mode",
            },
        )

    today = _beijing_date(_utcnow())

    q = select(ErrorRecordORM).where(
        ErrorRecordORM.user_id == _user.user_id,
        ErrorRecordORM.deleted_at.is_(None),
        ErrorRecordORM.status == "open",
    )
    if subject:
        q = q.where(ErrorRecordORM.subject == subject)
    rows = db.execute(q).scalars().all()

    # 每题最新有效复习日志：reviewed_at 降序，相同时间按日志 ID 降序破平
    latest_log: dict[str, ReviewLogORM] = {}
    if rows:
        ids = [r.id for r in rows]
        logs = db.execute(
            select(ReviewLogORM)
            .where(
                ReviewLogORM.error_id.in_(ids),
                ReviewLogORM.user_id == _user.user_id,
            )
            .order_by(ReviewLogORM.reviewed_at.desc(), ReviewLogORM.id.desc())
        ).scalars().all()
        for log in logs:
            # 已按 (reviewed_at desc, id desc) 排序：每题首次出现即最新
            latest_log.setdefault(log.error_id, log)

    def due_of(r: ErrorRecordORM) -> "date":
        log = latest_log.get(r.id)
        if log is not None:
            return _beijing_date(log.reviewed_at) + timedelta(days=log.interval_days)
        # 未复习：录入次日首次到期（北京时间）
        return _beijing_date(r.created_at) + timedelta(days=1)

    entries = [(r, due_of(r)) for r in rows]
    due_entries = [(r, d) for r, d in entries if d <= today]
    due_count = len(due_entries)  # 同学科范围到期总数（不受 mode/上限影响）

    def sort_key(entry) -> tuple:
        r, due = entry
        # 契约：先到期者优先，同日按创建时间再按题 ID 升序
        return (due, r.created_at, r.id)

    if mode == "today":
        selected = sorted(due_entries, key=sort_key)[:REVIEW_BATCH_LIMIT]
    else:
        due_sorted = sorted(due_entries, key=sort_key)
        never_reviewed = sorted(
            [(r, d) for r, d in entries if r.id not in latest_log and d > today],
            key=sort_key,
        )
        others = sorted(
            [(r, d) for r, d in entries if r.id in latest_log and d > today],
            key=sort_key,
        )
        selected = (due_sorted + never_reviewed + others)[:REVIEW_BATCH_LIMIT]

    return ErrorReviewBatch(
        items=[
            ErrorReviewItem(
                record=ErrorRecord.model_validate(_to_item(r, db)),
                due_date=due.isoformat(),
            )
            for r, due in selected
        ],
        due_count=due_count,
        as_of_date=today.isoformat(),
    )


@router.get("/{error_id}", response_model=ErrorRecord, summary="错题详情")
def get_error(
    error_id: str,
    db: Session = Depends(get_db),
    _user: User = Depends(current_user),
) -> ErrorRecord:
    row = db.get(ErrorRecordORM, error_id)
    if row is None or row.user_id != _user.user_id or row.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "RESOURCE_NOT_FOUND", "message": "错题不存在"},
        )
    return ErrorRecord.model_validate(_to_item(row, db))


@router.patch("/{error_id}", response_model=ErrorRecord, summary="更新错题")
def update_error(
    error_id: str,
    payload: ErrorRecordUpdate,
    db: Session = Depends(get_db),
    _user: User = Depends(current_user),
) -> ErrorRecord:
    row = db.get(ErrorRecordORM, error_id)
    if row is None or row.user_id != _user.user_id or row.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "RESOURCE_NOT_FOUND", "message": "错题不存在"},
        )
    _validate_dimensions(payload.error_cause, payload.intent)

    if payload.error_type is not None:
        row.error_type = payload.error_type
    if payload.error_note is not None:
        row.error_note = payload.error_note
    # D48 两维度：契约里 errorCause/intent 不支持传 null 清除（只有 sourceExamId 支持），
    # 故这里仅在「传了非空值」时更新。
    if payload.error_cause is not None:
        row.error_cause = payload.error_cause
    if payload.intent is not None:
        row.intent = payload.intent
    if "source_exam_id" in payload.model_fields_set:
        row.source_exam_id = payload.source_exam_id  # 显式 null = 清除关联
    if payload.status is not None:
        if payload.status not in ("open", "resolved"):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail={"code": "VALIDATION_FAILED", "message": "status 仅支持 open/resolved", "field": "status"},
            )
        row.status = payload.status
    if payload.point_ids is not None:
        db.execute(ErrorPointORM.__table__.delete().where(ErrorPointORM.error_id == error_id))
        for pid in payload.point_ids:
            if db.get(KnowledgePointORM, pid) is not None:
                db.add(ErrorPointORM(id=_gen("erp"), error_id=error_id, point_id=pid, confidence=1.0))
    # v1.26.0 整理状态（契约 ErrorRecordUpdate.stage）：
    # - 未传 stage 且本次改动错因/意图 → 以更新后的值重新推导；
    # - 仅更新其它字段 → 保留原状态（老记录 NULL 继续读时推导）；
    # - 显式 stage → 校验「organized 须更新后仍有错因或意图」后落库。
    # 整理状态不改变复习资格、不进 mastery 公式（D48）。
    if "stage" in payload.model_fields_set:
        _validate_stage(payload.stage, row.error_cause, row.intent)
        row.stage = payload.stage
    elif payload.error_cause is not None or payload.intent is not None:
        # 上面两行刚按「非空才更新」改过 error_cause/intent，此处以行上现值推导
        row.stage = _derive_stage(row.error_cause, row.intent)
    # 契约 v1.26.0 的 ErrorRecordUpdate 未定义 mediaKey（附件只在录入时设置）——
    # 不超范围实现换图；原图删除后不影响题面与复习（D55），服务端不自动清图。
    db.commit()

    # 只有「有错因」的才喂 mastery（D48）：无错因的 star 题不触发重算
    if row.error_cause is not None:
        from .mastery import recompute_and_store
        for ep in db.execute(
            select(ErrorPointORM.point_id).where(ErrorPointORM.error_id == error_id)
        ).all():
            recompute_and_store(db, _user.user_id, ep[0])
        db.commit()

    return ErrorRecord.model_validate(_to_item(row, db))


@router.put(
    "/{error_id}/explanation-snapshot",
    response_model=ErrorRecord,
    summary="保存或替换一道题的讲解快照（契约 v1.26.0）",
)
def save_explanation_snapshot(
    error_id: str,
    payload: ErrorExplanationSnapshot,
    db: Session = Depends(get_db),
    _user: User = Depends(current_user),
) -> ErrorRecord:
    """附录 C 1C：题本里可带题问 AI，答案**存快照**归进题本。

    - **用户发起**：只有用户明确保存当前可见的 AI 回答才调用；服务端不代存；
    - **只存可见纯文本**：调用方传展示用文本，不传对话消息 ID（D46：消息 30 天
      TTL 后引用成死链）、不传媒体数据或隐式上下文；后端不再把快照送任何模型；
    - **覆盖不追加**：同一道题只保留一份快照，重复保存直接替换旧文本；
    - **不调模型、不写主对话**：本端点只做一次带归属校验的 UPDATE；
    - **随题本删除**：快照列随 kb_errors 行存在——软删后随记录一起不可查，
      物理删除（若有）自然一并消失，无需额外清理任务。

    敏感词阻断刻意不做（PRD 12.10 只约束「录入」的 rawText/errorNote）：快照是
    用户自己确认保存的 AI 回答文本，展示时由前端按不可信文本处理；契约本端点
    的 400 只有形状校验（text 1-8000，pydantic → 统一 VALIDATION_FAILED）。
    """
    row = db.get(ErrorRecordORM, error_id)
    if row is None or row.user_id != _user.user_id or row.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "RESOURCE_NOT_FOUND", "message": "错题不存在"},
        )
    row.explanation_snapshot_text = payload.text  # 覆盖，不追加
    db.commit()
    return ErrorRecord.model_validate(_to_item(row, db))


@router.delete("/{error_id}", response_model=ErrorRecordDeleted, summary="软删错题")
def delete_error(
    error_id: str,
    db: Session = Depends(get_db),
    _user: User = Depends(current_user),
) -> ErrorRecordDeleted:
    row = db.get(ErrorRecordORM, error_id)
    if row is None or row.user_id != _user.user_id or row.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "RESOURCE_NOT_FOUND", "message": "错题不存在"},
        )
    row.deleted_at = datetime.utcnow()
    db.commit()
    return ErrorRecordDeleted(deleted=True, error_id=error_id)


@router.post("/{error_id}/review", response_model=ReviewResult, summary="提交复习结果")
def review_error(
    error_id: str,
    payload: ReviewSubmit,
    db: Session = Depends(get_db),
    _user: User = Depends(current_user),
) -> ReviewResult:
    """提交单题评分（契约 v1.27.0：可安全重试的幂等评分）。

    - **间隔规则**：首次一律 1 天；之后答对升级一档（1/2/4/7/15，15 封顶），
      答错回到 1 天。nextReviewAt 按北京时间自然日；
    - **幂等（reviewAttemptId 可选）**：同一用户 + 同一题 + 同一 ID + 同一评分
      重试 → 返回原结果（不再写日志或重算）；同用户复用 ID 但题目或评分不同
      → 409 ``REVIEW_ATTEMPT_CONFLICT``；并发同键只落一条（主键唯一性 +
      IntegrityError 后重读）；
    - **同事务**：review log、last_reviewed_at 与 mastery 派生更新整体成功或
      失败——中途异常全部回滚，不会留下「写了日志但 mastery 没算」的半态；
    - 题本归属优先校验（404 先于 409/幂等判定）。
    """
    row = db.get(ErrorRecordORM, error_id)
    if row is None or row.user_id != _user.user_id or row.deleted_at is not None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail={"code": "RESOURCE_NOT_FOUND", "message": "错题不存在"},
        )

    # ---- 幂等前置：attemptId 命中既有日志则重放/409（必须在写任何东西之前）----
    deterministic_id: str | None = None
    if payload.review_attempt_id is not None:
        deterministic_id = _attempt_log_id(_user.user_id, payload.review_attempt_id)
        existing = db.get(ReviewLogORM, deterministic_id)
        if existing is not None:
            return _replay_or_conflict(existing, error_id, payload, _user.user_id)

    # 最新有效复习日志：reviewed_at 降序，相同时间按日志 ID 降序破平（确定性）
    last = db.execute(
        select(ReviewLogORM)
        .where(
            ReviewLogORM.error_id == error_id,
            ReviewLogORM.user_id == _user.user_id,
        )
        .order_by(ReviewLogORM.reviewed_at.desc(), ReviewLogORM.id.desc())
        .limit(1)
    ).scalars().first()

    next_interval = _next_interval(last, payload.recall_correct)
    now_utc = _utcnow()

    log = ReviewLogORM(
        # 有 attemptId 时用确定性主键（与用户命名空间绑定）；legacy 保持随机 id
        id=deterministic_id or _gen("rvl"),
        error_id=error_id,
        user_id=_user.user_id,
        recall_correct=payload.recall_correct,
        interval_days=next_interval,
        reviewed_at=now_utc,
    )
    db.add(log)
    row.last_reviewed_at = now_utc

    # 🔴 同事务：log + last_reviewed_at + mastery 一次 commit。
    # star 题（无错因）也走艾宾浩斯队列，但不喂 mastery（D48）。
    try:
        db.flush()  # 让本次 log 进入同事务内的查询（mastery 输入要读到它）
        if row.error_cause is not None:
            from .mastery import recompute_and_store

            for ep in db.execute(
                select(ErrorPointORM.point_id).where(ErrorPointORM.error_id == error_id)
            ).all():
                recompute_and_store(db, _user.user_id, ep[0])
        db.commit()
    except IntegrityError:
        # 并发同键：另一请求已先写入同一确定性主键。回滚本次（含派生写）后
        # **重读既有行**——一致则重放原结果，不一致则 409（契约并发语义）。
        db.rollback()
        if deterministic_id is None:
            raise
        existing = db.get(ReviewLogORM, deterministic_id)
        if existing is None:
            raise
        return _replay_or_conflict(existing, error_id, payload, _user.user_id)

    next_at = (_beijing_date(now_utc) + timedelta(days=next_interval)).isoformat()
    return ReviewResult(
        correct=payload.recall_correct,
        nextReviewAt=next_at,
        intervalDays=next_interval,
    )
