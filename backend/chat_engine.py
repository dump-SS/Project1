"""Chat 内核编排层（B 板块 M1 最小真链路）。

职责：意图管道 → 上下文栈 → 画像按意图注入 → LLM → 情绪安全/危机 → usage_ledger 留痕。
不含 HTTP 逻辑（在 routes/chat.py）。

最小真链路范围（本批交付）：
- 单轮真实问答：调 llm_provider，失败/被审走温和兜底
- 意图三通道（D3）：斜杠命令 / 按钮（显式 intent）/ 模型裸判（返回 None 交模型）
- 单对话 + 上下文栈（D2/D36）：深度=3、LIFO、会话级；超限最旧者「沉降」留痕
- 危机信号 L3 转介（D37）：确定性前置检查，不过 LLM，事件细节绝不进画像
- 画像四组按意图选组注入（D50 读侧）：只读 user_profiles，不全量注入
- usage_ledger 数值流水：token 估算、cost 暂记 0（pilot 定价后置）

显式延后（见 handoff / 契约）：
- 划选两条路径（D51）、常用语（D23）、语言风格写画像（#20）→ M2
- 画像「模型隐式提取写入」（D50 写侧）、话题摘要生成（#34）→ M1 后续
- 多产物结构化卡片解析 → M1 后续（响应已预留 cards 字段）
"""
from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from config import settings
from llm_provider import get_provider
from models.chat import ChatRawMessage, ChatSession, TopicSummary, UserProfile
from models.governance import UsageLedger
from privacy_filter import sanitize_text
from safety_filter import CRISIS_RESPONSE, check as safety_check, crisis_check
from schemas.chat import ChatCard, ChatReply, ChatStructuredPayload
from usage_ledger import begin_call as _usage_begin_call
from usage_ledger import recorded_real_usage

logger = logging.getLogger(__name__)

# ---------- 常量（口径集中在配置或此常量区，不散落在各调用点） ----------
STACK_DEPTH = 3        # 上下文栈深度（D36）
RAW_TTL_DAYS = 30      # 对话原文留存窗口（§3.8.3）
SESSION_AGING_DAYS = 7  # 会话老化阈值（§3.8.1）
MAX_RECENT_TURNS = 6    # 供模型衔接的最近轮次（不是历史列表）

# #34 跨登录话题摘要：离开 AI 页超过该时长视为「会话结束」的冷启动，
# 冷启动时才从保留原文按需生成摘要（短离开跳过，不按每次切页生成）。
SUMMARY_IDLE_HOURS = 12

# 问候语骨架（§1.3「预设骨架 + 动态填充」：摘要只填进 AGAIN 的 {summary}）
_GREETING_FIRST = "嗨，我是你的 AI 学习助手。今天想从哪开始？"
_GREETING_REOPEN = "好久不见，欢迎回来。接着上次的继续，还是换个新目标？"
_GREETING_SHORT = "我又回来啦。接着刚才的继续，还是想聊点别的？"
_GREETING_AGAIN = "好久不见！上次我们聊到：{summary}。今天想学点什么？"

# 画像四组（D50）。组名与 user_profiles.profile_group 对齐。
_PROFILE_GROUPS = ("learning", "state", "attribution", "interest")

_KNOWN_INTENTS = {"chat", "search", "explain", "practice", "task", "goal", "question", "emotional"}

# 斜杠命令 → 意图（D3 第一通道）。与 chat_system.txt 的斜杠命令对齐。
_SLASH_INTENTS = {
    "/搜题": "search",
    "/查": "search",
    "/讲知识点": "explain",
    "/讲题": "explain",
    "/讲": "explain",
    "/出题": "practice",
    "/练": "practice",
    "/计划": "task",
    "/建任务": "task",
    "/目标": "goal",
    "/问": "question",
}

# 意图 → 注入的画像组（D50：按意图选组，不全量注入）
_INTENT_PROFILE_GROUPS: dict[str, list[str]] = {
    "search": ["learning", "attribution"],
    "explain": ["learning", "attribution"],
    "practice": ["learning", "attribution"],
    "question": ["learning", "attribution"],
    "task": ["learning", "state"],
    "goal": ["learning", "state"],
    "emotional": ["state"],
    "chat": ["interest"],
}

_FALLBACK_REPLY = "我暂时接不上你的话，能换个说法再跟我说一次吗？"

# 知识帮助类意图：命中时先检索知识点库，把真实 pointId 注入，供出「知识点卡」引用
_KNOWLEDGE_INTENTS = {"search", "explain", "practice", "question"}

# 专注动作确定性兜底：中文学科词 → 学科码（与 schemas.enums.Subject 对齐）
_STUDY_SUBJECT_MAP = {
    "数学": "SX", "英语": "YY", "英文": "YY", "物理": "WL", "化学": "HX",
    "语文": "YW", "历史": "LS", "地理": "DL", "政治": "ZZ", "生物": "SW",
}
# 动作触发词：命中的才走确定性兜底，避免把普通聊天误判成「开始专注」
_STUDY_ACTION_RE = re.compile(r"专注|番茄钟|背书|背单词|背诵|刷题|做题|自习|想学|开始学|学一下|学一会|学一会儿|复习|写作业|预习")
# 时长：如「20分钟」「30 分」「25min」（10–600 收口）
_STUDY_MINUTES_RE = re.compile(r"(\d{1,3})\s*(?:分钟|分|min(?:utes?)?)", re.IGNORECASE)
# 任务方向：从用户原话抽具体学习动作，让计时页任务文案对接用户输入而非学科模板
_STUDY_DIRECTION_MAP = {
    "背单词": "背单词", "背书": "背书", "背诵": "背书",
    "刷题": "刷题", "做题": "刷题",
    "复习": "复习", "预习": "预习",
    "写作业": "写作业", "做作业": "写作业",
}

# ---------------- 2C（契约 v1.28.0）：主对话复习意图分流 ----------------
# 判例依据**原始本轮用户正文**（content），不把引用/历史/模型生成文本当命令。
# 两个服务端生成的 action（模型自行生成的一律剥离）：
REVIEW_ACTION_OPEN = "open_error_review"       # 单按钮「复习题本」
REVIEW_ACTION_CHOOSE = "choose_review_path"    # 二选一「复习题本／安排复习时间」
_SERVER_ONLY_CARD_ACTIONS = {REVIEW_ACTION_OPEN, REVIEW_ACTION_CHOOSE}

#: 复习相关词（出现才进入分流判定）
_REVIEW_WORD_RE = re.compile(r"复习|错题|题本|到期")
#: 明确题本对象（错题/题本/到期题）→ 直接去题本，不启动计时
_REVIEW_BOOK_OBJECT_RE = re.compile(r"错题|题本|错题本|到期(?:的|题)?")
#: 明确安排/计时信号 → 走既有计划/开始学习确认路径（保留学科与时长）
_REVIEW_SCHEDULE_RE = re.compile(r"安排|计时|定个?时|定时|专注|开始学|番茄钟|自习")
#: 否定（我不想复习）：复习词不构成动作。刻意**整词化**——单字「没/别/不」
#: 会误伤「没听懂，帮我复习」「区别」「别的科目」这类正常请求。
_REVIEW_NEGATION_RE = re.compile(
    r"不(?:太)?想(?:再|去)?复习|不复习|不用复习|不要复习|不必复习"
    r"|别(?:再)?复习|没复习|没(?:有)?(?:时间|空|工夫|功夫)(?:复习|看书|刷题)?"
)
#: 陈述过去（我昨天复习了物理）：不是本轮的复习请求。
#: 刻意不收「上午/下午/晚上」——它们不必然是过去（「晚上复习物理」是安排）。
_REVIEW_PAST_RE = re.compile(
    r"(?:昨天|前天|上周[一二三四五六日天]?|之前|已经|刚刚|刚才).{0,6}复习"
    r"|复习(?:了|过|完)"
)
#: 定义/元问题（复习是什么意思 / 怎么复习 / 为什么要复习）。
#: 刻意不强匹配裸「什么意思」——离复习很远的客套问句不该让整轮静默。
_REVIEW_META_RE = re.compile(
    r"复习(?:是)?(?:什么|啥)(?:意思|东西)?|(?:什么|啥)(?:是|叫)复习"
    r"|(?:怎么|如何|怎样|为什么|为什么要|需不需要|要不要)复习"
)
#: 转述（老师说复习 / 听说要复习）：不构成本轮动作
_REVIEW_REPORTED_RE = re.compile(
    r"(?:老师|妈妈|爸爸|家长|同学|别人|他|她|他们).{0,6}(?:说|讲|要求|建议|布置).{0,6}复习"
    r"|听说.{0,6}复习"
)

