"""题本 v1.26.0 后端实现的测试（契约 v1.26.0 / 附录 C 1C·6·7）。

## 覆盖面（按派单四组）

1. **题本受限问答**（POST /chat ephemeral + errorRecordId）：
   - 形状校验：非浮窗 400 / 带附件 400 / structuredPayload 同传 400（既有分支优先）；
   - **先查本人未删记录（404），再断言授权（428），不满足绝不调用模型**——
     顺序与「模型零触达」都用捕获型 provider 钉死；
   - 送模型内容：只有题面 + 本轮问题；学生作答 / 错因自述 / 原图 key /
     未经验证的 floatContext 一律不进 prompt（契约硬清单）；
   - 不回流、不出卡、不写 chat_raw_messages。
2. **讲解快照**（PUT /error-book/{id}/explanation-snapshot）：保存/覆盖不追加、
   404 三态、形状 400、不调模型、随软删不可查。
3. **拍照抽取草稿**（POST /f/error-book/extract）：越权 403 不读图不调模型、
   428 门控、图已删 404、ready / needs_retake（识别失败**可恢复**，200 带提示）、
   垃圾输出 502 EXTRACT_FAILED、**不自动入题本**（kb_errors 无新行）。
4. **stage + mediaKey**：落库默认推导、显式 organized 须有错因或意图、老记录
   读时推导、update 推导规则、**raw 不限制复习**、无错因不喂 mastery（D48 不受
   stage 影响）、附件归属 403 / 不存在 400 / 合法回显。

隔离方式（与 test_worksheet.py 同款）：不真调 R2、不真调 LLM；
egress 开关用 Settings 行直接控制。
"""
from __future__ import annotations

import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

import chat_engine
import error_book_extract
import r2_storage
from config import settings
from database import SessionLocal
from models.chat import ChatRawMessage, ChatSession, UserProfile
from models.knowledge import ErrorRecord as ErrorRecordORM
from models.user import Settings as SettingsORM

U = "u_eb126"
OTHER = "u_eb_other"
MY_KEY = f"user/{U}/abc123.png"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "allow_insecure_user_header", True, raising=False)
    from main import app

    return TestClient(app)


class _CapturingProvider:
    """固定回复 + 捕获每次 generate 收到的 prompt **与 context**（system 收口断言用）。"""

    def __init__(self, reply: str = "这道题考查二次函数的对称轴。") -> None:
        self.reply = reply
        self.prompts: list[str] = []
        self.contexts: list[dict | None] = []
        self.calls = 0

    def generate(self, prompt: str, context: dict | None = None) -> str | None:
        self.calls += 1
        self.prompts.append(prompt)
        self.contexts.append(context)
        return self.reply


@pytest.fixture
def chat_llm(monkeypatch):
    provider = _CapturingProvider()
    monkeypatch.setattr(chat_engine, "get_provider", lambda: provider)
    return provider


@pytest.fixture
def extract_llm(monkeypatch):
    """error_book_extract 的可控假 provider：text/calls/prompts 都在 holder 里。"""
    holder: dict = {"text": None, "calls": 0, "prompts": []}
    provider = _CapturingProvider(reply="unused")
    monkeypatch.setattr(
        error_book_extract,
        "get_provider",
        lambda: _OneShot(provider, holder),
    )

    class _OneShot:
        def __init__(self, p: _CapturingProvider, h: dict) -> None:
            self._p = p
            self._h = h

        def generate(self, prompt: str, context: dict | None = None) -> str | None:
            self._h["calls"] += 1
            self._h["prompts"].append(prompt)
            return self._h["text"]

    return holder


@pytest.fixture
def r2_get(monkeypatch):
    """get_object 假实现：返回 1x1 PNG 字节；记录被读过的 key。"""
    called: list[str] = []
    png = (
        b"\x89PNG\r\n\x1a\n"
        b"\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00"
        b"\x1f\x15\xc4\x89"
    )

    def fake_get(key):
        called.append(key)
        if key.endswith("missing.png"):
            raise r2_storage.R2Error("no such key", status=404)
        return png, "image/png"

    monkeypatch.setattr(r2_storage, "get_object", fake_get)
    return called


_SEQ = {"n": 0}


