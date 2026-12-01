"""2C 主对话复习意图分流测试（契约 v1.28.0 ChatCard.payload 判例）。

两层：
- A. 分流判定（`_route_review_intent` 直接单测）——原始正文 → open/choose/silent/None；
- B. API 级卡片行为（/api/v1/chat + 捕获型 provider）——服务端出卡、拒绝模型
  自行生成两个新 action、按诉求去重拦冲突 start 卡、保留其他合法卡、危机优先、
  浮窗/引用/前轮不把本轮变成动作。
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import chat_engine
from config import settings

U = "u_2c1"


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(settings, "allow_insecure_user_header", True, raising=False)
    from main import app

    return TestClient(app)


class _Provider:
    """可控 provider：text 由测试指定（capturing prompt 备查）。"""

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


# ================================================================ A. 分流判定


@pytest.mark.parametrize(
    "content,expected",
    [
        # 歧义 → 二选一
        ("我要复习", "choose_review_path"),
        ("我想复习数学", "choose_review_path"),
        ("复习一下吧", "choose_review_path"),
        # 明确题本对象 → 复习题本（带时长也不启动计时）
        ("复习错题", "open_error_review"),
        ("复习一下错题本", "open_error_review"),
        ("看看今天到期的数学题", "open_error_review"),
        ("复习半小时错题", "open_error_review"),
        # 明确安排/计时 → 交回既有 start_study 路径
        ("安排半小时复习物理", None),
        ("计时 30 分钟复习物理", None),
        # 否定 / 陈述过去 / 定义问句 / 转述 → 静默
        ("我不想复习", "silent"),
        ("今天没时间复习", "silent"),
        ("我昨天复习了物理", "silent"),
        ("复习是什么意思", "silent"),
        ("怎么复习", "silent"),
        ("老师说复习", "silent"),
        ("听说要复习", "silent"),
        # 收紧验证：单字「没/别」不得误伤正常复习请求
        ("没听懂这道错题，帮我复习", "open_error_review"),
        # 与复习无关
        ("区别是什么", None),
        ("帮我建个目标", None),
        ("", None),
    ],
)
def test_route_review_intent(content, expected):
    assert chat_engine._route_review_intent(content) == expected


# ================================================================ B. API 级卡片行为


def test_vague_review_gets_choose_card(client, llm):
    """「我要复习」→ 二选一卡；payload 仅 action（不冒充 start 卡）。"""
    llm.text = "你想怎么复习？"
    cards = _cards_of(_chat(client, "我要复习"))
    assert len(cards) == 1
    card = cards[0]
    assert card["type"] == "confirmation"
    assert (card["payload"] or {}).get("action") == "choose_review_path"
    assert "subject" not in (card["payload"] or {})
    # 不写 goal/plan/task——否则会被误判成开始学习卡
    for k in ("goal", "plan", "task"):
        assert k not in (card["payload"] or {})


def test_subject_carried_when_unique(client, llm):
    """「我想复习数学」→ choose + subject=SX。"""
    llm.text = "你想怎么复习？"
    cards = _cards_of(_chat(client, "我想复习数学"))
    assert _actions(cards) == ["choose_review_path"]
    assert cards[0]["payload"]["subject"] == "SX"


def test_error_book_object_gets_open_card(client, llm):
    """「复习错题」→ 单按钮复习题本；不启动计时。"""
    llm.text = "好的，去题本复习吧。"
    cards = _cards_of(_chat(client, "复习错题"))
    assert _actions(cards) == ["open_error_review"]
    assert cards[0]["payload"]["action"] == "open_error_review"


def test_review_with_duration_keeps_error_book(client, llm):
    """「复习半小时错题」→ 仍复习题本（payload 无 plan/minutes，不启动计时）。"""
    llm.text = "好的。"
    cards = _cards_of(_chat(client, "复习半小时错题"))
    assert _actions(cards) == ["open_error_review"]
    p = cards[0]["payload"]
    assert "plan" not in p and "task" not in p


def test_schedule_with_duration_keeps_subject_and_minutes(client, llm):
    """「安排半小时复习物理」→ 既有 start_study 卡，保留学科和时长（半小时=30）。"""
    llm.text = "为你安排。"
    cards = _cards_of(_chat(client, "安排半小时复习物理"))
    start = [c for c in cards if _is_start_like(c)]
    assert len(start) == 1, cards
    p = start[0]["payload"]
    assert p["goal"]["subject"] == "WL"
    assert p["plan"]["availableMinutes"] == 30


def test_half_hour_synonyms_in_study_card(client, llm):
    """半小时同义：时钟 30 分钟、「一个小时」=60。"""
    llm.text = "为你安排。"
    cards = _cards_of(_chat(client, "计时 30 分钟复习物理"))
    start = [c for c in cards if _is_start_like(c)]
    assert start and start[0]["payload"]["plan"]["availableMinutes"] == 30

    cards2 = _cards_of(_chat(client, "安排一个小时复习英语"))
    start2 = [c for c in cards2 if _is_start_like(c)]
    assert start2 and start2[0]["payload"]["plan"]["availableMinutes"] == 60


def test_past_statement_no_card(client, llm):
    """「我昨天复习了物理」→ 不出卡（模型卡与 study 兜底都被拦）。"""
    llm.text = "嗯，坚持得不错。"
    cards = _cards_of(_chat(client, "我昨天复习了物理"))
    assert cards == []


def test_negation_and_meta_no_card(client, llm):
    for text in ("我不想复习", "复习是什么意思", "老师说复习"):
        llm.text = "好的。"
        assert _cards_of(_chat(client, text)) == [], text


def test_model_self_generated_review_actions_rejected(client, llm):
    """模型自行生成两个新 action → 一律剥离（只接受服务端生成）。"""
    llm.text = _card_json(
        [
            {"type": "confirmation", "title": "复习", "payload": {"action": "open_error_review"}},
            {"type": "confirmation", "title": "选择", "payload": {"action": "choose_review_path"}},
        ]
    )
    cards = _cards_of(_chat(client, "今天天气不错"))
    assert cards == []


def test_model_start_card_for_review_request_is_blocked(client, llm):
    """「复习错题」下模型给 start_study（任务含复习）→ 按诉求去重拦掉，只留服务端卡。"""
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
    """同轮其他明确请求的合法卡（建目标）保留。"""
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
    assert "create_goal" in actions  # 其他诉求保留
    assert "open_error_review" in actions  # 服务端分流卡
    assert not any(_is_start_like(c) for c in cards)  # 同诉求 start 卡被拦


def test_mixed_request_keeps_independent_intent(client, llm):
    """「先复习错题，再帮我安排半小时」→ 题本卡在；安排缺独立信息不借题本诉求。"""
    llm.text = "先复习错题，再告诉我半小时想做什么。"
    cards = _cards_of(_chat(client, "先复习错题，再帮我安排半小时"))
    assert _actions(cards) == ["open_error_review"]
    p = cards[0]["payload"]
    # 不替用户从复习诉求借学科/时长
    assert "plan" not in p and "subject" not in p


def test_crisis_preempts_review_routing(client, llm):
    """危机优先：复习+危机内容 → 危机转介在分流之前，不出卡。"""
    llm.text = "（不应被调用）"
    resp = _chat(client, "复习压力好大，我真的不想活了")
    assert resp.status_code == 200
    body = resp.json()
    assert body["crisis"] is True
    assert body["cards"] == []
    assert llm.prompts == []  # 危机本地转介，不调模型


def test_ephemeral_review_unchanged(client, llm):
    """随手问浮窗：复习词不触发任何卡（受限问答不出卡，行为不变）。"""
    llm.text = "浮窗只做基础问答。"
    resp = _chat(client, "我要复习", ephemeral=True)
    assert resp.status_code == 200
    assert resp.json()["cards"] == []


def test_refs_do_not_turn_round_into_action(client, llm):
    """引用（structuredPayload）不把本轮变成动作：正文无复习词 → 不出复习卡。"""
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
    """前轮历史不把本轮变成动作：上一轮「我要复习」，这轮「好的」不出卡。"""
    llm.text = "你想怎么复习？"
    _chat(client, "我要复习")  # 第一轮出 choose 卡（已断言过）
    llm.text = "好的。"
    cards = _cards_of(_chat(client, "好的"))
    assert cards == []


def _is_start_like(card: dict) -> bool:
    """开始学习类卡（create_goal 卡也带 goal，不能只凭 goal 判——用 action/plan/task）。"""
    p = card.get("payload") or {}
    return card.get("type") == "confirmation" and (
        p.get("action") == "start_study" or bool(p.get("plan") or p.get("task"))
    )
