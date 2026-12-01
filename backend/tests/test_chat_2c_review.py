"""2C 主对话复习意图分流测试（契约 v1.28.0 判例 + 2026-12-01 首轮打回返工）。

两层：
- A. 段级分流（`_segment_review_intent` / `_analyze_review_intents` 单测）——
  剥引号引用、按独立诉求段判定、多诉求聚合；
- B. API 级卡片行为（/api/v1/chat + 捕获型 provider）——服务端出卡、拒绝模型
  自生成 action、按诉求去重拦冲突 start 卡、保留其他合法卡、危机/审核优先、
  浮窗/引用/前轮不把本轮变动作；含 lead 实测三例与中文数字回归。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import chat_engine
from config import settings
from database import SessionLocal
from models.goal import Goal as GoalORM

U = "u_2c1"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "allow_insecure_user_header", True, raising=False)
    from main import app

    return TestClient(app)


class _Provider:
    def __init__(self) -> None:
        self.text: str | None = "好的。"
        self.prompts: list[str] = []

    def generate(self, prompt: str, context: dict | None = None) -> str | None:
        self.prompts.append(prompt)
        return self.text


@pytest.fixture
def llm(client, monkeypatch):
    provider = _Provider()
    monkeypatch.setattr(chat_engine, "get_provider", lambda: provider)
    return provider


def _chat(client, content: str, **extra):
    body: dict = {"content": content, **extra}
    return client.post("/api/v1/chat", json=body, headers={"X-User-ID": U})


def _card_json(cards: list[dict]) -> str:
    return "```json\n" + json.dumps(cards, ensure_ascii=False) + "\n```"


def _cards_of(resp) -> list[dict]:
    assert resp.status_code == 200, resp.text
    return resp.json()["cards"]


def _actions(cards: list[dict]) -> list[str]:
    return [str((c.get("payload") or {}).get("action")) for c in cards]


def _is_start_like(card: dict) -> bool:
    """开始学习类卡（create_goal 卡也带 goal，不能只凭 goal 判——用 action/plan/task）。"""
    p = card.get("payload") or {}
    return card.get("type") == "confirmation" and (
        p.get("action") == "start_study" or bool(p.get("plan") or p.get("task"))
    )


# ================================================================ A. 段级分流


@pytest.mark.parametrize(
    "seg,expected",
    [
        ("复习错题", "open_error_review"),
        ("看看今天到期的数学题", "open_error_review"),
        ("复习半小时错题", "open_error_review"),
        ("我要复习", "choose_review_path"),
        ("我想复习数学", "choose_review_path"),
        ("安排半小时复习物理", "start"),
        ("计时 30 分钟复习物理", "start"),
        ("我昨天复习了物理", "silent"),
        ("我不想复习", "silent"),
        ("复习是什么意思", "silent"),
        ("老师说复习", "silent"),
        ("我把错题存进题本了", "silent"),  # 完成体陈述 + 无请求标记
        ("今天该复习错题了", "open_error_review"),  # 「该」是请求标记，不按陈述吞
        ("帮我建个目标", None),
        ("区别是什么", None),
    ],
)
def test_segment_review_intent(seg, expected):
    assert chat_engine._segment_review_intent(seg) == expected


def test_analyze_multi_intent_two_products():
    """多诉求按独立段识别：陈述/否定只静默所在段；学科时长只从本段提取。"""
    r = chat_engine._analyze_review_intents("我昨天复习了物理，今天帮我复习错题")
    assert r["action"][0] == "open_error_review"
    assert r["action"][1] is None  # 「帮我复习错题」本段无学科

    r2 = chat_engine._analyze_review_intents("先复习数学错题，再计时30分钟复习物理")
    assert r2["action"][0] == "open_error_review"
    assert r2["action"][1] == ("SX", "数学")  # 只从「数学错题」段取学科
    assert len(r2["start_segments"]) == 1  # 安排段独立
    assert "物理" in r2["start_segments"][0]

    r3 = chat_engine._analyze_review_intents("我把错题存进题本了，请解释这句话：『我要复习错题』")
    assert r3["action"] is None  # 引号引用不算命令
    assert r3["start_segments"] == []
    assert r3["silent_only"] is True


def test_quoted_text_stripped():
    """引号内内容被剥离（『』「」“”）。"""
    assert "我要复习错题" not in chat_engine._strip_quoted(
        "请解释这句话：『我要复习错题』"
    )


# ================================================================ B. API 级卡片行为


def test_vague_review_gets_choose_card(client, llm):
    llm.text = "你想怎么复习？"
    cards = _cards_of(_chat(client, "我要复习"))
    assert len(cards) == 1
    card = cards[0]
    assert card["type"] == "confirmation"
    assert (card["payload"] or {}).get("action") == "choose_review_path"
    assert "subject" not in (card["payload"] or {})
    for k in ("goal", "plan", "task"):
        assert k not in (card["payload"] or {})


def test_subject_carried_when_unique(client, llm):
    llm.text = "你想怎么复习？"
    cards = _cards_of(_chat(client, "我想复习数学"))
    assert _actions(cards) == ["choose_review_path"]
    assert cards[0]["payload"]["subject"] == "SX"


def test_error_book_object_gets_open_card(client, llm):
    llm.text = "好的，去题本复习吧。"
    cards = _cards_of(_chat(client, "复习错题"))
    assert _actions(cards) == ["open_error_review"]


def test_review_with_duration_keeps_error_book(client, llm):
    """「复习半小时错题」→ 仍复习题本（payload 无 plan，不启动计时）。"""
    llm.text = "好的。"
    cards = _cards_of(_chat(client, "复习半小时错题"))
    assert _actions(cards) == ["open_error_review"]
    p = cards[0]["payload"]
    assert "plan" not in p and "task" not in p


def test_schedule_with_duration_keeps_subject_and_minutes(client, llm):
    llm.text = "为你安排。"
    cards = _cards_of(_chat(client, "安排半小时复习物理"))
    start = [c for c in cards if _is_start_like(c)]
    assert len(start) == 1, cards
    p = start[0]["payload"]
    assert p["goal"]["subject"] == "WL"
    assert p["plan"]["availableMinutes"] == 30


def test_half_hour_synonyms_in_study_card(client, llm):
    llm.text = "为你安排。"
    cards = _cards_of(_chat(client, "计时 30 分钟复习物理"))
    start = [c for c in cards if _is_start_like(c)]
    assert start and start[0]["payload"]["plan"]["availableMinutes"] == 30

    cards2 = _cards_of(_chat(client, "安排一个小时复习英语"))
    start2 = [c for c in cards2 if _is_start_like(c)]
    assert start2 and start2[0]["payload"]["plan"]["availableMinutes"] == 60


def test_chinese_numbers_not_eaten(client, llm):
    """返工：二十五分钟不能吃成 5、十一分钟不能吃成 1。"""
    llm.text = "为你安排。"
    cards = _cards_of(_chat(client, "安排二十五分钟复习物理"))
    start = [c for c in cards if _is_start_like(c)]
    assert start and start[0]["payload"]["plan"]["availableMinutes"] == 25

    cards2 = _cards_of(_chat(client, "计时十一分钟复习物理"))
    start2 = [c for c in cards2 if _is_start_like(c)]
    assert start2 and start2[0]["payload"]["plan"]["availableMinutes"] == 11


def test_vague_duration_no_card(client, llm):
    """模糊时长（二十几分钟）：整段判不支持，不出卡（交追问）。"""
    llm.text = "大概多长时间？"
    cards = _cards_of(_chat(client, "安排二十几分钟复习物理"))
    assert not [c for c in cards if _is_start_like(c)]


def test_quoted_review_ignored(client, llm):
    """返工实测①：引号引用里的「我要复习错题」不是命令（整段无卡）。"""
    llm.text = "这句话的意思是：说话人想复习错题。"
    cards = _cards_of(_chat(client, "我把错题存进题本了，请解释这句话：『我要复习错题』"))
    assert cards == []


def test_statement_segment_only_silences_itself(client, llm):
    """返工实测②：陈述只静默所在段——「今天帮我复习错题」照常出卡。"""
    llm.text = "好的。"
    cards = _cards_of(_chat(client, "我昨天复习了物理，今天帮我复习错题"))
    assert _actions(cards) == ["open_error_review"]
    # 不借陈述段的学科（物理）——本段无学科
    assert "subject" not in (cards[0]["payload"] or {})


def test_multi_intent_keeps_two_products(client, llm):
    """返工实测③：多诉求多产物——题本卡 + 计时卡，学科时长各自独立。"""
    llm.text = "好的，先复习再计时。"
    cards = _cards_of(_chat(client, "先复习数学错题，再计时30分钟复习物理"))
    actions = _actions(cards)
    assert "open_error_review" in actions
    book = next(c for c in cards if (c.get("payload") or {}).get("action") == "open_error_review")
    assert book["payload"]["subject"] == "SX"
    start = [c for c in cards if _is_start_like(c)]
    assert start and start[0]["payload"]["goal"]["subject"] == "WL"
    assert start[0]["payload"]["plan"]["availableMinutes"] == 30


def test_past_statement_no_card(client, llm):
    llm.text = "嗯，坚持得不错。"
    assert _cards_of(_chat(client, "我昨天复习了物理")) == []


def test_negation_and_meta_no_card(client, llm):
    for text in ("我不想复习", "复习是什么意思", "老师说复习"):
        llm.text = "好的。"
        assert _cards_of(_chat(client, text)) == [], text


def test_model_self_generated_review_actions_rejected(client, llm):
    llm.text = _card_json(
        [
            {"type": "confirmation", "title": "复习", "payload": {"action": "open_error_review"}},
            {"type": "confirmation", "title": "选择", "payload": {"action": "choose_review_path"}},
        ]
    )
    assert _cards_of(_chat(client, "今天天气不错")) == []


def test_model_start_card_for_review_request_is_blocked(client, llm):
    llm.text = _card_json(
        [
            {
                "type": "confirmation",
                "title": "开始专注",
                "payload": {
                    "action": "start_study",
                    "goal": {"subject": "SX", "title": "数学复习", "description": ""},
                    "plan": {"availableMinutes": 25},
                    "task": "数学 · 复习",
                },
            }
        ]
    )
    cards = _cards_of(_chat(client, "复习错题"))
    assert _actions(cards) == ["open_error_review"]


def test_other_legit_cards_kept(client, llm):
    llm.text = _card_json(
        [
            {
                "type": "confirmation",
                "title": "建个目标",
                "payload": {"action": "create_goal", "goal": {"subject": "SX", "title": "期中 90 分"}},
            },
            {
                "type": "confirmation",
                "title": "开始专注",
                "payload": {
                    "action": "start_study",
                    "goal": {"subject": "SX", "title": "数学复习", "description": ""},
                    "task": "数学 · 复习",
                },
            },
        ]
    )
    cards = _cards_of(_chat(client, "复习错题"))
    actions = _actions(cards)
    assert "create_goal" in actions
    assert "open_error_review" in actions
    assert not any(_is_start_like(c) for c in cards)


def test_mixed_request_keeps_independent_intent(client, llm):
    llm.text = "先复习错题，再告诉我半小时想做什么。"
    cards = _cards_of(_chat(client, "先复习错题，再帮我安排半小时"))
    assert _actions(cards) == ["open_error_review"]
    p = cards[0]["payload"]
    assert "plan" not in p and "subject" not in p


def test_crisis_preempts_review_routing(client, llm):
    llm.text = "（不应被调用）"
    resp = _chat(client, "复习压力好大，我真的不想活了")
    assert resp.status_code == 200
    body = resp.json()
    assert body["crisis"] is True
    assert body["cards"] == []
    assert llm.prompts == []


def test_ephemeral_review_unchanged(client, llm):
    llm.text = "浮窗只做基础问答。"
    resp = _chat(client, "我要复习", ephemeral=True)
    assert resp.status_code == 200
    assert resp.json()["cards"] == []


def test_refs_do_not_turn_round_into_action(client, llm):
    llm.text = "好的，继续。"
    cards = _cards_of(
        _chat(
            client,
            "帮我看看这个计划",
            structuredPayload={"refs": {"planId": "p_1", "subject": "SX"}},
        )
    )
    assert not any(a in ("open_error_review", "choose_review_path") for a in _actions(cards))


def test_previous_turn_does_not_turn_round_into_action(client, llm):
    llm.text = "你想怎么复习？"
    _chat(client, "我要复习")
    llm.text = "好的。"
    assert _cards_of(_chat(client, "好的")) == []


# ================================================================ 返工附加：blocked / 删卡保卡


def test_safety_blocked_preempts_cards(client, llm):
    """真实安全审核拒绝优先：不继续加任何动作卡（即使正文是复习请求）。"""
    llm.text = "你真笨，这都不会。"  # 命中 _BLOCKED_PATTERNS 贬低打击
    cards = _cards_of(_chat(client, "复习错题"))
    assert cards == []


def test_mock_no_output_keeps_fallback_cards(client, llm):
    """mock/失败无输出 ≠ 安全拒绝：既有确定性兜底照旧（安排半小时仍出卡）。"""
    llm.text = None
    cards = _cards_of(_chat(client, "安排半小时复习物理"))
    start = [c for c in cards if _is_start_like(c)]
    assert start, "无输出时应维持既有兜底（不是审核拒绝，不能拦卡）"


def _seed_archived_goal():
    db = SessionLocal()
    try:
        db.add(
            GoalORM(
                id="g_2c_archived",
                user_id=U,
                type="short_term",
                subject="SX",
                title="已完成的旧目标",
                status="archived",
                outcome="achieved",
            )
        )
        db.commit()
    finally:
        db.close()


def test_delete_fallback_keeps_other_confirmation_cards(client, llm):
    """删目标兜底：只追加删除卡，不清空其他合法确认卡；reply 与生成卡一致。"""
    _seed_archived_goal()

    llm.text = _card_json(
        [
            {
                "type": "confirmation",
                "title": "建个目标",
                "payload": {"action": "create_goal", "goal": {"subject": "SX", "title": "新目标"}},
            }
        ]
    )
    resp = _chat(client, "删除已归档的目标")
    cards = _cards_of(resp)
    actions = _actions(cards)
    assert "delete_goal" in actions  # 兜底删除卡
    assert "create_goal" in actions, "合法确认卡不得被删目标兜底清空"
    reply = resp.json()["reply"]
    assert "归档目标" in reply  # 文案与删除卡一致
    assert "其他请求" in reply  # 同轮还有其他卡时一并提及


def test_safety_blocked_no_study_fallback_card(client, llm):
    """二轮返工：审核拒绝 + 安排半小时复习物理 → 通用开始学习兜底也不得触发出卡，
    回退文案保持审核 FALLBACK（不被任何兜底改写）。"""
    llm.text = "你真笨，这都不会。"  # 命中审核
    resp = _chat(client, "安排半小时复习物理")
    assert _cards_of(resp) == []
    assert resp.json()["reply"] == chat_engine._FALLBACK_REPLY


def test_safety_blocked_no_delete_card_and_keeps_fallback_reply(client, llm):
    """二轮返工：审核拒绝 + 请求删除唯一已归档目标 → 无卡，reply 保持审核回退文案
    （删除兜底不得覆盖拒绝回复）。"""
    _seed_archived_goal()
    llm.text = "你真笨，这都不会。"
    resp = _chat(client, "删除已归档的目标")
    assert _cards_of(resp) == []
    assert resp.json()["reply"] == chat_engine._FALLBACK_REPLY


def test_blocked_reply_profile_increments_not_persisted(client, llm):
    """二轮返工：被拒回复里的画像增量不落库。"""
    from models.chat import UserProfile

    llm.text = (
        "你真笨，这都不会。\n"
        + "```profile\n"
        + json.dumps(
            {"items": [{"group": "learning", "key": "blocked_key", "value": "不该落库"}]},
            ensure_ascii=False,
        )
        + "\n```"
    )
    resp = _chat(client, "随便说点什么")
    assert resp.json()["reply"] == chat_engine._FALLBACK_REPLY
    db = SessionLocal()
    try:
        hit = (
            db.query(UserProfile)
            .filter(UserProfile.user_id == U, UserProfile.key == "blocked_key")
            .count()
        )
        assert hit == 0, "被拒回复的画像增量不得落库"
    finally:
        db.close()


def test_mock_no_output_delete_fallback_still_works(client, llm):
    """无输出（mock）≠ 审核拒绝：删除兜底照旧生效（不能因上一轮收口被误伤）。"""
    _seed_archived_goal()
    llm.text = None
    cards = _cards_of(_chat(client, "删除已归档的目标"))
    assert "delete_goal" in _actions(cards)
