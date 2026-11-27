"""F 板块：用户上传的题目图片（多模态拍题的最小入口）。

## 范围（lead-1 定的「先做最小可用」）

只打通 **上传 -> 存储 -> 取回 -> 删除** 这条链路，不做图像识别（那是二期）。
存储用 Cloudflare R2 私有桶 ``epoch-x``，后端做 S3 SigV4 代理。

## 架构：服务端代理（架构 A，lead-1 裁定）

    前端 --POST raw bytes--> 后端 --PUT SigV4--> R2
    前端<--GET 二进制----  后端 --GET SigV4--> R2
    前端 --DELETE--------> 后端 --DELETE SigV4-> R2

删除是 v1.11.0 补的：v1.10.0 只有上传/取回，用户清掉面板上的图片后字节仍留在桶里，
「撤回即删除」在用户上传的图片上落不了地。

不用「浏览器直传 + 预签名 URL」的理由（lead-1 采纳并补充）：
1. 不需要给 R2 配 CORS（实测该桶 CORS 未配置）；
2. **合规更安全**：题目图片是用户数据，走后端可控；直传等于把签名 URL 交给前端。

## 为什么收 raw body 而不是 multipart

``backend/pyproject.toml`` 里**没有 python-multipart**，写 ``File(...)`` / ``UploadFile``
会让 FastAPI 在**启动时直接报错**（不是运行时报）。所以这里收 ``application/octet-stream``
的原始字节，零新依赖。前端相应地用 ``fetch`` + ArrayBuffer 直发。

## 为什么这个文件里是 async def（偏离项目「一律同步 def」惯例）

Starlette 的 ``request.body()`` 是协程，读原始 body **只能**在 async 函数里 await。
阻塞部分（urllib 调 R2）用 ``asyncio.to_thread`` 丢进线程，不阻塞事件循环。
这是必要且唯一的例外，故在此说明。

## ⚠️ 安全性：key 绝不能让调用方控制

R2 桶里同时有生产向量索引（``embeddings.index`` / ``refs.json``）与用户图片。
若 key 由请求方指定，传 ``key=embeddings.index`` 就能**覆盖生产检索索引**。
所以：

- 上传时 key **由服务端生成**：``user/{userId}/{uuid}{扩展名}``；
- 取回时**校验归属**：key 必须以 ``user/{当前 userId}/`` 开头，否则 403。
"""
from __future__ import annotations

import asyncio
import logging
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from database import get_db
from egress_gate import EGRESS_CONFIRM_HEADER, is_confirmed, require_egress_consent
import r2_storage
from r2_sigv4 import SigV4Error
from schemas.common import APIModel
from schemas.error_book import ErrorPhotoExtraction, ErrorPhotoExtractRequest
from schemas.media_summary import MediaSummary
from schemas.user import User
from media_summary import MediaSummaryError, summarize_media
from error_book_extract import ErrorBookExtractError, extract_error_question
from .deps import current_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/f/media", tags=["F 板块·媒体"])
# 题本拍照抽取（契约 v1.26.0）：前缀 /f/error-book 与上面的 /f/media 不同，
# 但同属「F 板块视觉消费」链路——归属校验、A1 门控、取图错误分档全部复用
# 本文件的既有函数，故放在同一个模块里；路由本体见文件尾部。
error_book_router = APIRouter(prefix="/f/error-book", tags=["F 板块·媒体"])

# --- 上传约束（pilot 期够用，二期按需放开）---
MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5MB
USER_PREFIX = "user/"

# 只收图片。content type 由**魔数**二次校验，不只信请求头（请求头可伪造）。
# 魔数取各格式的固定文件头；够用且零依赖。
#
# 结构是「候选签名列表」，每个候选签名是若干 (偏移, 字节) 且**必须全部命中**。
# 两层语义不能混：
# - WebP 必须验两处 —— `RIFF` 是**容器**魔数，WAV/AVI 也以 RIFF 开头，
#   真实 WebP 的判定字样 `WEBP` 在第 8 字节。写成单前缀等于放行任意 RIFF 文件。
# - GIF 是两个**候选**（87a / 89a），命中任一即可，写成"全部命中"会把 GIF 全拒掉。
_ALLOWED_IMAGE_TYPES: dict[str, tuple[tuple[tuple[int, bytes], ...], ...]] = {
    "image/jpeg": (((0, b"\xff\xd8\xff"),),),
    "image/png": (((0, b"\x89PNG\r\n\x1a\n"),),),
    "image/webp": (((0, b"RIFF"), (8, b"WEBP")),),
    "image/gif": (((0, b"GIF87a"),), ((0, b"GIF89a"),)),
}
_EXT_BY_TYPE = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}