#: 中文数字（完整串，不许吃尾数）：二十五 / 十一 / 一百五十 / 半
_CN_DURATION_RE = re.compile(r"(半|[一二两三四五六七八九十百]+|\d{1,3})\s*(?:个)?\s*(小时|钟头|分钟|分)")
#: 模糊时长（二十几分钟/十几分钟）：整段判不支持，不吃尾数也不硬猜默认
_VAGUE_DURATION_RE = re.compile(
    r"(?:[一二两三四五六七八九十百\d]+)\s*几\s*(?:分钟|分|小时|钟头)"
    r"|十几|二十几|三十几|几十|[几数]\s*(?:分钟|分|小时|钟头)"
)
_CN_DIGITS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9}


def _cn_to_number(raw: str) -> float | None:
    """中文数字串 → 数值：半=0.5、十=10、十一=11、二十五=25、一百五十=150。

    解析不出（含「几」等模糊成分）返回 None——**整段判不支持**，绝不截尾数。
    """
    if raw == "半":
        return 0.5
    total = 0.0
    s = raw
    if "百" in s:
        head, _, rest = s.partition("百")
        total += (_CN_DIGITS.get(head, 1) if head else 1) * 100
        s = rest
    if "十" in s:
        head, _, rest = s.partition("十")
        total += (_CN_DIGITS.get(head, 1) if head else 1) * 10
        s = rest
    if s:
        if s in _CN_DIGITS:
            total += _CN_DIGITS[s]
        else:
            return None
    return total or None


def _parse_duration_minutes(text: str) -> int | None:
    """从原话抽时长（分钟）：阿拉伯数字优先（30分钟/30min），再完整中文数字
    （半小时=30 / 一个小时=60 / 二十五分钟=25 / 十一分钟=11）。模糊时长返回 None。"""
    m = _STUDY_MINUTES_RE.search(text)
    if m:
        return int(m.group(1))
    m = _CN_DURATION_RE.search(text)
    if m:
        value = _cn_to_number(m.group(1))
        if value is None:
            return None
        unit = m.group(2)
        return int(round(value * (60 if unit in ("小时", "钟头") else 1)))
    return None


def _unique_study_subject(text: str) -> tuple[str, str] | None:
    """正文里**唯一**识别出的学科（中文学科词映射）。多学科并列时返回 None（歧义不传）。"""
    codes: list[tuple[str, str]] = []
    for cn, code in _STUDY_SUBJECT_MAP.items():
        if cn in text:
            codes.append((code, cn))
    uniq = {code for code, _ in codes}
    if len(uniq) != 1:
        return None
    code = next(iter(uniq))
    cn = next(cn for c, cn in codes if c == code)
    return code, cn


#: 引号引用内的内容不是本轮命令——判定前剥离（『』「」「」成对）
_QUOTED_RE = re.compile(r"[『「“]([^』」”]*)[』」”]")
#: 请求/意愿标记：段内出现才算「请求」；纯「了」结尾又无标记 = 汇报/陈述
_REQUEST_MARK_RE = re.compile(r"要|想|帮|请|来|开始|安排|计时|吧|一下|准备|该|给|替我|麻烦")
_SEGMENT_SPLIT_RE = re.compile(r"[，。；！？,;!?\n]+")


def _strip_quoted(text: str) -> str:
    """剥离成对引号内的引用内容——「请解释这句话：『我要复习错题』」里的引语不是命令。"""
    return _QUOTED_RE.sub(" ", text or "")


def _split_segments(text: str) -> list[str]:
    """剥掉引用后按标点分句：陈述/否定**只影响所在诉求段**，不吞掉整句。"""
    stripped = _strip_quoted(text)
    return [s.strip() for s in _SEGMENT_SPLIT_RE.split(stripped) if s.strip()]


def _segment_review_intent(seg: str) -> str | None:
    """单段复习意图（只看本段）：

    'open'   明确题本对象（错题/题本/到期题）——带时长也保留题本、不启动计时；
    'start'  明确安排/计时——本段独立走既有 start_study 路径（保留本段学科时长）；
    'choose' 裸复习/复习+学科——二选一；
    'silent' 否定/陈述过去/定义问句/转述/完成陈述——**只静默本段**；
    None     与复习无关（其他诉求原样保留）。
    """
    text = (seg or "").strip()
    if not text or not _REVIEW_WORD_RE.search(text):
        return None
    # 不动作优先：否定 / 陈述过去 / 定义问句 / 转述
    if (
        _REVIEW_NEGATION_RE.search(text)
        or _REVIEW_PAST_RE.search(text)
        or _REVIEW_META_RE.search(text)
        or _REVIEW_REPORTED_RE.search(text)
    ):
        return "silent"
    # 完成体陈述（「我把错题存进题本了」）且无请求标记 → 汇报而非请求
    if text.rstrip().endswith("了") and not _REQUEST_MARK_RE.search(text):
        return "silent"
    # 明确安排/计时 → 本段独立出 start 卡（顺序在题本对象之前：有「安排」时按安排走）
    if _REVIEW_SCHEDULE_RE.search(text):
        return "start"
    # 明确题本对象 → 复习题本（带时长也不启动计时）
    if _REVIEW_BOOK_OBJECT_RE.search(text):
        return REVIEW_ACTION_OPEN
    # 裸复习 / 复习+学科 → 二选一
    return REVIEW_ACTION_CHOOSE


def _analyze_review_intents(content: str) -> dict:
    """把正文按**独立诉求段**聚合（2C 返工 2026-12-01）：

    - 剥离引号引用；按标点分句；逐段判定——陈述/否定只静默所在段，
    不会吞掉同句其他诉求；多诉求按多产物原则分别产出；
    - 学科/时长只从**本段**提取，绝不从另一诉求借用。

    返回：
    - action: (action, subject | None) —— 首个动作段（choose 之后遇到 open 时取更明确的 open）
    - start_segments: [seg] —— 明确安排/计时的段（逐段出 start_study 卡）
    - any_review_segment: bool —— 是否出现过复习相关段（命中则不跑整句 study 兜底，防借诉求）
    - silent_only: bool —— 只有静默复习段（否定/陈述等），无动作无安排
    """
    actions: list[tuple[str, tuple[str, str] | None]] = []
    start_segments: list[str] = []
    any_review = False
    saw_silent = False
    for seg in _split_segments(content):
        kind = _segment_review_intent(seg)
        if kind is None:
            continue
        any_review = True
        if kind == "start":
            start_segments.append(seg)
            continue
        if kind == "silent":
            saw_silent = True
            continue
        actions.append((kind, _unique_study_subject(seg)))

    chosen: tuple[str, tuple[str, str] | None] | None = None
    for action, subject in actions:
        if chosen is None:
            chosen = (action, subject)
        elif chosen[0] == REVIEW_ACTION_CHOOSE and action == REVIEW_ACTION_OPEN:
            # 更明确的题本意图优先（「先复习吧，再复习错题」）
            chosen = (action, subject)
    return {
        "action": chosen,
        "start_segments": start_segments,
        "any_review_segment": any_review,
        "silent_only": saw_silent and not actions and not start_segments,
    }


def _build_review_card(
    action: str, subject: tuple[str, str] | None = None
) -> ChatCard:
    """服务端生成 2C 确认卡。payload **仅含 action 及可选 subject**（契约 v1.28.0）。

    刻意不写 goal/plan/task——那两个键会让 `_is_start_card` 把本卡误判成
    「开始学习」卡（study 兜底会去重/替换它）。
    subject 仅在**本诉求段内**明确指定且能唯一识别为题本学科时传（排除 other）。
    """
    payload: dict = {"action": action}
    if subject is not None:
        payload["subject"] = subject[0]

    if action == REVIEW_ACTION_OPEN:
        title = "复习题本"
        summary = "去题本复习今天到期的题"
    else:
        title = "选择复习方式"
        summary = "去题本复习，或安排一段复习时间"
    items = [{"label": "方式", "value": "复习题本" if action == REVIEW_ACTION_OPEN else "复习题本 / 安排时间"}]
    if subject is not None:
        items.insert(0, {"label": "学科", "value": subject[1]})
    return ChatCard(
        type="confirmation",
        title=title,
        display={"summary": summary, "items": items},
        payload=payload,
    )


def _strip_model_review_actions(cards: list[ChatCard]) -> list[ChatCard]:
    """拒绝模型自行生成 2C 的两个新 action——只接受服务端生成的卡。"""
    return [
        c
        for c in cards
        if str((c.payload or {}).get("action")) not in _SERVER_ONLY_CARD_ACTIONS
    ]


def _is_review_start_card(card: ChatCard) -> bool:
    """是否为「同一复习诉求上冲突」的开始学习卡（payload 的 task/title 点名复习）。

    只拦与复习诉求冲突的那种；其他明确请求的卡片（建目标/删目标/非复习任务）
    必须保留（契约：保留同轮明确的合法其他动作和非动作卡）。
    """
    if not _is_start_card(card):
        return False
    p = card.payload or {}
    text = f"{p.get('task') or ''} {card.title or ''}"
    if "复习" in text:
        return True
    if isinstance(p.get("goal"), dict) and "复习" in str(p.get("goal")):
        return True
    return False


def _gen(prefix: str) -> str:
    import uuid
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _utcnow() -> datetime:
    return datetime.utcnow()


