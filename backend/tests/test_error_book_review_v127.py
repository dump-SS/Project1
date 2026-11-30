"""题本复习 v1.27.0 后端闭环测试（契约 v1.27.0 / 派单逐条）。

覆盖：
- 批次：跨北京时间午夜、首次（录入次日到期）、逾期、今天空、加练分组、
  12 上限与 dueCount、归属、软删/已解决、raw 不挡；
- 评分：首次间隔 1 天、北京时间 nextReviewAt、断线同键重放、异载荷 409、
  同 ID 跨题 409、legacy 兼容、事务失败全回滚、真实并发只落一条。

时间冻结：monkeypatch `routes.error_book._utcnow`（模块 helper 就是为可测性抽出来的）。
北京时间 = UTC+8：UTC 16:00 起算次日。
"""
from __future__ import annotations

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import routes.error_book as error_book_route
from config import settings
from database import SessionLocal
from models.knowledge import (
    ErrorPoint as ErrorPointORM,
    ErrorRecord as ErrorRecordORM,
    KnowledgePoint as KnowledgePointORM,
    ReviewLog as ReviewLogORM,
)

U = "u_rv127"
OTHER = "u_rv127_other"

#: UTC 2026-12-01 13:00 = 北京 2026-12-01 21:00 → 基准日 2026-12-01
NOW_UTC = datetime(2026, 12, 1, 13, 0, 0)
TODAY_BJ = "2026-12-01"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "allow_insecure_user_header", True, raising=False)
    monkeypatch.setattr(error_book_route, "_utcnow", lambda: NOW_UTC)
    from main import app

    return TestClient(app)


_seq = {"n": 0}


def _mk_record(
    *,
    user_id: str = U,
    created_at: datetime | None = None,
    status: str = "open",
    error_cause: str | None = None,
    intent: str | None = None,
    stage: str | None = None,
    deleted_at: datetime | None = None,
    subject: str = "SX",
) -> str:
    _seq["n"] += 1
    db = SessionLocal()
    try:
        row = ErrorRecordORM(
            id=f"err_rv127_{_seq['n']:04d}",
            user_id=user_id,
            subject=subject,
            raw_text=f"复习测试题 {_seq['n']}",
            status=status,
            error_cause=error_cause,
            intent=intent,
            stage=stage,
            created_at=created_at or (NOW_UTC - timedelta(days=3)),
            deleted_at=deleted_at,
        )
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def _mk_log(
    error_id: str,
    *,
    reviewed_at: datetime,
    interval_days: int,
    recall_correct: bool = True,
    user_id: str = U,
    log_id: str | None = None,
) -> str:
    _seq["n"] += 1
    db = SessionLocal()
    try:
        row = ReviewLogORM(
            id=log_id or f"rvl_{_seq['n']:04d}",
            error_id=error_id,
            user_id=user_id,
            recall_correct=recall_correct,
            interval_days=interval_days,
            reviewed_at=reviewed_at,
        )
        db.add(row)
        db.commit()
        return row.id
    finally:
        db.close()


def _batch(client, mode: str = "today", subject: str | None = None, user: str = U):
    params = {"mode": mode}
    if subject:
        params["subject"] = subject
    return client.get("/api/v1/error-book/review-batch", params=params, headers={"X-User-ID": user})


def _review(client, error_id: str, recall: bool, attempt_id: str | None = None, user: str = U):
    body: dict = {"recallCorrect": recall}
    if attempt_id is not None:
        body["reviewAttemptId"] = attempt_id
    return client.post(
        f"/api/v1/error-book/{error_id}/review", json=body, headers={"X-User-ID": user}
    )


def _uid() -> str:
    return str(uuid.uuid4())


def _log_count(error_id: str) -> int:
    db = SessionLocal()
    try:
        return db.query(ReviewLogORM).filter(ReviewLogORM.error_id == error_id).count()
    finally:
        db.close()


# ================================================================ 批次：日期规则


def test_first_due_is_next_day_beijing(client):
    """未复习题：录入次日首次到期（北京时间）。"""
    eid = _mk_record(created_at=datetime(2026, 11, 29, 10, 0))  # 北京 11-29 → 到期 11-30
    r = _batch(client, "today")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["asOfDate"] == TODAY_BJ
    assert [i["record"]["errorId"] for i in body["items"]] == [eid]
    assert body["items"][0]["dueDate"] == "2026-11-30"
    assert body["dueCount"] == 1