class MediaUploadResponse(APIModel):
    """上传成功后的回执。前端凭 mediaId/getUrl 取回。"""

    model_config = ConfigDict(populate_by_name=True)

    media_id: str = Field(..., alias="mediaId", description="服务端生成的媒体 ID")
    key: str = Field(..., description="R2 对象 key（user/{userId}/ 前缀）")
    content_type: str = Field(..., alias="contentType", description="图片 MIME")
    size: int = Field(..., description="字节数")
    get_url: str = Field(..., alias="getUrl", description="取回路径（相对 API 基址）")


def _sniff_image_type(body: bytes, declared: str) -> str:
    """用魔数判定图片类型；声明与实际不符即拒。

    为什么必须验：桶里是**用户数据**，不能让调用方把任意文件（可执行包、HTML——HTML
    存进去若被同源回显就成了存储型 XSS）当作图片塞进来。
    """
    normalized = (declared or "").split(";")[0].strip().lower()
    for ctype, signatures in _ALLOWED_IMAGE_TYPES.items():
        hit = any(
            all(body[off : off + len(mag)] == mag for off, mag in signature)
            for signature in signatures
        )
        if hit:
            if normalized and normalized != ctype:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail={
                        "code": "VALIDATION_FAILED",
                        "message": f"内容是 {ctype}，与声明的 {normalized} 不一致",
                        "field": "contentType",
                    },
                )
            return ctype
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail={
            "code": "VALIDATION_FAILED",
            "message": "只接受图片（jpeg/png/webp/gif）",
            "field": "contentType",
        },
    )


def _build_key(user_id: str, content_type: str) -> str:
    """生成**服务端**的 key。调用方无法影响除 userId 以外的任何部分。"""
    ext = _EXT_BY_TYPE[content_type]
    return f"{USER_PREFIX}{user_id}/{uuid.uuid4().hex}{ext}"


def _assert_owner(key: str, user_id: str) -> None:
    """取回前的归属校验：非本人的 key 一律 403。

    注意这里用 403 而不是 404：不泄露「该 key 是否存在」，同时语义正确
    （不是资源不存在，而是你无权访问）。
    """
    if not key.startswith(f"{USER_PREFIX}{user_id}/"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "FORBIDDEN", "message": "无权访问该媒体"},
        )
    # 二次防线：即使前缀对了，也不允许出现路径穿越片段
    if ".." in key or key.startswith("/"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail={"code": "FORBIDDEN", "message": "非法的媒体 key"},
        )


@router.post(
    "",
    response_model=MediaUploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="上传题目图片（raw body，非 multipart）",
)
async def upload_media(
    request: Request,
    user: User = Depends(current_user),
) -> MediaUploadResponse:
    """收原始字节 -> R2 私有桶。请求体直接是图片字节。

    ⚠️ 内容类型走 **`Content-Type` 请求头**（`request.headers.get("content-type")`），
    **不是 query 参数**。旧注释误写为「类型放 query」，与实现不符，会误导调用方。
    另注意该头**可伪造**，故类型还要经 `_sniff_image_type` 的**文件魔数二次校验**。
    """
    body = await request.body()

    if not body:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail={"code": "VALIDATION_FAILED", "message": "请求体为空", "field": "body"},
        )
    if len(body) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail={
                "code": "VALIDATION_FAILED",
                "message": f"图片超过上限 {MAX_UPLOAD_BYTES // (1024 * 1024)}MB",
                "field": "body",
            },
        )

    declared = request.headers.get("content-type", "")
    content_type = _sniff_image_type(body, declared)
    key = _build_key(user.user_id, content_type)

    try:
        await asyncio.to_thread(r2_storage.put_object, key, body, content_type)
    except r2_storage.R2NotConfigured as e:
        # 明确区分「没配」与「上游坏了」：前者是部署问题(503)，后者才是 502
        logger.error("[F-MEDIA] R2 未配置: %s", e)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "R2_NOT_CONFIGURED", "message": "对象存储未配置，请联系管理员"},
        ) from e
    except (r2_storage.R2Error, SigV4Error) as e:
        logger.warning("[F-MEDIA] 上传失败 user=%s key=%s: %s", user.user_id, key, e)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "STORAGE_FAILED", "message": "图片存储失败，请稍后再试"},
        ) from e

    logger.info("[F-MEDIA] 上传成功 user=%s key=%s size=%d", user.user_id, key, len(body))
    return MediaUploadResponse(
        mediaId=key.rsplit("/", 1)[-1].rsplit(".", 1)[0],
        key=key,
        contentType=content_type,
        size=len(body),
        getUrl=f"/f/media/{key}",
    )


