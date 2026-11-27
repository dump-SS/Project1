/**
 * Chat 模块共享类型与 localStorage 工具。
 *
 * 错题数据与错题本页（pages/ErrorBook）共享同一套 localStorage key：
 * `errors_{subject}`（subject ∈ math / physics / english），
 * 两边读写完全一致，互相同步。
 */

import type { ChatStructuredPayload } from '@/types/api'

export type ChatRole = 'user' | 'ai'

/** 后端 Chat 返回的结构化卡片（schemas.chat.ChatCard，D22） */
export interface ChatCardDisplayItem {
  label: string
  value: string
}

export interface ChatCardGoalPayload {
  subject: string
  title: string
  description?: string
  /** 目标类型（create_goal 用） */
  type?: 'short_term' | 'long_term'
  /** 目标日期（create_goal 用，YYYY-MM-DD） */
  targetDate?: string
}

export interface ChatCardPlanPayload {
  availableMinutes: number
}

export interface ChatCardPayload {
  /** 动作标识：start_study / create_goal / delete_goal / navigate / set_theme */
  action?: string
  goal?: ChatCardGoalPayload
  plan?: ChatCardPlanPayload
  /** 任务文案（后端确定性卡片从用户原话抽取，如「地理 · 背书」），优先于计划引擎的话题模板 */
  task?: string
  /** navigate 动作的目标路径 */
  path?: string
  /** set_theme 动作的目标主题：day / night */
  theme?: string
  /** knowledge_point 卡：真实知识点 */
  pointId?: string
  name?: string
  subject?: string
  /**
   * worksheet_confirm 卡（D55 作业单确认卡，前端本地类型）：抽取出的作业项，
   * 确认卡里可删改后随 createPlan 的 tasks 落库。**后端从不产出本卡**——
   * 它由 Chat 页在「生成计划」流程里就地构造，故不入契约 ChatCard.type 枚举。
   */
  worksheetItems?: { subject: string; topic: string; estimatedMinutes: number }[]
  /**
   * file_summary 卡（#47 摘要进收藏）：摘要对应的上传照片 key，
   * 「存入收藏」时作 sourceRef.refId。与 worksheet_confirm 同理为前端本地构造
   * （后端 v1.16.0 的 sourceRef.type 枚举已预留 upload_summary）。
   */
  mediaKey?: string
}

export interface ChatCard {
  type: string
  title: string
  payload?: ChatCardPayload
  display?: {
    summary?: string
    items?: ChatCardDisplayItem[]
  }
}

export interface ChatMessage {
  id: string
  role: ChatRole
  content: string
  createdAt: number
  cards?: ChatCard[]
}

/** 引用块协议（D51 / F 板块复用）：划选主路径 / 随手问浮窗「添加到主对话」
 * 都会在输入框上方垫一个可移除的引用。source 标记来源，供其它板块（如 F 收藏/讲解）打标。 */
export interface RefChip {
  id: string
  /** 展示标签：引用 / 浮窗对话 / 收藏 / 讲解 */
  label: string
  /** 置入输入的正文（用户可先在输入框续写，发送时拼入消息原文） */
  text: string
  /** 来源标记（协议字段，F 板块可用来区分来源） */
  source?: string
  /** D22 首页推荐卡点击注入的结构化意图层（refs/generated/instruction）。
   *  有 payload 时进独立 structuredPayload 字段，不再把 JSON 拼进消息正文。 */
  payload?: ChatStructuredPayload | null
}

/** 引用块 → 消息正文行。纯文本 chip 沿用 `[label] text`；
 *  带 payload 的 chip 返回空串（上下文走 structuredPayload，不在正文重复）。 */
export function refChipWireText(chip: RefChip): string {
  if (chip.payload) return ''
  return `[${chip.label}] ${chip.text}`
}

/** 从 refs 栈提取唯一的结构化 payload。多个 payload 的合并语义尚未定义：
 *  fail-closed 抛错，让调用方可见地阻止发送，绝不静默取第一条或覆盖。 */
export function structuredPayloadOf(refs: RefChip[]): ChatStructuredPayload | undefined {
  const payloads = refs
    .map((r) => r.payload)
    .filter((p): p is ChatStructuredPayload => p != null)
  if (payloads.length === 0) return undefined
  if (payloads.length > 1) {
    throw new Error('一次只能携带一个 structuredPayload，请先移除多余的推荐卡')
  }
  return payloads[0]
}

/** 随手问浮窗·浮窗内单轮消息（只用于 ephemeral 请求的 floatContext，不回流主对话） */
export interface FloatMsg {
  id: string
  role: 'user' | 'ai'
  content: string
}