def _now_iso() -> str:
    # 栈项 enteredAt 用 ISO 串（避免 naive datetime 序列化歧义）
    return _utcnow().isoformat()


# ---------- 意图管道（D3） ----------

def detect_intent(content: str, explicit_intent: str | None = None) -> str | None:
    """三通道合成：显式按钮 > 斜杠命令 > 模型裸判（返回 None）。

    斜杠/按钮得到确定意图；裸判返回 None，由模型依据 system prompt 自行判定。
    """
    if explicit_intent and explicit_intent in _KNOWN_INTENTS:
        return explicit_intent
    stripped = (content or "").strip()
    if stripped.startswith("/"):
        cmd = stripped.split(maxsplit=1)[0]
        return _SLASH_INTENTS.get(cmd)
    return None


def _intent_to_profile_groups(intent: str | None) -> list[str]:
    if intent in _INTENT_PROFILE_GROUPS:
        return _INTENT_PROFILE_GROUPS[intent]
    # 裸判 / 未知：注入覆盖面最广的两组（学习 + 状态），最安全
    return ["learning", "state"]


def _intent_to_branch_type(intent: str | None) -> str:
    if intent in ("task", "goal"):
        return "task_draft"
    if intent in ("search", "explain", "practice", "question"):
        return "knowledge_help"
    return "chat"


# ---------- 会话与上下文栈（D2 / D36） ----------

def _get_or_create_session(db: Session, user_id: str) -> ChatSession:
    session = db.execute(
        select(ChatSession)
        .where(ChatSession.user_id == user_id)
        .order_by(ChatSession.last_active_at.desc(), ChatSession.id.desc())
        .limit(1)
    ).scalars().first()

    now = _utcnow()
    if session is None:
        session = ChatSession(id=_gen("cs"), user_id=user_id, context_stack_json=None)
        db.add(session)
        db.flush()
        return session

    # 老化：超过阈值清空栈内上下文（沉降物不随会话老化，各走各的 TTL）
    if session.last_active_at is not None and (
        now - session.last_active_at
    ) > timedelta(days=SESSION_AGING_DAYS):
        session.context_stack_json = None
    return session


def _load_stack(session: ChatSession) -> list[dict]:
    if not session.context_stack_json:
        return []
    try:
        data = json.loads(session.context_stack_json)
        if isinstance(data, list):
            return data
    except (json.JSONDecodeError, TypeError):
        logger.warning("[CHAT] 上下文栈 JSON 解析失败，重置为空")
    return []


def _push_branch(stack: list[dict], branch_type: str, intent: str | None) -> list[dict]:
    """压栈（LIFO：栈顶 = 最近）。超限最旧者沉降留痕。"""
    stack.append({
        "branchType": branch_type,
        "intent": intent,
        "step": None,
        "payload": None,
        "enteredAt": _now_iso(),
    })
    while len(stack) > STACK_DEPTH:
        dropped = stack.pop(0)
        logger.info(
            "[CHAT] 上下文栈超限，沉降最旧分支 branchType=%s intent=%s",
            dropped.get("branchType"), dropped.get("intent"),
        )
    return stack


# ---------- 画像注入（D50 读侧） ----------

def _load_profile(db: Session, user_id: str, groups: list[str]) -> list[UserProfile]:
    rows = db.execute(
        select(UserProfile)
        .where(
            UserProfile.user_id == user_id,
            UserProfile.profile_group.in_(groups),
        )
        .order_by(UserProfile.profile_group, UserProfile.updated_at.desc())
    ).scalars().all()
    return list(rows)


def _format_profile(rows: list[UserProfile]) -> str:
    if not rows:
        return "# 关于这个学生，你已知的画像（按意图注入的相关组）\n（暂无相关画像）"
    grouped: dict[str, list[UserProfile]] = {}
    for r in rows:
        grouped.setdefault(r.profile_group, []).append(r)
    lines = ["# 关于这个学生，你已知的画像（只注入与当前意图相关的组，不要编造新的）"]
    for grp in _PROFILE_GROUPS:
        if grp not in grouped:
            continue
        lines.append(f"[{grp}]")
        for e in grouped[grp]:
            lines.append(f"- {e.key}：{e.value}")
    return "\n".join(lines)


# ---------- 语言风格（#20：画像字段，全量注入，变更必告知） ----------

# 风格画像条目的合法 key（chat_system.txt 用 interest/style；语义别名 语言风格 也兼容）
_STYLE_KEYS = ("style", "语言风格")


def _load_style(db: Session, user_id: str) -> str | None:
    """读该学生的语言风格（user_profiles 里 key 为 style/语言风格）。风格独立于意图组，需**全量**注入。"""
    row = db.execute(
        select(UserProfile)
        .where(UserProfile.user_id == user_id, UserProfile.key.in_(_STYLE_KEYS))
        .order_by(UserProfile.updated_at.desc())
        .limit(1)
    ).scalars().first()
    return row.value if row is not None else None


def _format_style(value: str | None) -> str:
    if not value:
        return "# 语言风格\n（保持自然、亲切、简洁的中文，不啰嗦）"
    return f"# 语言风格（用户明确要求，务必严格遵守；若不清晰请先追问确认）\n{value}"


def _format_stack(stack: list[dict]) -> str:
    if not stack:
        return "# 上下文栈\n（空）"
    lines = ["# 上下文栈（聊到一半的分支；栈顶=最近，切回时可自然承接）"]
    for item in reversed(stack):
        lines.append(f"- [{item.get('branchType')}] intent={item.get('intent')} step={item.get('step')}")
    return "\n".join(lines)


# ---------- prompt 组装 ----------

def _load_file(filename: str) -> str:
    import os
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "prompts", filename), encoding="utf-8") as f:
        return f.read()


def _load_chat_system() -> str:
    """读 chat_system.txt，取 SYSTEM 段作为系统提示词基线（内含 #17/#24/D37 硬约束）。"""
    import re
    text = _load_file("chat_system.txt")
    sys_match = re.search(r"(?m)^#?\s*SYSTEM\s*:\s*$", text)
    user_match = re.search(r"(?m)^#?\s*USER\s*:\s*$", text)
    if not sys_match or not user_match or user_match.start() <= sys_match.end():
        raise ValueError("chat_system.txt 缺少合法的 SYSTEM/USER 分段标记")
    return text[sys_match.end():user_match.start()].strip()


def _build_system_prompt(profile_rows: list[UserProfile], stack: list[dict]) -> str:
    return "\n\n".join([
        _load_chat_system(),
        _format_profile(profile_rows),
        _format_stack(stack),
    ])


def _load_recent_messages(db: Session, user_id: str, session_id: str) -> list[tuple[str, str]]:
    rows = db.execute(
        select(ChatRawMessage)
        .where(
            ChatRawMessage.user_id == user_id,
            ChatRawMessage.session_id == session_id,
        )
        .order_by(ChatRawMessage.created_at.desc(), ChatRawMessage.id.desc())
        .limit(MAX_RECENT_TURNS)
    ).scalars().all()
    return [(r.role, r.content) for r in reversed(rows)]


def _build_user_prompt(
    recent: list[tuple[str, str]],
    content: str,
    intent: str | None,
    structured: "ChatStructuredPayload | None" = None,
) -> str:
    lines: list[str] = []
    if recent:
        lines.append("# 最近这几轮对话（仅用于衔接上下文，不是历史记录，不要主动复述给用户）")
        for role, text in recent:
            who = "用户" if role == "user" else "助手"
            lines.append(f"{who}：{text}")

    # 结构化引用段（D22 卡片点击注入，PR2 / 口径卡三决策 ①②）：
    # 系统提供的实体引用以**独立段落**进 prompt，绝不塞回 content / recent——
    # content 与历史轮次逐字不变（口径卡决策 ②「无兼容层」）。
    # 三键全空（None / 空 dict / 空串）→ 整段不出现；序列化 sort_keys + 不转义
    # 非 ASCII，保证输出确定、测试可逐字断言。
    structured_parts: list[str] = []
    present_keys: list[str] = []
    if structured is not None:
        if structured.instruction and structured.instruction.strip():
            structured_parts.append(f"instruction: {structured.instruction.strip()}")
            present_keys.append("instruction")
        if structured.refs:
            structured_parts.append(
                "refs: " + json.dumps(structured.refs, ensure_ascii=False, sort_keys=True)
            )
            present_keys.append("refs")
        if structured.generated:
            structured_parts.append(
                "generated: " + json.dumps(structured.generated, ensure_ascii=False, sort_keys=True)
            )
            present_keys.append("generated")
    if structured_parts:
        # 可见性（派单 §5）：只记「哪些键在场」+ 两个 dict 的**条目数**，绝不记值。
        # generated 是从用户数据派生的文本（口径卡留口子），refs 里也可能带可识别
        # 信息；日志要能回溯「本轮有没有带结构化引用」，不是把引用内容再复制一份。
        logger.info(
            "[CHAT] 结构化引用 keys=%s refs_entities=%d generated_entries=%d",
            present_keys,
            len(structured.refs) if structured and structured.refs else 0,
            len(structured.generated) if structured and structured.generated else 0,
        )
        lines.append("# 本轮结构化引用（系统提供的实体引用，不是用户原话；不要原样复述给用户看）")
        lines.extend(structured_parts)

    lines.append("# 本轮消息")
    lines.append(content)
    if intent:
        lines.append(f"（已判定意图：{intent}）")
    return "\n".join(lines)