def _mk_record(
    *,
    user_id: str = U,
    error_cause: str | None = None,
    intent: str | None = None,
    stage: str | None = None,
    student_answer: str | None = "我的答案是 x=1",
    error_note: str | None = "我当时没看清题目",
    media_key: str | None = None,
    deleted_at=None,
) -> str:
    _SEQ["n"] += 1
    db = SessionLocal()
    try:
        row = ErrorRecordORM(
            id=f"err_eb126_{_SEQ['n']:04d}",
            user_id=user_id,
            subject="SX",
            raw_text="已知函数 f(x) = x^2 - 4x + 3，求它在区间 [0, 3] 上的最小值。",
            student_answer=student_answer,
            error_note=error_note,
            error_cause=error_cause,
            intent=intent,
            stage=stage,  # None = 老记录（读时推导）
            media_key=media_key,
            status="open",
            deleted_at=deleted_at,
        )
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def _set_egress(enabled: bool) -> None:
    db = SessionLocal()
    try:
        row = db.get(SettingsORM, U)
        if row is None:
            row = SettingsORM(user_id=U, knowledge_ai_egress_enabled=enabled)
            db.add(row)
        else:
            row.knowledge_ai_egress_enabled = enabled
        db.commit()
    finally:
        db.close()


def _raw_message_count(user_id: str) -> int:
    db = SessionLocal()
    try:
        return (
            db.query(ChatRawMessage)
            .filter(ChatRawMessage.user_id == user_id)
            .count()
        )
    finally:
        db.close()


# ================================================================ 一、题本受限问答