/** 自定义常用语条目（D23）：纯文本 或 固化 prompt（content 自带 /前缀 时即带意图前缀）。 */
export interface PhraseItem {
  id: string
  label: string
  content: string
  group: string
  kind: 'text' | 'prompt'
}

export type Subject = 'YW' | 'SX' | 'YY' | 'LS' | 'DL' | 'ZZ' | 'WL' | 'HX' | 'SW'

export type ErrorReason = 'concept' | 'calculation' | 'reading' | 'method' | 'other'

/** 与错题本页 ErrorItem 结构保持一致 */
export interface ErrorItem {
  id: string
  questionText: string
  reason: ErrorReason
  knowledgeNames: string[]
  createdAt: number
}

export const SUBJECT_LABEL: Record<Subject, string> = {
  YW: '语文',
  SX: '数学',
  YY: '英语',
  LS: '历史',
  DL: '地理',
  ZZ: '政治',
  WL: '物理',
  HX: '化学',
  SW: '生物',
}

export const REASON_LABEL: Record<ErrorReason, string> = {
  concept: '概念不清',
  calculation: '计算失误',
  reading: '审题',
  method: '方法不会',
  other: '其他',
}

export const REASON_OPTIONS: { value: ErrorReason; label: string }[] = [
  { value: 'concept', label: '概念不清' },
  { value: 'calculation', label: '计算失误' },
  { value: 'reading', label: '审题' },
  { value: 'method', label: '方法不会' },
  { value: 'other', label: '其他' },
]

/** 各学科可选知识点（与错题本页 SUBJECT_KNOWLEDGE 一致） */
export const SUBJECT_KNOWLEDGE: Record<Subject, string[]> = {
  YW: ['文言文实词', '现代文阅读', '古诗鉴赏', '作文立意'],
  SX: ['函数单调性', '复合函数判定', '数列求和', '等差数列'],
  YY: ['时态辨析', '从句引导词', '词义辨析', '阅读主旨'],
  LS: ['中国古代政治制度', '中国近代史', '世界近现代史', '史料分析'],
  DL: ['大气环流', '洋流分布', '地形地貌', '区位因素'],
  ZZ: ['经济生活', '政治生活', '唯物辩证法', '价值规律'],
  WL: ['受力分析', '运动学公式', '能量守恒', '电路欧姆定律'],
  HX: ['化学方程式配平', '物质的量', '氧化还原反应', '离子反应'],
  SW: ['细胞结构与功能', '光合作用', '遗传规律', '生态系统'],
}

/* ============ localStorage ============ */

export const storageKey = (s: Subject) => `errors_${s}`

export function readErrors(s: Subject): ErrorItem[] {
  try {
    const raw = localStorage.getItem(storageKey(s))
    if (!raw) return []
    const arr = JSON.parse(raw)
    return Array.isArray(arr) ? arr : []
  } catch {
    return []
  }
}

export function writeErrors(s: Subject, list: ErrorItem[]) {
  try {
    localStorage.setItem(storageKey(s), JSON.stringify(list))
  } catch {
    // 忽略写入失败（隐私模式等）
  }
}

/** 读取全部学科的错题，按时间倒序合并 */
export function readAllErrors(): (ErrorItem & { subject: Subject })[] {
  const subjects: Subject[] = ['YW', 'SX', 'YY', 'LS', 'DL', 'ZZ', 'WL', 'HX', 'SW']
  return subjects
    .flatMap((s) => readErrors(s).map((e) => ({ ...e, subject: s })))
    .sort((a, b) => b.createdAt - a.createdAt)
}

export const genId = (prefix: string) =>
  `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`

/** 相对时间：X 秒前 / X 分钟前 / X 小时前 / X 天前 */
export function relativeTime(ts: number): string {
  const diff = Date.now() - ts
  if (diff < 60_000) return `${Math.max(1, Math.floor(diff / 1000))} 秒前`
  if (diff < 3_600_000) return `${Math.floor(diff / 60_000)} 分钟前`
  if (diff < 86_400_000) return `${Math.floor(diff / 3_600_000)} 小时前`
  return `${Math.floor(diff / 86_400_000)} 天前`
}

/** HH:MM 格式时间 */
export function formatTime(ts: number): string {
  const d = new Date(ts)
  const hh = String(d.getHours()).padStart(2, '0')
  const mm = String(d.getMinutes()).padStart(2, '0')
  return `${hh}:${mm}`
}