def _build_media_notice(
    media_key: str | None, media: tuple[bytes, str] | None,
) -> str:
    """构造「本轮图片」的 prompt 片段。三种情形：

    1. 没带图（``media_key`` 为空）→ 返回空串，行为与接入前完全一致。
    2. 带着图且取到了 → 告知模型「用户上传了题目图片，图片已附在本条消息里」。
    3. **带着图但没取到** → 明确告知模型「你看不到这张图」，并**禁止它猜**。

    第 3 种是整个功能里最容易出事的地方：R2 抖动 / 用户先删了图，
    模型手上只有一句「用户发了张图」却看不到内容，很容易顺着用户的话编一个答案。
    所以这里给的是**硬指令**（照实说 + 不许编 + 不许反问用户重传来敷衍），
    而不是一句温和的提示。
    """
    if not media_key:
        return ""
    if media is not None:
        return (
            "\n\n# 本轮附带图片\n"
            "用户本轮上传了一张题目图片，已随本条消息附上。"
            "请**结合图片内容**回答；若图片里看不清的部分，明确指出看不清，不要臆测。"
        )
    return (
        "\n\n# ⚠️ 本轮附带图片（读取失败）\n"
        "用户本轮上传了一张题目图片，但**后端没能把图片取回**（对象存储不可用，"
        "或该图片已被删除）。因此**你看不到这张图的内容**。\n"
        "硬性要求：\n"
        "1. 必须在回复里**明确告诉用户你这次看不到他发的图**，不要假装看到了；\n"
        "2. **绝对不要根据用户这句话去猜测、反推或编造题目内容**；\n"
        "3. 不要只回一句「请重新上传」就结束——先按用户文字里已有的信息正常回答，"
        "再用一句话说明图没读到、建议重新上传。\n"
        "（此提示由后端注入，用于防止模型在缺图时幻觉出题目。）"
    )


# ---------- 输出与安全 ----------

# 卡片 JSON 的 fenced code block（模型按 chat_system.txt 协议在回复末尾输出）
_CARD_FENCE_RE = re.compile(r"```(?:json)?[ \t]*\n(.*?)```", re.DOTALL)

# 画像增量 JSON 的 fenced code block（D50 写侧，```profile）
_PROFILE_FENCE_RE = re.compile(r"```profile[ \t]*\n(.*?)```", re.DOTALL)

# 剥离所有 fenced code block（卡片 JSON + profile JSON），剩纯文本给人看
_ALL_FENCE_RE = re.compile(r"```[^\n]*\n.*?```", re.DOTALL)

# 剥离卡片块后若文本为空，用这句回退（避免只回一张卡、没有半句人话）
_CARD_ONLY_REPLY = "已为你准备好，点下面的卡片开始吧。"


def _parse_cards(llm_text: str) -> list[ChatCard]:
    """容错解析回复里夹带的结构化卡片 JSON（D22）。

    支持单卡片对象或卡片数组；任一张解析失败都不影响其余与自由文本——
    Chat 永不因模型格式漂移而 500。
    """
    cards: list[ChatCard] = []
    for m in _CARD_FENCE_RE.finditer(llm_text):
        raw = m.group(1).strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("[CHAT] 卡片 JSON 解析失败，忽略该块")
            continue
        items = [data] if isinstance(data, dict) else data if isinstance(data, list) else []
        for item in items:
            if not isinstance(item, dict) or not item.get("type"):
                continue
            try:
                cards.append(ChatCard.model_validate(item))
            except Exception as e:  # noqa: BLE001 — 单张卡校验失败不影响其它
                logger.warning("[CHAT] 卡片校验失败: %s", e)
    return cards


def _resolve_reply(llm_text: str | None) -> tuple[str, list, bool]:
    """解析模型回复。第三返回值 **只表示真实安全审核拒绝**（2C 返工 2026-12-01）。

    - 无输出（mock/调用失败）→ blocked=False：**既有兜底照旧**（不是审核问题，
      不该拦掉确定性兜底卡）；调用方用 llm_text is None 区分「没输出」；
    - 安全审核拒绝 → blocked=True：调用方必须**不继续加任何动作卡**
      （实际审核拒绝优先）。
    """
    if not llm_text:
        return _FALLBACK_REPLY, [], False
    passed, reason = safety_check(llm_text)
    if not passed:
        logger.warning("[CHAT] LLM 输出被安全审核拦截: %s", reason)
        return _FALLBACK_REPLY, [], True
    cards = _parse_cards(llm_text)
    # 剥离所有 fenced 块（卡片 + 画像），剩余文本即给人看的话；剥空了就用固定回退句
    reply = _ALL_FENCE_RE.sub("", llm_text).strip() or _CARD_ONLY_REPLY
    return reply, cards, False


def _parse_profile_increments(llm_text: str | None) -> list[dict]:
    """解析回复里夹带的画像增量 JSON（D50 写侧）。

    模型按协议在 ```profile 块里给 {items:[{group,key,value}]}。事件细节不入画像
    由 chat_system.txt 约束，这里再按四组合法 group 取值双重把关。
    """
    increments: list[dict] = []
    for m in _PROFILE_FENCE_RE.finditer(llm_text or ""):
        raw = m.group(1).strip()
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("[CHAT] 画像 JSON 解析失败，忽略")
            continue
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, list):
            continue
        for it in items:
            if not isinstance(it, dict):
                continue
            group = str(it.get("group", "")).strip()
            key = str(it.get("key", "")).strip()
            value = str(it.get("value", "")).strip()
            if group not in _PROFILE_GROUPS or not key or not value:
                continue
            increments.append({"group": group, "key": key, "value": value})
    return increments


def _upsert_profile_increments(db: Session, user_id: str, items: list[dict]) -> None:
    """画像增量落库：同 (user, group, key) 覆盖 value，不新增重复（UniqueConstraint）。"""
    if not items:
        return
    added = 0
    for it in items:
        existing = db.execute(
            select(UserProfile).where(
                UserProfile.user_id == user_id,
                UserProfile.profile_group == it["group"],
                UserProfile.key == it["key"],
            )
        ).scalars().first()
        if existing is not None:
            existing.value = it["value"]
            existing.source = "inferred"
        else:
            db.add(UserProfile(
                id=_gen("up"),
                user_id=user_id,
                profile_group=it["group"],
                key=it["key"],
                value=it["value"],
                source="inferred",
            ))
            added += 1
    logger.info("[CHAT] 画像写侧：新增 %d 条 / 覆盖 %d 条", added, len(items) - added)


def _retrieve_knowledge_points(db: Session, text: str, limit: int = 3) -> list[dict]:
    """从知识点库检索候选（name_fuzzy 关键词匹配，embedding off 时够用）。

    返回真实 {pointId,name,subjectCode}，供注入 prompt 出「知识点卡」——#9 只许用真 pointId。
    """
    from models.knowledge import KnowledgePoint

    q = select(KnowledgePoint).where(KnowledgePoint.enabled.is_(True))
    rows = db.execute(q).scalars().all()

    tokens = re.findall(r"[\u4e00-\u9fff]{2,}", text or "")
    scored: list[tuple[int, KnowledgePoint]] = []
    for p in rows:
        hay = f"{p.code} {p.name} {p.definition or ''}"
        score = sum(1 for t in tokens if t in hay)
        if score > 0:
            scored.append((score, p))
    scored.sort(key=lambda x: -x[0])
    return [
        {"pointId": p.id, "name": p.name, "subjectCode": p.subject_code}
        for _, p in scored[:limit]
    ]


def _format_knowledge_for_prompt(knowledge: list[dict]) -> str:
    """把检索到的知识点格式化成 prompt 片段，约束模型只用这些真 pointId 出卡。"""
    if not knowledge:
        return ""
    lines = ["\n# 相关知识点（出「知识点卡」只能引用下面这些真实 pointId，不得编造）"]
    for k in knowledge:
        lines.append(f"- [{k['pointId']}] {k['name']}")
    return "\n".join(lines)