def test_created_today_not_due_today(client):
    """当天新录的题今天不到期（到期=次日），today 为空、extra 可含。"""
    eid = _mk_record(created_at=datetime(2026, 12, 1, 2, 0))  # 北京 12-01 → 到期 12-02
    r = _batch(client, "today")
    assert r.json()["items"] == []
    assert r.json()["dueCount"] == 0

    r2 = _batch(client, "extra")
    ids = [i["record"]["errorId"] for i in r2.json()["items"]]
    assert ids == [eid]  # 未复习组
    assert r2.json()["items"][0]["dueDate"] == "2026-12-02"


def test_beijing_midnight_boundary(client):
    """跨北京时间午夜：UTC 15:59 → 北京 23:59（当日）；UTC 16:00 → 北京次日 00:00。"""
    before = _mk_record(created_at=datetime(2026, 11, 29, 15, 59))  # 北京 11-29 → 到期 11-30（逾期）
    after = _mk_record(created_at=datetime(2026, 11, 29, 16, 0))  # 北京 11-30 → 到期 12-01（今日）

    r = _batch(client, "today")
    body = r.json()
    assert body["dueCount"] == 2  # 两道都已到期（11-30 逾期 + 12-01 今日）
    by_id = {i["record"]["errorId"]: i["dueDate"] for i in body["items"]}
    assert by_id[before] == "2026-11-30"
    assert by_id[after] == "2026-12-01"
    # 先到期者优先
    assert body["items"][0]["record"]["errorId"] == before


def test_reviewed_due_uses_latest_log_beijing(client):
    """已复习题：最新有效日志的北京日期 + intervalDays；相同时间按日志 ID 降序破平。"""
    eid = _mk_record(created_at=datetime(2026, 11, 20, 10, 0))
    # 旧日志（11-25 北京，间隔 2）与新日志（11-30 北京 16:00 = UTC 12-01 00:00? 注意）
    _mk_log(eid, reviewed_at=datetime(2026, 11, 25, 10, 0), interval_days=2)
    _mk_log(eid, reviewed_at=datetime(2026, 11, 30, 10, 0), interval_days=1)  # 北京 11-30 → 到期 12-01

    r = _batch(client, "today")
    body = r.json()
    assert body["items"][0]["record"]["errorId"] == eid
    assert body["items"][0]["dueDate"] == "2026-12-01"  # 用最新日志


def test_latest_log_tie_break_by_id(client):
    """相同 reviewed_at：按日志 ID 降序破平（确定性，不依赖插入顺序）。"""
    eid = _mk_record(created_at=datetime(2026, 11, 20, 10, 0))
    ts = datetime(2026, 11, 30, 10, 0)
    _mk_log(eid, reviewed_at=ts, interval_days=1, log_id="rvl_aaa")  # 到期 12-01
    _mk_log(eid, reviewed_at=ts, interval_days=7, log_id="rvl_zzz")  # 到期 12-07（id 大者胜）

    r = _batch(client, "extra")
    item = next(i for i in r.json()["items"] if i["record"]["errorId"] == eid)
    assert item["dueDate"] == "2026-12-07"  # 取 rvl_zzz


def test_empty_batch_ok(client):
    """空队列是正常结果：items=[]、dueCount=0、asOfDate 仍返回。"""
    r = _batch(client, "today")
    assert r.status_code == 200
    assert r.json() == {"items": [], "dueCount": 0, "asOfDate": TODAY_BJ}
    r2 = _batch(client, "extra")
    assert r2.status_code == 200
    assert r2.json()["items"] == []


def test_extra_grouping_order(client):
    """extra：先到期题 → 未复习题 → 其他题，各组沿用稳定排序。"""
    due = _mk_record(created_at=datetime(2026, 11, 28, 10, 0))  # 到期 11-29（逾期）
    fresh = _mk_record(created_at=datetime(2026, 12, 1, 2, 0))  # 当天新录，到期 12-02（未复习组）
    future = _mk_record(created_at=datetime(2026, 11, 20, 10, 0))
    _mk_log(future, reviewed_at=datetime(2026, 11, 30, 10, 0), interval_days=7)  # 到期 12-07（其他组）

    r = _batch(client, "extra")
    ids = [i["record"]["errorId"] for i in r.json()["items"]]
    assert ids == [due, fresh, future], ids


def test_batch_limit_12_and_due_count(client):
    """本轮最多 12 道；dueCount 是同学科范围到期总数（不受上限影响）。"""
    for i in range(15):
        _mk_record(created_at=datetime(2026, 11, 20, 10, 0) + timedelta(minutes=i))

    r = _batch(client, "today")
    body = r.json()
    assert len(body["items"]) == 12
    assert body["dueCount"] == 15
    assert len({i["record"]["errorId"] for i in body["items"]}) == 12  # 同题只出现一次

    # extra 同样受 12 上限
    r2 = _batch(client, "extra")
    assert len(r2.json()["items"]) == 12