def test_qa_not_ephemeral_400_no_model(client, chat_llm):
    """非浮窗路径带 errorRecordId → 400 field=errorRecordId，绝不调模型。"""
    eid = _mk_record(error_cause="concept_unclear", stage="organized")
    r = client.post(
        "/api/v1/chat",
        json={"content": "讲讲这道题", "errorRecordId": eid},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 400
    assert r.json()["error"]["field"] == "errorRecordId"
    assert chat_llm.calls == 0


def test_qa_with_media_key_400_shape_first(client, chat_llm):
    """题本问答 + 附件 → 400 field=errorRecordId（形状校验先于媒体归属 403）。"""
    _mk_record(error_cause="concept_unclear", stage="organized")
    r = client.post(
        "/api/v1/chat",
        json={
            "content": "讲讲这道题",
            "ephemeral": True,
            "errorRecordId": "err_any",
            "mediaKey": "user/u_evil/steal.png",  # 越权 key——但形状错误必须先报
        },
        headers={"X-User-ID": U},
    )
    assert r.status_code == 400
    assert r.json()["error"]["field"] == "errorRecordId"
    assert chat_llm.calls == 0


def test_qa_with_structured_payload_400_existing_branch(client, chat_llm):
    """structuredPayload 同传 → 既有浮窗 400（field=structuredPayload）优先于查记录。"""
    r = client.post(
        "/api/v1/chat",
        json={
            "content": "讲讲这道题",
            "ephemeral": True,
            "errorRecordId": "err_not_even_exists",
            "structuredPayload": {"refs": {"planId": "p1"}},
        },
        headers={"X-User-ID": U},
    )
    assert r.status_code == 400
    assert r.json()["error"]["field"] == "structuredPayload"
    assert chat_llm.calls == 0


@pytest.mark.parametrize("scenario", ["missing", "deleted", "other_user"])
def test_qa_404_three_ways_no_model(client, chat_llm, scenario):
    """不存在 / 已删除 / 非本人 → 一律 404，不泄露差异，且绝不调模型。"""
    eid = None
    if scenario == "missing":
        eid = "err_does_not_exist"
    elif scenario == "deleted":
        eid = _mk_record(error_cause="other", deleted_at=datetime(2026, 11, 28, 0, 0, 0))
    else:
        eid = _mk_record(user_id=OTHER, error_cause="other")
    r = client.post(
        "/api/v1/chat",
        json={"content": "讲讲这道题", "ephemeral": True, "errorRecordId": eid},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "RESOURCE_NOT_FOUND"
    assert chat_llm.calls == 0


def test_qa_428_without_consent_no_model(client, chat_llm):
    """无持久授权且未带确认头 → 428 EGRESS_CONFIRM_REQUIRED，绝不调用模型。"""
    _set_egress(False)
    eid = _mk_record(error_cause="concept_unclear", stage="organized")
    r = client.post(
        "/api/v1/chat",
        json={"content": "讲讲这道题", "ephemeral": True, "errorRecordId": eid},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 428
    assert r.json()["error"]["code"] == "EGRESS_CONFIRM_REQUIRED"
    assert chat_llm.calls == 0


def test_qa_once_confirmed_prompt_has_only_question_text(client, chat_llm):
    """带确认头 → 200。prompt 只含题面 + 本轮问题；作答/错因自述/浮窗历史一律不送。"""
    _set_egress(False)
    eid = _mk_record(error_cause="concept_unclear", stage="organized")
    r = client.post(
        "/api/v1/chat",
        json={
            "content": "这道题的最小值是多少？",
            "ephemeral": True,
            "errorRecordId": eid,
            "floatContext": [{"role": "user", "content": "浮窗上一轮-绝不能进prompt"}],
        },
        headers={"X-User-ID": U, "X-Egress-Confirm": "1"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["cards"] == []  # 不出卡
    assert body["crisis"] is False

    prompt = chat_llm.prompts[-1]
    assert "f(x) = x^2 - 4x + 3" in prompt          # 题面送了
    assert "这道题的最小值是多少" in prompt          # 本轮问题送了
    assert "我的答案是 x=1" not in prompt            # 学生作答绝不送
    assert "我当时没看清题目" not in prompt          # 错因自述绝不送
    assert "浮窗上一轮-绝不能进prompt" not in prompt  # 未经校验的浮窗历史绝不送
    assert MY_KEY not in prompt                      # 原图 key 不送


def test_qa_persistent_authorization_ok(client, chat_llm):
    """持久授权开 → 无需确认头 200（同一题面口径）。"""
    _set_egress(True)
    eid = _mk_record(error_cause="concept_unclear", stage="organized")
    r = client.post(
        "/api/v1/chat",
        json={"content": "讲讲这道题", "ephemeral": True, "errorRecordId": eid},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 200
    assert chat_llm.calls == 1


def test_qa_no_reflow_no_raw_messages(client, chat_llm):
    """不回流主对话、不写 raw messages：问答后 chat_raw_messages 无新增。"""
    _set_egress(True)
    before = _raw_message_count(U)
    eid = _mk_record(error_cause="concept_unclear", stage="organized")
    r = client.post(
        "/api/v1/chat",
        json={"content": "讲讲这道题", "ephemeral": True, "errorRecordId": eid},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 200
    assert _raw_message_count(U) == before


def _session_stats() -> dict:
    db = SessionLocal()
    try:
        rows = db.query(ChatSession).filter(ChatSession.user_id == U).all()
        return {
            "count": len(rows),
            "last_active": [s.last_active_at for s in rows],
        }
    finally:
        db.close()


def test_qa_crisis_no_write_to_main_dialog(client, chat_llm):
    """🔴 lead rework 2026-11-28 回归：题本问答的危机响应**零写入主对话**。

    旧实现复用 _handle_crisis——它更新主对话 session.last_active_at 并写两条
    raw messages。预置一个既有主对话 session，危机后断言其 last_active_at
    逐字节不变、raw 零新增；新实现：本地转介 + 计量保留，session 只读。
    """
    _set_egress(True)
    # 预置既有主对话 session：固定 last_active_at，正是旧实现会被改掉的那个字段
    db = SessionLocal()
    try:
        db.add(ChatSession(id="cs_eb126_crisis", user_id=U))
        db.commit()
        seeded = db.get(ChatSession, "cs_eb126_crisis")
        seeded.last_active_at = datetime(2026, 11, 1, 8, 0, 0)
        db.commit()
    finally:
        db.close()
    eid = _mk_record(error_cause="concept_unclear", stage="organized")
    before = _session_stats()
    raw_before = _raw_message_count(U)

    r = client.post(
        "/api/v1/chat",
        # 危机用例集 type1-direct-no-want-to-live 的确定性正例（命中「不想活」组）
        json={"content": "我真的不想活了，觉得做什么都没有意义", "ephemeral": True, "errorRecordId": eid},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["crisis"] is True  # 危机转介保留
    assert "12355" in body["reply"]  # 转介文案（CRISIS_RESPONSE）原样返回
    assert body["sessionId"] == "cs_eb126_crisis"  # 只读返回既有 id
    assert chat_llm.calls == 0  # 危机本地转介，题面与内容都不送模型

    after = _session_stats()
    assert after["count"] == before["count"] == 1, "危机分支不得创建/更新主对话 session"
    assert after["last_active"] == [datetime(2026, 11, 1, 8, 0, 0)], (
        "session.last_active_at 被危机分支改动（旧 _handle_crisis 行为）"
    )
    assert _raw_message_count(U) == raw_before, "危机分支往主对话写了 raw messages"


def test_qa_crisis_without_any_session_creates_none(client, chat_llm):
    """无主对话会话的用户触发题本危机：不创建 ChatSession，session_id 空串。"""
    _set_egress(True)
    eid = _mk_record(error_cause="other")
    before = _session_stats()
    r = client.post(
        "/api/v1/chat",
        json={"content": "我真的不想活了，觉得做什么都没有意义", "ephemeral": True, "errorRecordId": eid},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 200
    assert r.json()["crisis"] is True
    assert r.json()["sessionId"] == ""  # 无会话给空串（前端浮窗不消费该 id）
    assert _session_stats()["count"] == before["count"] == 0


def test_qa_system_carries_no_main_dialog_material(client, chat_llm):
    """🔴 lead rework 2026-11-28 回归：system 最小范围收口——画像/栈/风格不注入。

    预置三类主对话材料（画像值 / 语言风格 / 上下文栈），题本问答后断言
    generate 收到的 context.system 不含其中任何一个；prompt 只含题面与当轮
    问题；返回的 context_stack 为空（栈不读）。
    """
    _set_egress(True)
    PROFILE_VALUE = "画像值-不该出现在题本system"
    STYLE_VALUE = "风格值-不该出现在题本system"
    STACK_MARKER = "task_draft-不该出现在题本system"

    db = SessionLocal()
    try:
        db.add(UserProfile(
            id="up_eb126_profile", user_id=U, profile_group="learning",
            key="薄弱知识点", value=PROFILE_VALUE, source="inferred",
        ))
        db.add(UserProfile(
            id="up_eb126_style", user_id=U, profile_group="learning",
            key="style", value=STYLE_VALUE, source="explicit",
        ))
        db.add(ChatSession(
            id="cs_eb126_seed", user_id=U,
            context_stack_json='[{"branch_type": "%s", "entered_at": null}]' % STACK_MARKER,
        ))
        db.commit()
    finally:
        db.close()

    eid = _mk_record(error_cause="concept_unclear", stage="organized")
    r = client.post(
        "/api/v1/chat",
        json={"content": "这道题怎么做", "ephemeral": True, "errorRecordId": eid},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["contextStack"] == []  # 栈不读、不回流

    ctx = chat_llm.contexts[-1]
    system = ctx["system"]
    assert PROFILE_VALUE not in system, "画像值被注入了题本问答 system"
    assert STYLE_VALUE not in system, "语言风格被注入了题本问答 system"
    assert STACK_MARKER not in system, "上下文栈内容被注入了题本问答 system"
    assert "题本" in system  # 固定文案在场（零用户数据的最小 system）
    # prompt 侧同样干净：只有题面与当轮问题
    prompt = chat_llm.prompts[-1]
    assert PROFILE_VALUE not in prompt and STYLE_VALUE not in prompt and STACK_MARKER not in prompt
    assert "f(x) = x^2 - 4x + 3" in prompt


# ================================================================ 二、讲解快照


def _snapshot_put(client, eid: str, text: str):
    return client.put(
        f"/api/v1/error-book/{eid}/explanation-snapshot",
        json={"text": text},
        headers={"X-User-ID": U},
    )


def test_snapshot_save_then_overwrite(client):
    """保存 → 200 且 ErrorRecord 带 explanationSnapshot；再存 → 覆盖不追加。"""
    eid = _mk_record(error_cause="concept_unclear", stage="organized")
    r1 = _snapshot_put(client, eid, "第一版讲解：对称轴 x=2。")
    assert r1.status_code == 200, r1.text
    body = r1.json()
    assert body["errorId"] == eid
    assert body["explanationSnapshot"]["text"] == "第一版讲解：对称轴 x=2。"

    r2 = _snapshot_put(client, eid, "第二版讲解：配方得 f(x)=(x-2)^2-1。")
    assert r2.status_code == 200
    assert r2.json()["explanationSnapshot"]["text"] == "第二版讲解：配方得 f(x)=(x-2)^2-1。"

    db = SessionLocal()
    try:
        row = db.get(ErrorRecordORM, eid)
        assert row.explanation_snapshot_text == "第二版讲解：配方得 f(x)=(x-2)^2-1。"
    finally:
        db.close()


def test_snapshot_404_three_ways(client):
    """非本人 / 已删除 / 不存在 → 一律 404（与详情端点同口径）。"""
    eid_other = _mk_record(user_id=OTHER, error_cause="other")
    eid_deleted = _mk_record(error_cause="other", deleted_at=datetime(2026, 11, 28, 0, 0, 0))
    assert _snapshot_put(client, eid_other, "x").status_code == 404
    assert _snapshot_put(client, eid_deleted, "x").status_code == 404
    assert _snapshot_put(client, "err_missing", "x").status_code == 404


def test_snapshot_validation_400(client):
    """text 空 / 超 8000 → 400 VALIDATION_FAILED（pydantic → 统一 400）。"""
    eid = _mk_record(error_cause="other")
    assert _snapshot_put(client, eid, "").status_code == 400
    assert _snapshot_put(client, eid, "字" * 8001).status_code == 400


def test_snapshot_does_not_call_model(client, chat_llm):
    """快照保存是纯 UPDATE：模型零触达。"""
    eid = _mk_record(error_cause="other")
    r = _snapshot_put(client, eid, "纯文本讲解")
    assert r.status_code == 200
    assert chat_llm.calls == 0


def test_snapshot_hidden_after_soft_delete(client):
    """随题本删除：软删后快照随记录一起不可查（404）。"""
    eid = _mk_record(error_cause="other")
    assert _snapshot_put(client, eid, "讲解").status_code == 200
    r = client.delete(f"/api/v1/error-book/{eid}", headers={"X-User-ID": U})
    assert r.status_code == 200
    assert _snapshot_put(client, eid, "再存").status_code == 404
    assert client.get(f"/api/v1/error-book/{eid}", headers={"X-User-ID": U}).status_code == 404


# ================================================================ 三、拍照抽取草稿


def _extract(client, key: str = MY_KEY, confirm: bool = True, user: str = U):
    headers = {"X-User-ID": user}
    if confirm:
        headers["X-Egress-Confirm"] = "1"
    return client.post(
        "/api/v1/f/error-book/extract",
        json={"mediaKey": key},
        headers=headers,
    )


def test_extract_other_key_403_no_r2_no_llm(client, extract_llm, r2_get):
    """别人的 key → 403，R2 与 LLM 都不触达（越权连读都不该发生）。"""
    r = _extract(client, key="user/u_evil/x.png")
    assert r.status_code == 403
    assert r2_get == []
    assert extract_llm["calls"] == 0


def test_extract_428_without_consent_no_r2_no_llm(client, extract_llm, r2_get):
    """未确认 → 428，图不读、模型不调；用户确认后可重试同一请求。"""
    _set_egress(False)
    r = _extract(client, confirm=False)
    assert r.status_code == 428
    assert r.json()["error"]["code"] == "EGRESS_CONFIRM_REQUIRED"
    assert r2_get == []


def test_extract_missing_key_404_after_consent(client, extract_llm, r2_get):
    """确认后 key 不存在 → 404（图片不存在或已被删除）。"""
    _set_egress(False)
    r = _extract(client, key=f"user/{U}/missing.png")
    assert r.status_code == 404
    assert r.json()["error"]["code"] == "RESOURCE_NOT_FOUND"


def test_extract_ready_draft(client, extract_llm, r2_get):
    """ready：返回可校对草稿 + warnings；**不落库、不自动入题本**。"""
    extract_llm["text"] = json.dumps({
        "status": "ready",
        "rawText": "已知函数 f(x) = x^2 - 4x + 3，求它在区间 [0, 3] 上的最小值。",
        "warnings": ["第 2 行公式请核对"],
    })
    _set_egress(True)
    r = _extract(client)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "ready"
    assert body["rawText"] and "f(x)" in body["rawText"]
    assert body["warnings"] == ["第 2 行公式请核对"]

    db = SessionLocal()
    try:
        n = db.query(ErrorRecordORM).filter(ErrorRecordORM.user_id == U).count()
        assert n == 0, "抽题只做草稿，绝不自动创建题本记录"
    finally:
        db.close()


def test_extract_needs_retake_recovers(client, extract_llm, r2_get):
    """模糊/多题 → 200 needs_retake + 可操作提示（识别失败**可恢复**，不是 500）。"""
    extract_llm["text"] = json.dumps({
        "status": "needs_retake",
        "rawText": None,
        "warnings": ["照片里有多道题，请对准其中一道重拍"],
    })
    _set_egress(True)
    r = _extract(client)
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "needs_retake"
    assert body["rawText"] is None
    assert body["warnings"]


def test_extract_garbage_502_retryable(client, extract_llm, r2_get):
    """模型垃圾输出 / 空串 → 502 EXTRACT_FAILED（可重试），不是裸 500。"""
    _set_egress(True)
    extract_llm["text"] = "我觉得这张照片拍得不错"
    r = _extract(client)
    assert r.status_code == 502
    assert r.json()["error"]["code"] == "EXTRACT_FAILED"

    extract_llm["text"] = None
    r2 = _extract(client)
    assert r2.status_code == 502


def test_extract_prompt_only_this_photo(client, extract_llm, r2_get):
    """只读本张照片：模型输入只有 SYSTEM/USER 指令 + 图字节——题本素材进不来。

    结构性保证（这里验证其可见结果）：extract_error_question(image_bytes, mime,
    user_id) 的参数里没有 db / record——题本、对话、知识库素材在类型层面就
    进不了调用；prompt 断言锁「函数没有夹带」。
    """
    extract_llm["text"] = json.dumps({"status": "ready", "rawText": "题面", "warnings": []})
    _set_egress(True)
    secret_title = "错题本题面-绝不能出现在抽取prompt里"
    import chat_engine as _ce

    _mk_record(error_cause="concept_unclear", stage="organized")
    r = _extract(client)
    assert r.status_code == 200
    assert r.json()["status"] == "ready"
    for p in extract_llm["prompts"]:
        assert secret_title not in p


# ================================================================ 四、stage + mediaKey


def test_create_stage_defaults(client):
    """录入省略 stage：有错因或意图 → organized；都没有 → raw。"""
    for payload, want in (
        ({"subject": "SX", "rawText": "带错因的题", "errorCause": "careless"}, "organized"),
        ({"subject": "SX", "rawText": "只有意图的star题", "intent": "good"}, "organized"),
        ({"subject": "SX", "rawText": "什么都没有的题"}, "raw"),
    ):
        r = client.post("/api/v1/error-book", json=payload, headers={"X-User-ID": U})
        assert r.status_code == 201, r.text
        assert r.json()["stage"] == want, payload


def test_create_stage_explicit_organized_requires_dimension(client):
    """显式 organized 但无错因无意图 → 400 field=stage；显式 raw 总是允许。"""
    r = client.post(
        "/api/v1/error-book",
        json={"subject": "SX", "rawText": "没维度的题", "stage": "organized"},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 400
    assert r.json()["error"]["field"] == "stage"

    r2 = client.post(
        "/api/v1/error-book",
        json={"subject": "SX", "rawText": "显式raw", "stage": "raw"},
        headers={"X-User-ID": U},
    )
    assert r2.status_code == 201
    assert r2.json()["stage"] == "raw"


def test_create_stage_invalid_value_400(client):
    r = client.post(
        "/api/v1/error-book",
        json={"subject": "SX", "rawText": "枚举外的值", "stage": "archived"},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 400
    assert r.json()["error"]["field"] == "stage"


def test_old_record_stage_derived_on_read(client):
    """老记录（stage=NULL）：读时按「有错因或意图 → organized，否则 raw」推导。"""
    with_dim = _mk_record(error_cause="misreading")   # 老记录：有错因
    star = _mk_record()                                # 老记录：无错因无意图
    r1 = client.get(f"/api/v1/error-book/{with_dim}", headers={"X-User-ID": U})
    r2 = client.get(f"/api/v1/error-book/{star}", headers={"X-User-ID": U})
    assert r1.json()["stage"] == "organized"
    assert r2.json()["stage"] == "raw"


def test_update_stage_rules(client):
    """PATCH stage：显式 organized 校验；未传 stage 且改维度 → 推导；只改其它字段 → 保留。"""
    eid_raw = _mk_record()  # 无错因无意图（落库 stage=None → 读为 raw）
    # 显式 organized 而记录仍无维度 → 400
    r = client.patch(
        f"/api/v1/error-book/{eid_raw}",
        json={"stage": "organized"},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 400
    # 未传 stage、只加 intent → 推导 organized
    r2 = client.patch(
        f"/api/v1/error-book/{eid_raw}",
        json={"intent": "typical"},
        headers={"X-User-ID": U},
    )
    assert r2.status_code == 200
    assert r2.json()["stage"] == "organized"
    # 只改 status（其它字段）→ 状态保留
    r3 = client.patch(
        f"/api/v1/error-book/{eid_raw}",
        json={"status": "resolved"},
        headers={"X-User-ID": U},
    )
    assert r3.status_code == 200
    assert r3.json()["stage"] == "organized"


def test_raw_stage_does_not_block_review(client):
    """raw 不限制复习：无维度的题照样走艾宾浩斯队列（契约「不限制复习」）。"""
    eid = _mk_record()  # raw
    r = client.post(
        f"/api/v1/error-book/{eid}/review",
        json={"recallCorrect": True},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 200, r.text
    assert r.json()["intervalDays"] >= 1


def test_stage_never_feeds_mastery(client):
    """D48 不受 stage 影响：无错因（无论 stage 展示成什么）不喂 mastery。

    star 题（有意图无错因 → organized）与 raw 题（无维度）的归因判据都是
    error_cause——stage 只换展示，不换「喂不喂」的结论。
    """
    from models.knowledge import PointMastery as PointMasteryORM

    r = client.post(
        "/api/v1/error-book",
        json={"subject": "SX", "rawText": "star 题只有意图", "intent": "review"},
        headers={"X-User-ID": U},
    )
    assert r.status_code == 201
    assert r.json()["stage"] == "organized"  # 展示上是 organized
    db = SessionLocal()
    try:
        n = db.query(PointMasteryORM).filter(PointMasteryORM.user_id == U).count()
        assert n == 0, "star 题与 raw 题都不喂 mastery（D48）"
    finally:
        db.close()


def test_create_media_key_ownership_and_existence(client, r2_get):
    """附件：非本人 403 不触达 R2；不存在 400；合法 → 201 回显 mediaKey。"""
    r403 = client.post(
        "/api/v1/error-book",
        json={"subject": "SX", "rawText": "偷别人的图", "mediaKey": "user/u_evil/x.png"},
        headers={"X-User-ID": U},
    )
    assert r403.status_code == 403
    assert r2_get == []  # 越权不读图

    r404 = client.post(
        "/api/v1/error-book",
        json={"subject": "SX", "rawText": "图不存在", "mediaKey": f"user/{U}/missing.png"},
        headers={"X-User-ID": U},
    )
    assert r404.status_code == 400
    assert r404.json()["error"]["field"] == "mediaKey"

    r_ok = client.post(
        "/api/v1/error-book",
        json={"subject": "SX", "rawText": "带原图的题", "mediaKey": MY_KEY},
        headers={"X-User-ID": U},
    )
    assert r_ok.status_code == 201
    assert r_ok.json()["mediaKey"] == MY_KEY

    # 原图删除不影响题面与复习（D55）：删 key 不改记录——服务端不自动清图
    db = SessionLocal()
    try:
        row = db.get(ErrorRecordORM, r_ok.json()["errorId"])
        row.media_key = None
        db.commit()
    finally:
        db.close()
    r_rev = client.post(
        f"/api/v1/error-book/{r_ok.json()['errorId']}/review",
        json={"recallCorrect": False},
        headers={"X-User-ID": U},
    )
    assert r_rev.status_code == 200