@router.get(
    "/{key:path}",
    summary="取回题目图片（后端代理，二进制）",
)
async def get_media(key: str, user: User = Depends(current_user)) -> Response:
    """取回自己的图片。**只能取自己的**（归属校验见 _assert_owner）。"""
    _assert_owner(key, user.user_id)

    try:
        data, ctype = await asyncio.to_thread(r2_storage.get_object, key)
    except r2_storage.R2NotConfigured as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "R2_NOT_CONFIGURED", "message": "对象存储未配置，请联系管理员"},
        ) from e
    except r2_storage.R2Error as e:
        if e.status == 404:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "RESOURCE_NOT_FOUND", "message": "图片不存在"},
            ) from e
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "STORAGE_FAILED", "message": "图片读取失败，请稍后再试"},
        ) from e

    return Response(
        content=data,
        media_type=ctype,
        # 私有用户数据：禁止任何中间层/浏览器缓存复用
        headers={"Cache-Control": "private, no-store"},
    )


@router.delete(
    "/{key:path}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除自己上传的题目图片",
)
async def delete_media(key: str, user: User = Depends(current_user)) -> Response:
    """删除自己的图片。

    ## 为什么一律 204，不返回 404

    契约 openapi v1.11.0 把删除定为**幂等**：删自己的、删别人的（403）之外，
    「删一个本来就不存在的 key」也返回 204。理由与取舍写在契约的 description 里，
    这里只留实现要点：

    - **DELETE 按 HTTP 规范就该可安全重试**。最常见的失败不是「key 不存在」，
      而是「第一次删成功了、但响应在路上丢了」；此时重试必须仍报成功。
    - 要区分「不存在」就得先 HEAD 探测存在性 → 多一次网络往返 + TOCTOU 竞态窗口，
      而这个区分调用方其实用不上（为了重试正确性，它照样得把 404 当成功）。
    - 真的需要知道存不存在，先 ``GET``（它对不存在返回 404）——那才是正门。

    ## 鉴权与 GET 一致

    复用 :func:`_assert_owner`：非本人 key -> 403，路径穿越 -> 403，
    且这两类请求**不会触达 R2**（归属校验在最前面）。
    """
    _assert_owner(key, user.user_id)

    try:
        await asyncio.to_thread(r2_storage.delete_object, key)
    except r2_storage.R2NotConfigured as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "R2_NOT_CONFIGURED", "message": "对象存储未配置，请联系管理员"},
        ) from e
    except (r2_storage.R2Error, SigV4Error) as e:
        # 走到这里说明删除**真的没成功**（非幂等分支已经在 r2_storage 里归一掉了）
        logger.warning("[F-MEDIA] 删除失败 user=%s key=%s: %s", user.user_id, key, e)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "STORAGE_FAILED", "message": "图片删除失败，请稍后再试"},
        ) from e

    logger.info("[F-MEDIA] 删除成功 user=%s key=%s", user.user_id, key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------- #47 要点摘要（契约 v1.18.0） ----------

def _load_media_bytes_or_raise(key: str) -> tuple[bytes, str]:
    """按 key 取媒体字节，错误按契约分档（404 / 503 / 502）。

    summary 端点是同步 def（Starlette 自动丢线程池），不必像上传那样
    asyncio.to_thread；GET/DELETE 的 async 版本保留各自的内联映射不动——
    三个端点的业务错误码不同（STORAGE_FAILED / SUMMARY_FAILED），不强行合并。
    """
    try:
        return r2_storage.get_object(key)
    except r2_storage.R2NotConfigured as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail={"code": "R2_NOT_CONFIGURED", "message": "对象存储未配置，请联系管理员"},
        ) from e
    except r2_storage.R2Error as e:
        if e.status == 404:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail={"code": "RESOURCE_NOT_FOUND", "message": "图片不存在或已被删除"},
            ) from e
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "STORAGE_FAILED", "message": "图片读取失败，请稍后再试"},
        ) from e