def _load_goals_context(db: Session, user_id: str) -> str:
    """把该学生的目标清单（含归档）注入 prompt——否则模型看不到有哪些目标，
    删目标/更新目标时只能回问、编出没标题的空卡（#17 防破甲 / 前置可查）。"""
    from models.goal import Goal as GoalORM

    rows = db.execute(
        select(GoalORM)
        .where(GoalORM.user_id == user_id)
        .order_by(GoalORM.status.asc(), GoalORM.created_at.asc())
    ).scalars().all()
    if not rows:
        return ""
    lines = ["\n# 该学生当前的目标清单（含已归档；这里是**唯一可靠**的目标来源，删除/更新务必引用真实 title/subject，绝不猜测）"]
    for g in rows:
        st = "进行中" if g.status == "active" else "已归档"
        lines.append(f"- [{st}] {g.title}（学科={g.subject}，{g.type}）")
    lines.append("\n删除目标时遵循：若用户说「删某个已归档目标/任务」但没指明学科或标题，"
                 "**先看清单里已归档的目标**——只有一个就直接用它生成删除确认卡；有多个则列出让用户选，"
                 "**不要自己猜学科**（如默认数学/地理）。")
    return "\n".join(lines)


def _extract_study_card(content: str) -> ChatCard | None:
    """确定性兜底：从用户原话抽「学科 + 时长」构造专注确认卡。

    模型出卡不稳定 / 漏 goal（学科）时，靠它保证「开始专注类」诉求
    也能稳定把 subject 传给前端建目标 + 生成对应学科的计划——这是
    「学科/任务对上」的兜底，不再依赖模型是否按协议输出卡片。
    """
    text = (content or "").strip()
    if not _STUDY_ACTION_RE.search(text):
        return None

    subject_code: str | None = None
    subject_cn: str | None = None
    for cn, code in _STUDY_SUBJECT_MAP.items():
        if cn in text:
            subject_code = code
            subject_cn = cn
            break

    minutes = _parse_duration_minutes(text)
    # 模糊时长（二十几分钟/十几分钟）：整段判不支持——不吃尾数、也不硬猜默认时长，
    # 不出卡交模型追问（2C 返工单：不能吃尾数）
    if minutes is None and _VAGUE_DURATION_RE.search(text):
        return None

    # 任务方向：命中「背书/刷题/复习…」才够具体，能作为任务文案
    direction = None
    for kw, label in _STUDY_DIRECTION_MAP.items():
        if kw in text:
            direction = label
            break
    # 专注类动作：只有「专注/自习/番茄钟」这类明确的开始动作才允许「通用专注」内容
    is_focus = bool(re.search(r"专注|自习|番茄钟", text))

    # 先问清楚再给卡（#17 / D53 别替用户做决定）：只说「想学地理/学一会儿」而未定内容时，
    # **不产卡、不默认任何内容**（如「基础知识点复习」），交回模型先追问学哪个方向。
    # 有具体方向；或明确时长 + 专注动作 → 才出开始卡。
    if direction is None and not (is_focus and minutes is not None):
        return None
    # 学科、时长至少要有一个，否则不值得出卡
    if subject_code is None and minutes is None:
        return None

    if subject_code is None:
        subject_code = "other"
        subject_cn = "综合"
    minutes = min(600, max(10, minutes or 25))

    if direction:
        task_text = f"{subject_cn} · {direction}"
    elif subject_code != "other":
        task_text = f"{subject_cn} · 专注学习"
    else:
        task_text = "专注学习"

    summary = f"为你安排：{task_text}（{minutes} 分钟）"
    return ChatCard(
        type="confirmation",
        title="准备好就开始",
        display={
            "summary": summary,
            "items": [
                {"label": "学科", "value": subject_cn},
                {"label": "任务", "value": task_text},
                {"label": "时长", "value": f"{minutes} 分钟"},
            ],
        },
        payload={
            "goal": {"subject": subject_code, "title": f"{subject_cn}学习", "description": ""},
            "plan": {"availableMinutes": minutes},
            "task": task_text,
        },
    )


def _is_start_card(c: ChatCard) -> bool:
    """判定是否为「开始学习」类确认卡（无论模型给没给 action，看 goal/plan/task）。"""
    if c.type != "confirmation":
        return False
    p = c.payload or {}
    if p.get("action") == "start_study":
        return True
    return bool(p.get("goal") or p.get("plan") or p.get("task"))


def _is_vague_study_request(content: str) -> bool:
    """模糊学习请求：提到学习但**没说具体方向/内容**，也未给「专注+时长」。
    这类请求应只追问方向、**绝不出开始学习卡**（也不默认内容）——与 _extract_study_card 的门槛一致。
    """
    if not _STUDY_ACTION_RE.search(content):
        return False
    if any(kw in content for kw in _STUDY_DIRECTION_MAP):
        return False
    if re.search(r"专注|自习|番茄钟", content) and _STUDY_MINUTES_RE.search(content):
        return False  # 明确「专注+时长」不算模糊
    return True


# 删除目标的确定性兜底（#17 防破甲）：模型若不出卡、或空转问「你要删哪个」，
# 由规则从用户原话识别「删除已归档目标」，命中唯一已归档目标时直接产删除确认卡。
_DELETE_RE = re.compile(r"删(?:除|掉|一下|了)?|移除|清掉")
_ARCHIVED_RE = re.compile(r"已归档|归档|已完成的|已完成|完成的目标|旧目标")


def _extract_delete_card(db: Session, user_id: str, content: str) -> ChatCard | None:
    """确定性兜底：用户要删「已归档目标」且只有**一个**已归档目标 → 产删除确认卡。

    只有「明确是删除 + 明确提到归档 + 且只剩唯一归档目标」才触发，避免猜错目标；
    多个归档 / 没提归档 → 交回模型（本轮不强行出卡）。
    """
    if not _DELETE_RE.search(content) or not _ARCHIVED_RE.search(content):
        return None
    from models.goal import Goal as GoalORM

    archived = db.execute(
        select(GoalORM)
        .where(GoalORM.user_id == user_id, GoalORM.status == "archived")
        .order_by(GoalORM.created_at.asc())
    ).scalars().all()
    if len(archived) != 1:
        return None
    g = archived[0]
    return ChatCard(
        type="confirmation",
        title="确认删除已归档目标",
        display={
            "summary": f"将删除已归档目标「{g.title}」",
            "items": [
                {"label": "目标", "value": g.title},
                {"label": "学科", "value": g.subject},
                {"label": "状态", "value": "已归档"},
            ],
        },
        payload={"action": "delete_goal", "goal": {"subject": g.subject, "title": g.title}},
    )


# ---------- 持久化与留痕 ----------

def _persist_raw(db: Session, user_id: str, session_id: str, role: str, content: str) -> None:
    db.add(ChatRawMessage(
        id=_gen("msg"),
        user_id=user_id,
        session_id=session_id,
        role=role,
        content=content,
        expires_at=_utcnow() + timedelta(days=RAW_TTL_DAYS),
    ))