def test_batch_scope_ownership_and_states(client):
    """归属：只看本人；软删与已解决不出现；raw 题不挡。"""
    mine = _mk_record(created_at=datetime(2026, 11, 28, 10, 0))
    raw = _mk_record(created_at=datetime(2026, 11, 28, 11, 0), stage="raw")  # raw 不挡
    deleted = _mk_record(
        created_at=datetime(2026, 11, 28, 12, 0), deleted_at=datetime(2026, 11, 29, 0, 0)
    )
    resolved = _mk_record(created_at=datetime(2026, 11, 28, 13, 0), status="resolved")
    _mk_record(user_id=OTHER, created_at=datetime(2026, 11, 28, 14, 0))

    r = _batch(client, "today")
    ids = {i["record"]["errorId"] for i in r.json()["items"]}
    assert ids == {mine, raw}, ids
    assert deleted not in ids and resolved not in ids


def test_batch_subject_filter_and_due_count_scope(client):
    """subject 过滤：items 与 dueCount 都收敛到该学科范围。"""
    sx = _mk_record(created_at=datetime(2026, 11, 28, 10, 0), subject="SX")
    _mk_record(created_at=datetime(2026, 11, 28, 11, 0), subject="YW")

    r = _batch(client, "today", subject="SX")
    body = r.json()
    assert [i["record"]["errorId"] for i in body["items"]] == [sx]
    assert body["dueCount"] == 1


def test_batch_invalid_mode_400(client):
    r = client.get(
        "/api/v1/error-book/review-batch", params={"mode": "weekly"}, headers={"X-User-ID": U}
    )
    assert r.status_code == 400
    assert r.json()["error"]["field"] == "mode"



# ================================================================ 评分：首次 / 北京时间


def test_first_review_interval_is_one(client):
    """契约：首次评分间隔 1 天（旧实现的首次答对 2 天是既定行为差异，本单修正）。"""
    eid = _mk_record()
    r = _review(client, eid, True, _uid())
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["intervalDays"] == 1
    assert body["nextReviewAt"] == "2026-12-02"  # 北京 12-01 + 1


def test_second_correct_upgrades_interval(client, monkeypatch):
    """之后答对升级一档：1 → 2 → 4 …封顶 15。

    ⚠️ 逐次推进冻结时钟：每次提交必须是不同的 reviewed_at——同一时刻的多次
    提交按契约「日志 ID 破平」排序，升级链会受 id 字典序影响（那是契约的
    并发破平规则，不是正常复习节奏）。
    """
    clock = {"now": NOW_UTC}
    monkeypatch.setattr(error_book_route, "_utcnow", lambda: clock["now"])
    eid = _mk_record()

    def submit(recall=True):
        clock["now"] = clock["now"] + timedelta(minutes=1)
        return _review(client, eid, recall, _uid()).json()

    assert submit()["intervalDays"] == 1
    assert submit()["intervalDays"] == 2
    assert submit()["intervalDays"] == 4
    assert submit()["intervalDays"] == 7
    assert submit()["intervalDays"] == 15
    assert submit()["intervalDays"] == 15  # 封顶


def test_wrong_answer_resets_to_one(client, monkeypatch):
    """答错回到 1 天（与档位无关）。"""
    clock = {"now": NOW_UTC}
    monkeypatch.setattr(error_book_route, "_utcnow", lambda: clock["now"])
    eid = _mk_record()

    def submit(recall=True):
        clock["now"] = clock["now"] + timedelta(minutes=1)
        return _review(client, eid, recall, _uid()).json()

    submit(True)   # 1
    submit(True)   # 2
    assert submit(False)["intervalDays"] == 1  # 答错回 1


def test_legacy_review_without_attempt_id(client):
    """legacy（不传 reviewAttemptId）照常工作：每次提交都是一条新日志。"""
    eid = _mk_record()
    r1 = _review(client, eid, True)
    r2 = _review(client, eid, True)
    assert r1.status_code == 200 and r2.status_code == 200
    assert _log_count(eid) == 2  # legacy 不幂等（契约允许）


# ================================================================ 评分：幂等 / 409


def test_same_attempt_replays_original_result(client):
    """同键同载荷重试：返回原结果、不新增日志、不重复重算。"""
    eid = _mk_record(error_cause="careless")
    attempt = _uid()
    r1 = _review(client, eid, True, attempt)
    assert r1.status_code == 200
    first = r1.json()
    assert _log_count(eid) == 1

    r2 = _review(client, eid, True, attempt)
    assert r2.status_code == 200
    assert r2.json() == first  # 逐字段一致（间隔/日期稳定回包）
    assert _log_count(eid) == 1  # 不再写日志