@router.post(
    "/{key:path}/summary",
    response_model=MediaSummary,
    summary="上传照片的要点摘要（LLM 视觉，返回前脱敏，不落库）",
)
def summarize_media_endpoint(
    key: str,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    x_egress_confirm: str | None = Header(None, alias=EGRESS_CONFIRM_HEADER),
) -> MediaSummary:
    """#47（design 第 974 行 D55 欠账）：要点摘要可进收藏（走 privacy_filter）。

    返回的 summary **已过 privacy_filter.sanitize_text**（M5 门「摘要入库前脱敏」
    的落点在服务层源头）——调用方原样作为 snapshot.content 存收藏即可。
    摘要本身不落库；是否收藏由用户决定。
    """
    _assert_owner(key, user.user_id)

    # 合规门控（A1，2026-11-27 Skyer 复核）：开关关时要求一次性确认，
    # 确认后才取图送模型。见 docs/openapi.yaml v1.12.0 段与 v1.25.0 沿革。
    require_egress_consent(
        db,
        user.user_id,
        confirmed=is_confirmed(x_egress_confirm),
        scene="media_summary",
    )
    data, mime = _load_media_bytes_or_raise(key)
    try:
        summary, subject = summarize_media(data, mime, user.user_id)
    except MediaSummaryError as e:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "SUMMARY_FAILED", "message": str(e)},
        ) from e
    except r2_storage.R2Error as e:  # 防御：r2 层故障不该伪装成 LLM 失败
        logger.warning("[F-MEDIA] 摘要期间 R2 异常 user=%s key=%s: %s", user.user_id, key, e)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "STORAGE_FAILED", "message": "图片读取失败，请稍后再试"},
        ) from e
    return MediaSummary(summary=summary, subject=subject)

# ---------- 题本拍照抽取（契约 v1.26.0 / 附录 C 6：拍照录入改多模态实现） ----------

@error_book_router.post(
    "/extract",
    response_model=ErrorPhotoExtraction,
    summary="从已上传照片抽取一题的题面草稿（不自动入题本）",
)
def extract_error_book_photo(
    payload: ErrorPhotoExtractRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
    x_egress_confirm: str | None = Header(None, alias=EGRESS_CONFIRM_HEADER),
) -> ErrorPhotoExtraction:
    """草稿链路：归属 → A1 门控 → 取图 → 视觉抄录。**不落库、不建题本记录**。

    顺序刻意与 summary 端点一致：先 _assert_owner（403，越权不触达 R2/LLM）、
    再 require_egress_consent（428，未确认不取图）、最后才取图调模型
    （404 图已删 / 502 模型失败，均可恢复重试）。
    """
    _assert_owner(payload.media_key, user.user_id)
    require_egress_consent(
        db,
        user.user_id,
        confirmed=is_confirmed(x_egress_confirm),
        scene="error_book_extract",
    )
    data, mime = _load_media_bytes_or_raise(payload.media_key)
    try:
        return extract_error_question(data, mime, user.user_id)
    except ErrorBookExtractError as e:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "EXTRACT_FAILED", "message": str(e)},
        ) from e
    except r2_storage.R2Error as e:  # 防御：r2 层故障不该伪装成 LLM 失败
        logger.warning("[F-MEDIA] 题面抽取期间 R2 异常 user=%s key=%s: %s", user.user_id, payload.media_key, e)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail={"code": "STORAGE_FAILED", "message": "图片读取失败，请稍后再试"},
        ) from e