def _record_usage(db: Session, user_id: str, prompt: str, reply: str) -> None:
    """写 usage_ledger 数值流水（G 后续收敛到 llm_provider 出口）。

    token 估算（provider 不返回 usage）；cost 暂记 0 —— pilot 不收费、定价后置。
    """
    db.add(UsageLedger(
        id=_gen("usage"),
        user_id=user_id,
        feature_tier="chat",
        reasoning_tier="standard",
        model=settings.llm_model or "unknown",
        tokens_in=max(1, len(prompt) // 4),
        tokens_out=max(1, len(reply) // 4),
        cost=0.0,
    ))


# ---------- 主流程 ----------

def _latest_session(db: Session, user_id: str) -> ChatSession | None:
    return db.execute(
        select(ChatSession)
        .where(ChatSession.user_id == user_id)
        .order_by(ChatSession.last_active_at.desc())
        .limit(1)
    ).scalars().first()


def _summarize_previous_period(
    db: Session, user_id: str, session_id: str, boundary: datetime,
) -> str | None:
    """从保留原文（上一段使用周期，早于 boundary、TTL 内）提炼 2-3 条话题摘要。

    仅在冷启动（离开 > SUMMARY_IDLE_HOURS）时按需生成；失败静默返回 None，
    不影响问候语（回落骨架），聊天绝不因摘要失败而 500。
    """
    msgs = db.execute(
        select(ChatRawMessage)
        .where(
            ChatRawMessage.user_id == user_id,
            ChatRawMessage.session_id == session_id,
            ChatRawMessage.created_at < boundary,
        )
        .order_by(ChatRawMessage.created_at.asc())
    ).scalars().all()
    if not msgs:
        return None
    transcript = "\n".join(
        f"{'用户' if m.role == 'user' else '助手'}：{m.content}"
        for m in msgs[-40:]
    )
    prompt = (
        "下面是这位学生上一段 AI 辅导对话的部分原文。请用中文提炼 **2-3 条结构化话题摘要**，"
        "每条一句话，聚焦「上次聊到了什么 / 卡在了哪里 / 有没有留下待办」。"
        "只输出摘要条目，不要客套、不要复述原文、不要代码块。\n\n"
        f"---\n{transcript}\n---\n输出："
    )
    try:
        # ⚠️ data_class 必须显式声明：未声明时 provider 层按「历史调用」直接放行、
        # 出域白名单一律不校验（tests/test_egress_ci.py 守这条）。
        # 这里送出去的是**学生自己在对话里说过的原文**——按 egress_guard 的判定规则
        # 「不看存没存过，看是不是用户主动发起 + 内容是不是用户自己的」，
        # 归 user_error_content（用户内容类），不是 knowledge_raw（后者永不出域）。
        # 用字面量而非 egress_guard.USER_ERROR_CONTENT：CI（test_egress_ci.py）
        # 是静态扫描源码文本的，常量变量会被判为「动态值、无法判定」。
        # 改动此值时必须与 egress_guard.USER_ERROR_CONTENT 同步。
        # user_id（L174）：真实调用必须落 usage_ledger 数值流水且可追溯到用户
        # （pilot 铁律 5）——与主 Chat 同一口径，见 handle_message 的 generate 段。
        out = get_provider().generate(
            prompt,
            context={
                "scene": "chat_topic_summary",
                "data_class": "user_error_content",
                "user_id": user_id,
                "feature_tier": "chat",
            },
        )
    except Exception as e:  # noqa: BLE001 — 摘要失败不阻断问候/聊天
        logger.warning("[CHAT] 话题摘要生成失败: %s", e)
        return None
    if not out:
        return None
    clean = _ALL_FENCE_RE.sub("", out).strip()
    return clean[:500] or None


def _save_topic_summary(db: Session, user_id: str, session_id: str, summary: str) -> None:
    """只保留最近一次「上次聊到」摘要，避免无限累积。"""
    for old in db.execute(
        select(TopicSummary).where(TopicSummary.user_id == user_id)
    ).scalars().all():
        db.delete(old)
    db.add(TopicSummary(
        id=_gen("ts"),
        user_id=user_id,
        session_id=session_id,
        summary=summary,
    ))
    db.commit()
    logger.info("[CHAT] 话题摘要已写入 user=%s", user_id)


def greeting(db: Session, user_id: str) -> dict:
    """回到 AI 页的问候语（#34）。冷启动（距上次交互 > SUMMARY_IDLE_HOURS）时
    从保留原文生成摘要并落库 topic_summaries，填进问候语骨架；短离开不生成。
    """
    session = _latest_session(db, user_id)
    now = _utcnow()
    if session is None:
        # 首次使用：无历史可衔接
        return {"greeting": _GREETING_FIRST, "summary": None, "isColdStart": False, "showGreeting": True}

    last = session.last_active_at
    is_cold = last is None or (now - last) > timedelta(hours=SUMMARY_IDLE_HOURS)
    if not is_cold:
        # 短离开：不生成摘要，仅骨架问候
        return {"greeting": _GREETING_SHORT, "summary": None, "isColdStart": False, "showGreeting": True}

    boundary = now - timedelta(hours=SUMMARY_IDLE_HOURS)
    summary = _summarize_previous_period(db, user_id, session.id, boundary)
    if not summary:
        return {"greeting": _GREETING_REOPEN, "summary": None, "isColdStart": True, "showGreeting": True}
    _save_topic_summary(db, user_id, session.id, summary)
    return {
        "greeting": _GREETING_AGAIN.format(summary=summary),
        "summary": summary,
        "isColdStart": True,
        "showGreeting": True,
    }


def handle_message(
    db: Session, user_id: str, content: str, explicit_intent: str | None = None,
    media_key: str | None = None,
    media: tuple[bytes, str] | None = None,
    structured: ChatStructuredPayload | None = None,
) -> ChatReply:
    """处理一条用户消息，返回 ChatReply。

    调用方（routes/chat.py）持有请求级 db；本函数负责所有落库与留痕。

    ## media / mediaKey（F 板块识图，契约 v1.12.0）

    两个参数刻意分开，因为「请求带了图」与「图真的拿到了」是两件事：

    - ``media`` 有值 → 图片字节已取回，会随本轮一起送模型（多模态）。
    - ``media`` 为 None但 ``media_key`` 有值 → **取图失败**（R2 不可用 / 图已被删）。
      此时**绝不静默按纯文本作答**：下面的 :func:`_build_media_notice` 会往 prompt 里
      注入硬指令，要求模型明确告诉用户「这次看不到图」，不许凭空猜题目内容。
      ——「假装看懂了」比「明说看不到」有害得多。

    ⚠️ 合规：带图时会把用户图片字节经 provider 送去第三方 LLM（用户内容出域）。
    判断与依据见 ``docs/openapi.yaml`` info.description 的 v1.12.0 段
    （lead-1 判断，**待 Skyer 复核**）。本轮不挂 ``knowledge_ai_egress_enabled``，
    与 ``routes/search.py`` 口径不同，该不一致已在契约里显式记录。
    """
    content = (content or "").strip()

    # 1. 危机前置检查。第 1 层确定性（不过 LLM）；第 2 层语义兜底仅在本路径启用——
    #    chat 消息本就要发给 LLM（不产生新增出域），而学习记录 note 属不出域硬约束、
    #    不接兜底（见 safety_filter 模块 docstring）。事件细节绝不进画像。
    #    user_id（L174）：l2 语义兜底也是真实模型调用，落账要可追溯到用户。
    crisis = crisis_check(content, user_id=user_id)
    if crisis.is_crisis:
        if crisis.layer == "l2_semantic" and crisis.usage != (0, 0) and not recorded_real_usage():
            _record_usage(db, user_id, content, CRISIS_RESPONSE)  # 兜底调用计费留痕（provider 未写真实行时才补估算）
        return _handle_crisis(db, user_id, content, crisis)

    intent = detect_intent(content, explicit_intent)
    safe_content = sanitize_text(content) or content

    session = _get_or_create_session(db, user_id)
    stack = _load_stack(session)

    profile_rows = _load_profile(db, user_id, _intent_to_profile_groups(intent))
    recent = _load_recent_messages(db, user_id, session.id)

    system = _build_system_prompt(profile_rows, stack)
    user_prompt = _build_user_prompt(recent, safe_content, intent, structured)

    # 目标/任务意图：注入该学生的目标清单（含归档），让模型删除/更新时能引用真实标题
    if intent in ("task", "goal"):
        goals_ctx = _load_goals_context(db, user_id)
        if goals_ctx:
            system += goals_ctx

    # 知识帮助类意图：检索知识点并把真实 pointId 注入，供模型出「知识点卡」引用（#9 不许编造）
    if intent in _KNOWLEDGE_INTENTS:
        knowledge = _retrieve_knowledge_points(db, safe_content, limit=3)
        user_prompt += _format_knowledge_for_prompt(knowledge)

    # 语言风格（#20）：全量注入（不随意图组），覆盖所有转发——让 AI 按用户要求的风格说话
    system += "\n\n" + _format_style(_load_style(db, user_id))

    # F 板块识图：把「图片看到了 / 没看到」这件事变成 prompt 里的硬指令。
    # 取图失败时这段是**唯一**能让模型不瞎编的抓手，所以它必须是显式指令而不是注释。
    media_notice = _build_media_notice(media_key, media)
    if media_notice:
        user_prompt += media_notice

    logger.info(
        "[CHAT] user=%s intent=%s 注入画像组=%s，注入画像条目=%s（%d 条，只记 key 不记 value）",
        user_id,
        intent,
        _intent_to_profile_groups(intent),
        sorted({e.key for e in profile_rows}),
        len(profile_rows),
    )

    provider = get_provider()
    # 视觉输入：把图片字节编成 data URL，由 provider 拼进 messages 的 content 数组。
    image_ctx: dict = {}
    if media is not None:
        import base64

        raw, mime = media
        image_ctx["image"] = {
            "mime": mime,
            "data_b64": base64.b64encode(raw).decode("ascii"),
            "bytes": len(raw),
        }
        logger.info(
            "[CHAT] 本轮附带图片 user=%s mime=%s bytes=%d（随本轮送模型，属用户内容出域）",
            user_id, mime, len(raw),
        )
    # 🔴 D13：generate（真实 LLM 调用可达 25s~180s）之前，把主 session 的挂起写
    # 全部落盘。否则 _get_or_create_session 的 flush（INSERT/UPDATE）会让本请求
    # session 整个慢调用窗口都持有 SQLite RESERVED 写锁——辅助写（ai_call_logs /
    # usage_ledger，各自独立 SessionLocal）的 INSERT 撞锁，busy timeout 5s 后
    # ROLLBACK，留痕与真实用量双双丢失（矩阵 D13 / E2E §2.2 实证）。
    # commit 后 generate 窗口零持锁；若 generate 失败，用户消息已在库（本轮
    # 兜底文案随后照常落库），行为无回退。
    db.commit()

    # 清一次「已记真实行」标记：本轮 generate 若成功写了真实用量行，标记会置位，
    # 之后就不再补 len//4 估算行（见本函数末尾）。
    _usage_begin_call()
    llm_text = provider.generate(
        user_prompt,
        context={
            "system": system,
            "scene": "chat",
            # ⚠️ data_class 必须写成本dict 里的**字面量**。
            # test_egress_ci._llm_generate_calls 用 AST 扫每个 `.generate(...)`，
            # 要求 context 是字面量 dict 且含 data_class 的常量值；把 context
            # 提成变量会让它判成 <dynamic> 并要求登记豁免（实测会红）。
            # 所以增量字段走 `**image_ctx` 追加，而不是先拼好再传。
            # data_class 按有无图取字面量分支（CI 的 AST 扫描要求字面量）：
            # - 纯文本 → state_plan（板块一沿用，**不能被带图改造动到**，
            #   由 test_chat.py::test_chat_without_media_unchanged_behaviour 守）；
            # - 带图 → user_error_content（用户自己的题面、主动上传求识别，
            #   不是 knowledge_raw 的教材/题库素材）。
            # 门控在路由层（egress_gate.require_egress_consent），这里只声明类目。
            "data_class": "user_error_content" if media is not None else "state_plan",
            # 🔴 传 user_id：没有它 usage_ledger.record_usage 会直接 return（no-op），
            #    导致 usage_ledger 里只剩 len//4 的**估算**，既违反铁律 5
            #    「按用户记录数值成本」，也让「是否撞 max_tokens」永远无法事后定位
            #    （2026-10-18 生产排查就被这个卡住过）。
            "user_id": user_id,
            # 带图与纯文本分开计档：usage_ledger 的 FEATURE_TIERS 里早就有
            # "multimodal"，但一直没有任何调用点用它——这轮正好是它的用武之地。
            "feature_tier": "multimodal" if media is not None else "chat",
            **image_ctx,
        },
    )

    reply, cards, blocked = _resolve_reply(llm_text)

    if blocked:
        # 🔴 实际审核拒绝优先（2C 二轮返工 2026-12-01）：**所有动作生成路径**
        # 一律不进——模型卡、2C 分流卡、开始学习兜底、删除目标兜底全不挂；
        # 被拒回复里的画像增量也不解析落库；回退文案保持原样（不被任何兜底覆盖）。
        # 注意：无输出（mock/调用失败）blocked=False——既有兜底照旧（见 else 分支）。
        cards = []
        _profile_increments: list[dict] = []
    else:
        # ======== 以下仅属于「未被安全审核拒绝」的回复 ========
        # 拒绝模型自行生成两个新 action——只接受服务端生成的卡
        cards = _strip_model_review_actions(cards)

        # 2C（契约 v1.28.0，**只看原始正文 content**——引用/前轮/模型文本不算命令）：
        # 按独立诉求段聚合（剥引号/分句）：陈述与否定只静默所在段，
        # 多诉求多产物，学科/时长只从本段提取、不从另一诉求借用
        routing = _analyze_review_intents(content)
        action_info = routing["action"]
        if action_info is not None:
            action, subject = action_info
            # 同一复习诉求上冲突的模型开始卡按诉求去重拦掉；
            # 其他明确请求的合法卡片（建目标/删目标/非复习任务）原样保留
            cards = [c for c in cards if not _is_review_start_card(c)]
            cards = cards + [_build_review_card(action, subject)]
        elif routing["silent_only"]:
            # 只有否定/陈述/定义/转述段：复习词不构成动作——模型开始卡剥掉
            cards = [c for c in cards if not _is_start_card(c)]

        # 明确安排/计时的**独立诉求段**：逐段出 start_study 卡（本段学科+时长）。
        # 与模型已有 start 卡按 goal 去重，避免同诉求两张卡。
        for seg in routing["start_segments"]:
            start_card = _extract_study_card(seg)
            if start_card is None:
                continue
            same_goal = any(
                c.type == "confirmation"
                and (c.payload or {}).get("action") == "start_study"
                and (c.payload or {}).get("goal") == (start_card.payload or {}).get("goal")
                for c in cards
            )
            if not same_goal:
                cards.append(start_card)

        # 先问清楚再给卡：模型若在模糊学习请求（没说方向/内容）里误出了开始学习卡，
        # 直接剥掉它（它可能就是那张「基础知识点复习」卡）——只留追问文字，不默认内容。
        if _is_vague_study_request(safe_content):
            cards = [c for c in cards if not _is_start_card(c)]

        # 画像写侧（D50）：解析模型提取的画像增量并落库（事件细节不入画像由 prompt + 双重把关）
        _profile_increments = _parse_profile_increments(llm_text)
        _upsert_profile_increments(db, user_id, _profile_increments)

        # 语言风格（#20）：本轮模型识别到用户提了风格要求并写入 → **必须告知用户**已调整
        if any(it["key"] in _STYLE_KEYS for it in _profile_increments) and "风格" not in reply:
            reply = (reply.rstrip("。") + "。已按你的要求调整说话风格。")

        # 专注动作确定性兜底：LLM 没出卡 / 出的卡漏了 goal(subject) 时，
        # 用规则从原话抽「学科 + 时长」补一张，保证学科、任务、时长都能对上。
        # 2C：本轮出现过任何复习相关段（动作/静默/安排）时**跳过整句兜底**——
        # 整句兜底会把别的诉求里的学科时长借给复习诉求（返工单明令禁止）；
        # 「安排半小时复习物理」等安排段已在上方逐段出卡，无需再来一次。
        study_card = None if routing["any_review_segment"] else _extract_study_card(content)
        if study_card is not None:
            valid_subjects = set(_STUDY_SUBJECT_MAP.values())
            has_valid_confirmation = any(
                c.type == "confirmation"
                and isinstance((c.payload or {}).get("goal"), dict)
                and (c.payload or {}).get("goal", {}).get("subject") in valid_subjects
                for c in cards
            )
            if not has_valid_confirmation:
                cards = [c for c in cards if c.type != "confirmation"] + [study_card]

        # 删除已归档目标确定性兜底：模型没出 delete_goal 卡、或空转问标题时，
        # 从原话识别「删除已归档」且只有唯一归档 → 补一张带真实标题的删除确认卡。
        if not any(
            c.type == "confirmation" and str((c.payload or {}).get("action")) == "delete_goal"
            for c in cards
        ):
            delete_card = _extract_delete_card(db, user_id, content)
            if delete_card is not None:
                # 只追加删除卡——**不清空其他合法确认卡**（2C 返工：原实现把
                # 所有 confirmation 卡都清了，会误删同轮复习/建目标等合法卡）
                cards = cards + [delete_card]
                # 生成卡与回复文案一致：覆盖模型的空转问句；同轮还有其他卡时一并提及
                others = [c for c in cards if c is not delete_card and c.type == "confirmation"]
                base = "已定位到你唯一一个已归档目标，确认无误后点下面卡片删除即可。"
                reply = base + ("其他请求也已在下面的卡片里。" if others else "")

    stack = _push_branch(stack, _intent_to_branch_type(intent), intent)
    session.context_stack_json = json.dumps(stack, ensure_ascii=False)
    session.last_active_at = _utcnow()

    _persist_raw(db, user_id, session.id, "user", safe_content)
    _persist_raw(db, user_id, session.id, "assistant", reply)
    # 仅真实调用成功才计费（Mock/失败不产生数值流水）
    #
    # 🔴 2026-10-18：只有在 provider **没有**写下真实用量行时，才补这条估算行。
    # 现在 context 带了 user_id，真实 provider 会经 usage_ledger.record_usage
    # 写入供应商回报的真实 tokens（铁律 5「按用户记录数值成本」）。
    # 两边都写会让一次调用留下两行、token 翻倍；只写估算又查不出是否撞 max_tokens。
    # 标记是线程局部的（usage_ledger.recorded_real_usage），并发安全。
    # 失败（llm_text is None）与 MockProvider 行为不变：不写任何用量行。
    if llm_text is not None and not recorded_real_usage():
        _record_usage(db, user_id, user_prompt, reply)

    db.commit()

    return ChatReply(
        reply=reply,
        intent=intent,
        crisis=False,
        cards=cards,
        session_id=session.id,
        context_stack=stack,
    )


def handle_ephemeral(
    db: Session, user_id: str, content: str, float_context: list[dict] | None = None,
) -> ChatReply:
    """随手问浮窗（受限 Chat 基础问答，D51 旁路）。

    关键性质：
    - **单向继承**：system 注入主对话的画像 + 上下文栈做背景，浮窗看得见主对话；
    - **不回流**：本轮的 user/assistant 不写回主对话原文、不 append 到上下文栈；
    - **不递归**：浮窗内不再派生新浮窗（前端约束），这里只做基础问答；
    - **不出卡**：剥离卡片，只回纯文本（不受引导式搜题/建目标等模式状态影响）；
    - **计费**：照常记 usage_ledger。
    """
    content = (content or "").strip()
    crisis = crisis_check(content, user_id=user_id)
    if crisis.is_crisis:
        if crisis.layer == "l2_semantic" and crisis.usage != (0, 0) and not recorded_real_usage():
            _record_usage(db, user_id, content, CRISIS_RESPONSE)
        return _handle_crisis(db, user_id, content, crisis)

    intent = detect_intent(content, None)
    safe = sanitize_text(content) or content
    session = _get_or_create_session(db, user_id)
    stack = _load_stack(session)
    profile_rows = _load_profile(db, user_id, _intent_to_profile_groups(intent))
    system = _build_system_prompt(profile_rows, stack)
    system += "\n\n" + _format_style(_load_style(db, user_id))

    lines = [
        "# 随手问（受限 Chat · 基础问答）",
        "# 继承主对话背景即可；**不要出卡片、不要建议跳转/建目标/开始专注等操作，只回答这个问题**。",
    ]
    for turn in (float_context or [])[-6:]:
        who = "用户" if turn.get("role") == "user" else "助手"
        lines.append(f"{who}：{turn.get('content')}")
    lines.append(f"用户：{safe}")
    user_prompt = "\n".join(lines)

    provider = get_provider()
    # 🔴 D13 同款（随手问路径）：generate 前落盘挂起写（session upsert 的 flush），
    # 慢调用窗口不持 SQLite 写锁——辅助写（ai_call_logs / usage_ledger 独立
    # session）不再撞锁丢失（L174 只修了 user_id，本条修的是整行被回滚）。
    db.commit()
    # L174：generate 前清「已记真实行」标记 + context 带 user_id——真实调用落
    # usage_ledger 数值流水且可追溯到用户（pilot 铁律 5），与主 Chat 同一口径；
    # 失败/Mock 无真实行时由下方估算兜底补（不重复记账，见主 Chat 同款注释）。
    _usage_begin_call()
    llm_text = provider.generate(
        user_prompt,
        context={
            "system": system,
            "scene": "chat",
            "data_class": "state_plan",
            "user_id": user_id,
            "feature_tier": "chat",
        },
    )

    reply, _cards, _blocked = _resolve_reply(llm_text)
    # 基础问答：只回纯文本，剥离卡片；不入栈、不写回主对话原文
    if llm_text is not None and not recorded_real_usage():
        _record_usage(db, user_id, user_prompt, reply)
    db.commit()

    return ChatReply(
        reply=reply,
        intent=intent,
        crisis=False,
        cards=[],
        session_id=session.id,
        context_stack=stack,
    )


def handle_error_record_qa(
    db: Session,
    user_id: str,
    content: str,
    *,
    record,
) -> ChatReply:
    """题本受限问答（契约 v1.26.0 ``errorRecordId``，附录 C 1C）。

    用户在自己错题本里就一道已有题目主动提问。与普通浮窗（handle_ephemeral）
    的差别与纪律：

    - **送模型的内容只多一段服务端读出的题面**（``record.raw_text``，≤4000 字、
      录入时已过敏感词阻断）。学生作答、错因自述、原图、structuredPayload、
      **未经服务端校验的 floatContext**、知识库原始素材一律不送——这是契约
      errorRecordId 描述里的硬清单，不是风格建议；
    - **floatContext 不拼入**：契约 floatContext 描述「题本问答不将未经服务端
      校验的历史拼入模型上下文」——本轮只答本题，不带浮窗历史；
    - **system 最小范围收口**（lead rework 2026-11-28）：画像 / 上下文栈 / 语言
      风格等主对话材料**一律不注入**——system 是固定文案、零用户数据；
      进 prompt 的只有题面与当轮问题；
    - **危机分支不写主对话**（lead rework 2026-11-28）：不复用 `_handle_crisis`
      （它更新主对话 `session.last_active_at` 并写两条 raw messages）；题本危机
      只本地转介 + 计量，session 只读（无则空串），零写入；
    - **归属与授权在路由层完成**（routes/chat.py）：查到本人未删记录（否则 404）、
      过 A1 门控（否则 428）后才进本函数——这里拿到的必是已授权的记录，
      ``data_class`` 因此取 ``user_error_content``（独立 generate 调用点、字面量
      context，满足 egress AST 扫描；普通浮窗的 state_plan 口径不受影响）；
    - **计费照常**：真实调用落 usage_ledger（feature_tier=chat），失败/Mock 由
      估算兜底（与主 Chat / 浮窗同一套互斥标记）；
    - 危机信号优先于题面：命中即走 L3 转介，**题面不送模型**。
    """
    content = (content or "").strip()
    crisis = crisis_check(content, user_id=user_id)
    if crisis.is_crisis:
        # 计量保留（lead rework 2026-11-28）：l2_semantic 本地分类的消耗照记，
        # 与浮窗同一口径（估算兜底，不与真实行重复）。
        if crisis.layer == "l2_semantic" and crisis.usage != (0, 0) and not recorded_real_usage():
            _record_usage(db, user_id, content, CRISIS_RESPONSE)
        db.commit()
        # 🔴 不回流（lead rework 2026-11-28）：刻意**不复用 _handle_crisis**——
        # 它会更新主对话 session.last_active_at 并写两条 raw messages，题本问答
        # 的危机响应必须零写入。session 只读：无主对话会话给空串（前端在浮窗
        # 不消费该 id），绝不创建/更新 ChatSession、绝不 _persist_raw。
        existing = _latest_session(db, user_id)
        return ChatReply(
            reply=CRISIS_RESPONSE,
            intent="emotional",
            crisis=True,
            cards=[],
            session_id=existing.id if existing is not None else "",
            context_stack=[],
        )

    intent = detect_intent(content, None)
    safe = sanitize_text(content) or content
    # 只拿 session_id（ChatReply 形状需要）；_get_or_create_session 对已有会话
    # 是只读返回、不更新活跃时间，对全新用户创建空壳行（无任何消息内容）——
    # 与普通浮窗正常路径同构；raw messages 两条路径都不写。
    session = _get_or_create_session(db, user_id)

    # 🔴 system 最小范围收口（lead rework 2026-11-28）：固定文案、零用户数据。
    # 刻意不调 _load_profile / _load_stack / _load_style——画像、上下文栈、语言
    # 风格都是主对话材料，题本问答只带题面与当轮问题（回归测试钉死）。
    system = (
        "你是中学学习助手。用户正在看自己题本里的一道题，就这道题向你提问。"
        "不要出卡片、不要建议跳转/建目标/开始专注等操作，只回答与这道题相关的问题。"
    )

    # 只有服务端读出的题面 + 本轮问题；floatContext / structuredPayload 不进来
    lines = [
        "# 题本问答（受限 · 针对一道已有题目的讲解）",
        "# 用户正在看自己题本里的一道题，就这道题提问。除下面这段题面外没有其它题目材料；",
        "# **不要出卡片、不要建议跳转/建目标/开始专注等操作，只回答这个问题**。",
        "",
        "# 题面（服务端从题本记录读出）",
        (record.raw_text or "").strip(),
        "",
        f"用户：{safe}",
    ]
    user_prompt = "\n".join(lines)

    provider = get_provider()
    # 🔴 D13 同款：generate 前落盘挂起写（session upsert 的 flush），慢调用窗口
    # 不持 SQLite 写锁；L174 同款：_usage_begin_call 清标记 + context 带 user_id，
    # 真实调用落 usage_ledger 数值流水，失败/Mock 由估算兜底（不重复记账）。
    db.commit()
    _usage_begin_call()
    llm_text = provider.generate(
        user_prompt,
        context={
            "system": system,
            "scene": "error_record_qa",
            # ⚠️ data_class 必须是本 dict 里的**字面量**（AST 扫描约定）。
            #    题面是用户自己的内容、用户本轮主动发起问答（A1 门控已在路由层），
            #    归 user_error_content（egress_guard 判定规则同款）。
            "data_class": "user_error_content",
            "user_id": user_id,
            "feature_tier": "chat",
        },
    )

    reply, _cards, _blocked = _resolve_reply(llm_text)
    # 受限问答：只回纯文本；不入栈、不写回主对话原文（不回流）、不写 raw messages
    if llm_text is not None and not recorded_real_usage():
        _record_usage(db, user_id, user_prompt, reply)
    db.commit()

    return ChatReply(
        reply=reply,
        intent=intent,
        crisis=False,
        cards=[],
        session_id=session.id,
        context_stack=[],  # 最小范围收口：不读主对话栈（栈只属于主对话 prompt）
    )


def _handle_crisis(db: Session, user_id: str, content: str, decision=None) -> ChatReply:
    session = _get_or_create_session(db, user_id)
    session.last_active_at = _utcnow()
    _persist_raw(db, user_id, session.id, "user", content)
    _persist_raw(db, user_id, session.id, "assistant", CRISIS_RESPONSE)
    db.commit()
    # 留痕「为什么这样判」：命中层 / 类别 / 理由（评审机制据此复核，不是黑箱）
    logger.info(
        "[CHAT] L3 危机转介：layer=%s cls=%s 理由=%s（事件细节不进画像）",
        getattr(decision, "layer", "l1_deterministic"),
        getattr(decision, "cls", None),
        getattr(decision, "reason", None),
    )
    return ChatReply(
        reply=CRISIS_RESPONSE,
        intent="emotional",
        crisis=True,
        cards=[],
        session_id=session.id,
        context_stack=_load_stack(session),
    )