def test_replay_is_stable_across_clock_advance(client, monkeypatch):
    """隔天重试也返回首次结果（按提交时刻稳定回包，不用「现在」重算）。"""
    eid = _mk_record()
    attempt = _uid()
    first = _review(client, eid, True, attempt).json()

    monkeypatch.setattr(
        error_book_route, "_utcnow", lambda: NOW_UTC + timedelta(days=2, hours=5)
    )
    replay = _review(client, eid, True, attempt).json()
    assert replay == first


def test_same_attempt_different_answer_conflicts(client):
    """同用户同 ID 但评分不同 → 409 REVIEW_ATTEMPT_CONFLICT。"""
    eid = _mk_record()
    attempt = _uid()
    assert _review(client, eid, True, attempt).status_code == 200
    r = _review(client, eid, False, attempt)
    assert r.status_code == 409
    assert r.json()["error"]["code"] == "REVIEW_ATTEMPT_CONFLICT"
    assert _log_count(eid) == 1


def test_same_attempt_different_record_conflicts(client):
    """同用户同 ID 但题目不同 → 409。"""
    eid1 = _mk_record()
    eid2 = _mk_record()
    attempt = _uid()
    assert _review(client, eid1, True, attempt).status_code == 200
    r = _review(client, eid2, True, attempt)
    assert r.status_code == 409
    assert _log_count(eid2) == 0


def test_attempt_namespaced_by_user(client):
    """确定性 id 带用户范围：不同用户用同一 UUID 互不冲突。"""
    eid = _mk_record()
    attempt = _uid()
    assert _review(client, eid, True, attempt).status_code == 200
    # 另一个用户的题（同 UUID）
    eid_other = _mk_record(user_id=OTHER)
    r = _review(client, eid_other, True, attempt, user=OTHER)
    assert r.status_code == 200  # 不撞、不 409
    assert _log_count(eid_other) == 1
    assert _log_count(eid) == 1


def test_invalid_attempt_id_400(client):
    eid = _mk_record()
    r = _review(client, eid, True, "not-a-uuid")
    assert r.status_code == 400
    assert r.json()["error"]["field"] == "reviewAttemptId"


def test_ownership_checked_before_attempt(client):
    """题本归属优先校验：别人的题即使带 attemptId 也 404（不泄露 409 语义）。"""
    eid_other = _mk_record(user_id=OTHER)
    r = _review(client, eid_other, True, _uid())
    assert r.status_code == 404


# ================================================================ 事务 / 并发


def test_transaction_failure_rolls_back_everything(client, monkeypatch):
    """mastery 重算失败 → 整体回滚：日志不落、last_reviewed_at 不回、题照旧。"""
    eid = _mk_record(error_cause="careless")
    # 挂一个知识点，让 mastery 重算真实发生
    db = SessionLocal()
    try:
        db.add(KnowledgePointORM(id="kp_rv127", subject_code="SX", code="kp_rv127", name="测试点", definition="d"))
        db.add(ErrorPointORM(id="ep_rv127", error_id=eid, point_id="kp_rv127", confidence=1.0))
        db.commit()
    finally:
        db.close()

    def boom(*args, **kwargs):
        raise RuntimeError("mastery downstream exploded")

    monkeypatch.setattr("routes.mastery.recompute_and_store", boom)

    with pytest.raises(RuntimeError):
        _review(client, eid, True, _uid())

    assert _log_count(eid) == 0, "事务失败后不得留下 review log"
    db = SessionLocal()
    try:
        row = db.get(ErrorRecordORM, eid)
        assert row.last_reviewed_at is None, "事务失败后 last_reviewed_at 不得前进"
    finally:
        db.close()


def test_concurrent_same_attempt_single_log(client):
    """真实并发同键：两个线程同时提交 → 只落一条日志，两响应一致。"""
    eid = _mk_record()
    attempt = _uid()

    def fire():
        return _review(client, eid, True, attempt)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(fire) for _ in range(2)]
        results = [f.result() for f in futs]

    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    bodies = [r.json() for r in results]
    assert bodies[0] == bodies[1], bodies  # 稳定回包
    assert _log_count(eid) == 1, "并发同键必须只写一条"


def test_concurrent_different_attempts_both_written(client):
    """不同 attemptId 并发：各自落一条（互不干扰）。"""
    eid = _mk_record()

    def fire():
        return _review(client, eid, True, _uid())

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [f.result() for f in [pool.submit(fire), pool.submit(fire)]]

    assert all(r.status_code == 200 for r in results)
    assert _log_count(eid) == 2
