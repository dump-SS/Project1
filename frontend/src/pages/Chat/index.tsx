/**
 * AI 辅导页 · Chat 真链路（B 板块；头注释 2026-11-08 更正——
 * 旧注释自述「纯前端演示，无后端 / setTimeout+关键词 mock / localStorage 共享错题」
 * 已全部失实：真实响应来自 `/api/v1/chat` 与带图异步 `/chat/media`（services/chat.ts），
 * 上传走 `/f/media`（services/fMedia.ts），错题走 services/errorBook，无 localStorage 错题存储。
 *
 * 布局：消息列表 + 底部固定输入框；拍题面板（MediaCapturePanel）承载 D55 上传与
 * D58 /题目排序双入口（含首次光效引导）；「录入错题」入口接错题本服务。
 *
 * 日夜双模式：页面头部提供太阳/月亮切换，复用全局 ThemeContext
 * （localStorage 持久化 + 全站 600ms 平滑过渡，与边栏底部按钮同源）。
 */

import { useCallback, useEffect, useRef, useState } from 'react'
import MessageList from '@/components/Chat/MessageList'
import InputArea from '@/components/Chat/InputArea'
import ReferencePanel from '@/components/Chat/ReferencePanel'
import ErrorEntryPanel from '@/components/Chat/ErrorEntryPanel'
import SelectionToolbar from '@/components/Chat/SelectionToolbar'
import FloatChat from '@/components/Chat/FloatChat'
import Toast from '@/components/Toast'
import SortOptionsList from '@/components/Tools/SortTool/SortOptionsList'
import { startTextPendingHint } from '@/components/Chat/pendingHint'
import MediaCapturePanel from '@/components/MediaCapturePanel'
import type { FCard, MediaUploadResult } from '@/services/fMedia'
import {
  ChatJobAbortedError,
  ChatJobTimeoutError,
  pollChatJob,
  sendChat,
  sendMediaChat,
} from '@/services/chat'
import { ApiError } from '@/services/http'
import type { ChatStructuredPayload } from '@/types/api'
import { collectItem } from '@/services/collection'
import { buildSourceMap } from '@/utils/markdownSourceMap'
import { extractWorksheet, type WorksheetItemInput } from '@/services/worksheet'
import { summarizeMedia } from '@/services/fMedia'
import {
  genId,
  refChipWireText,
  structuredPayloadOf,
  type ChatMessage,
  type ErrorItem,
  type RefChip,
  type Subject,
} from '@/components/Chat/types'
import HomeCardsSection from '@/components/HomeCards'
import {
  HOME_CARD_TYPE_LABEL,
  type HomeCard,
  type HomeCardGroup,
} from '@/services/homeCards'
import { useTheme } from '../../context/ThemeContext.jsx'
import { takePendingToolRef, TOOL_REF_EVENT } from '@/hooks/toolRefBus'
import { WELCOME_MESSAGE } from './mockData'
import '@/components/Chat/chat.css'
import './index.css'

export default function ChatPage() {
  const { theme, toggleTheme } = useTheme()

  const [messages, setMessages] = useState<ChatMessage[]>([
    { id: genId('msg'), role: 'ai', content: WELCOME_MESSAGE, createdAt: Date.now() },
  ])

  // #34：回到 AI 页先拉问候语（冷启动会带上次话题摘要），成功则用它替换初始骨架
  useEffect(() => {
    let cancelled = false
    fetch('/api/v1/chat/greeting')
      .then((r) => (r.ok ? r.json() : null))
      .then((data) => {
        if (cancelled || !data || !data.greeting || data.showGreeting === false) return
        setMessages((prev) =>
          prev.length && prev[0].role === 'ai' && prev[0].content === WELCOME_MESSAGE
            ? [{ ...prev[0], content: data.greeting }]
            : prev,
        )
      })
      .catch(() => {
        // 后端未就绪/未鉴权：保留 WELCOME_MESSAGE 兜底，不白屏
      })
    return () => {
      cancelled = true
    }
  }, [])
  const [draft, setDraft] = useState('')
  const [typing, setTyping] = useState(false)
  /** 带图异步提问时的「处理中」提示文案；null = 走的是同步路径，不显示 */
  const [pendingHint, setPendingHint] = useState<string | null>(null)
  /** 录入错题后 +1，通知左侧错题列表重读 localStorage */
  const [refreshKey, setRefreshKey] = useState(0)
  /** 窄屏下右侧面板改为浮层 */
  const [entryOpen, setEntryOpen] = useState(false)

  // ---- D51 划选 / 引用块 / 随手问浮窗 ----
  const [sel, setSel] = useState<{ x: number; y: number; text: string } | null>(null)
  const [refs, setRefs] = useState<RefChip[]>([])
  const [floatOpen, setFloatOpen] = useState(false)
  const [floatInit, setFloatInit] = useState('')
  /** 轻提示文案（#52 覆盖提示用）；null = 不显示 */
  const [toast, setToast] = useState<string | null>(null)

  const inputRef = useRef<HTMLTextAreaElement | null>(null)

  // 全局划选：在对话区内选中文本 → 浮出工具条（引用主对话 / 随手问）
  useEffect(() => {
    const onMouseUp = () => {
      const selection = window.getSelection()
      if (!selection || selection.isCollapsed) return setSel(null)
      const anchor = selection.anchorNode as Node | null
      const host = anchor && anchor.nodeType === Node.TEXT_NODE ? anchor.parentNode : anchor
      if (!host || !(host instanceof Element) || !host.closest('.chat-page')) return setSel(null)
      const text = selection.toString().trim()
      if (!text) return setSel(null)
      const rect = selection.getRangeAt(0).getBoundingClientRect()
      setSel({ x: rect.left + window.scrollX, y: rect.top - 44 + window.scrollY, text })
    }
    const onDown = () => setTimeout(() => setSel(null), 0)
    document.addEventListener('mouseup', onMouseUp)
    document.addEventListener('mousedown', onDown)
    return () => {
      document.removeEventListener('mouseup', onMouseUp)
      document.removeEventListener('mousedown', onDown)
    }
  }, [])

  const addQuoteRef = (text: string) =>
    setRefs((prev) => [...prev, { id: genId('ref'), label: '引用', text }])

  /** D22：推荐卡点击 → payload 作为结构化上下文进引用块（不拼字符串）；
   *  wire 序列化在 refChipWireText（有 payload 走 JSON 引用块）。 */
  const addHomeCardRef = (card: HomeCard, _group: HomeCardGroup) =>
    setRefs((prev) => [
      ...prev,
      {
        id: genId('ref'),
        label: HOME_CARD_TYPE_LABEL[card.type],
        text: card.display.title,
        source: 'home_card',
        payload: card.payload ?? null,
      },
    ])
  const addFloatRef = (text: string) =>
    setRefs((prev) => [...prev, { id: genId('ref'), label: '浮窗对话', text }])
  const removeRef = (id: string) => setRefs((prev) => prev.filter((r) => r.id !== id))

  /**
   * 划选收藏（§4.8.1 第 797 行「任何模型输出都可一键收藏」）。
   *
   * 建档与覆盖同为 201，只能靠响应里的 created 区分，据此决定 #52（第 828 行）
   * 要求的轻提示文案——不给提示用户会以为没生效。
   * format 记 plain：划选拿到的是 DOM 纯文本，存的就是用户所见，不去猜 markdown。
   */
  const collectSelected = (text: string) => {
    collectItem({
      snapshot: { content: text, format: 'plain' },
      sourceRef: { type: 'chat_message', label: '划选收藏' },
    })
      .then((res) => setToast(res.created ? '已收藏' : '已更新这个收藏'))
      .catch((err) =>
        setToast(err instanceof ApiError ? `收藏失败：${err.message}` : '收藏失败，请稍后再试'),
      )
  }

  /**
   * 整条 AI 回复收藏（§4.8.1 第 797 行「任何模型输出都可一键收藏」）。
   *
   * 存 markdown 原文 + **保存时算好**的渲染↔原文映射（方案 C，Skyer 2026-11-03 拍板）：
   * 划选虚化/高亮发生在渲染后的 DOM 上，而区间按契约要落原文，靠这张表换算、不实时算。
   */
  const collectMessage = (message: ChatMessage) => {
    const { map } = buildSourceMap(message.content)
    collectItem({
      snapshot: { content: message.content, format: 'markdown', sourceMap: map },
      sourceRef: { type: 'chat_message', refId: message.id, label: 'AI 回复' },
    })
      .then((res) => setToast(res.created ? '已收藏' : '已更新这个收藏'))
      .catch((err) =>
        setToast(err instanceof ApiError ? `收藏失败：${err.message}` : '收藏失败，请稍后再试'),
      )
  }

  // D57 科学计算器「添加到对话」（§4.10.3 第 873-875 行）：计算器在 AppShell 层任意页面
  // 可开，「添加」= toolRefBus 递引用 + 切至本页。挂载时取一次（覆盖刚切页的时序），
  // 再监听事件（覆盖「已在 /chat 直接添加」的时序）；take 即清空，不残留。
  useEffect(() => {
    const consume = () => {
      const payload = takePendingToolRef()
      if (payload) {
        setRefs((prev) => [
          ...prev,
          { id: genId('ref'), label: payload.label, text: payload.text, source: payload.source },
        ])
      }
    }
    consume()
    window.addEventListener(TOOL_REF_EVENT, consume)
    return () => window.removeEventListener(TOOL_REF_EVENT, consume)
  }, [])

  /**
   * F 板块：上传成功 → 把媒体 key 垫成引用块（§3.1 的 file_summary 就是同构的 ChatCard）。
   *
   * ## media chip 现在是**真图**，不再只是文字
   *
   * 后端 `ChatMessageRequest.mediaKey`（契约 v1.12.0）已支持多模态：按 key 从 R2
   * 取回字节送给模型。所以带图提问现在走 `POST /chat/media` 异步路径，
   * **真正的图片会进模型**，media chip 不再被拼成 `[题目图片] key` 文字。
   *
   * ⚠️ 这段注释曾经写着"AI 目前看不到图片内容"——那是 v1.12.0 之前的状态，
   * 留着会误导下一个人以为带图只是装饰。**别再照着旧注释理解这条链路。**
   *
   * `source: 'f_media'` 是协议里的来源标记字段，供后续收藏/讲解打标（见 RefChip 注释）。
   */
  const addMediaRef = (result: MediaUploadResult) =>
    setRefs((prev) => [
      ...prev,
      { id: genId('ref'), label: '题目图片', text: result.key, source: 'f_media' },
    ])
  /** 清除图片时把对应引用块一起撤掉，避免栈里留孤儿 chip */
  const removeMediaRef = (key: string) =>
    setRefs((prev) => prev.filter((r) => !(r.source === 'f_media' && r.text === key)))

  const handleMediaCard = useCallback((_card: FCard, result: MediaUploadResult) => {
    addMediaRef(result)
  }, [])

  // D51 主路径：引用块的正文随消息原文一起发出（让后端看到被引用内容）
  // D22 推荐卡 chip 带 payload：以 JSON 引用块序列化（结构化上下文），不摊成散文
  const composeWithRefs = (draft: string, refsList: RefChip[]) =>
    refsList
      .map((r) => refChipWireText(r))
      .concat(draft.trim())
      .filter((s) => s)
      .join('\n')

  /**
   * 带图异步路径用：**剔除媒体 chip** 只拼文本引用。
   *
   * 为什么不能沿用 composeWithRefs：那条会把 `[题目图片] user/x/a.png` 拼进正文，
   * 而异步路径是把图片**真正按 mediaKey 送进模型的**。两者叠加会让模型既看到图、
   * 又看到一行"这里有个 key"的文字，纯属噪声。
   */
  const composeWithoutMedia = (draft: string, refsList: RefChip[]) =>
    composeWithRefs(draft, refsList.filter((r) => r.source !== 'f_media'))

  /**
   * 「处理中」提示。
   *
   * 带图推理实测中位 105.7s、最大 245.8s，三点动画干转四分钟用户会以为卡死。
   * 直接把预期耗时说清楚，比让用户猜要好。
   */
  const MEDIA_PENDING_HINT = '正在看图回答 · 带图通常要 1~4 分钟，可以先去做别的'

  /** 在途的带图任务，用于组件卸载时中止轮询（否则关页面后仍在打接口） */
  const mediaAbortRef = useRef<AbortController | null>(null)

  useEffect(() => {
    return () => {
      mediaAbortRef.current?.abort()
    }
  }, [])

  /**
   * 发送一条用户消息，调用后端 /api/v1/chat 拿真实回复
   *
   * ## 两条路径（契约 v1.13.0）
   *
   * - **无 mediaKey → 同步**：走 services/chat.ts 的 sendChat（apiPost），
   *   带 structuredPayload；不在组件里直 fetch，自动复用 credentials / ApiError / A1 428 确认重试。
   * - **有 mediaKey → 异步**：`POST /chat/media` 入队拿 jobId，再轮询
   *   `GET /chat/jobs/{jobId}`。
   *
   * 之所以分流而不是给 `/chat` 加个 async 参数：纯文本 tokens_out 只有 5~107，
   * 延迟远低于带图。为了带图的慢把整个 Chat 改异步，会让绝大多数对话体验变差
   * 还要大改前端。带图是少数派路径，就该走少数派的端点。
   */
  const sendMessage = useCallback(
    async (raw: string, mediaKey?: string, structuredPayload?: ChatStructuredPayload) => {
      const content = raw.trim()
      if (!content || typing) return
      setMessages((prev) => [
        ...prev,
        { id: genId('msg'), role: 'user', content, createdAt: Date.now() },
      ])
      setDraft('')
      setTyping(true)

      // ---- 带图：异步路径 ----
      if (mediaKey) {
        const controller = new AbortController()
        mediaAbortRef.current = controller
        setPendingHint(MEDIA_PENDING_HINT)
        try {
          const accepted = await sendMediaChat(
            { content, mediaKey, structuredPayload },
            controller.signal,
          )
          // pollAfterMs 由服务端下发，这里原样透传，不在前端写死间隔
          const job = await pollChatJob(accepted.jobId, {
            pollAfterMs: accepted.pollAfterMs,
            signal: controller.signal,
          })

          if (job.status === 'done') {
            const cards = Array.isArray(job.cards) ? job.cards : []
            setMessages((prev) => [
              ...prev,
              {
                id: genId('msg'),
                role: 'ai',
                content: job.reply || '（未收到回复）',
                cards,
                createdAt: Date.now(),
              },
            ])
          } else {
            // failed 也是**正常返回**，不是异常：契约要求用户能看到失败原因，
            // 所以这里展示 errorMessage，而不是笼统的"出错了"。
            setMessages((prev) => [
              ...prev,
              {
                id: genId('msg'),
                role: 'ai',
                content: job.errorMessage || '这次没答上来，请再发一次。',
                createdAt: Date.now(),
              },
            ])
          }
        } catch (err) {
          // 组件卸载导致的中止**不是错误**，别给用户弹失败提示
          if (!(err instanceof ChatJobAbortedError)) {
            console.error('[chat] media job failed', err)
            const text =
              err instanceof ChatJobTimeoutError
                ? '这次等得太久了，我先停下了。你可以直接再发一次。'
                : err instanceof ApiError
                  ? err.message
                  : '这次带图提问没跑完，请再发一次。'
            setMessages((prev) => [
              ...prev,
              { id: genId('msg'), role: 'ai', content: text, createdAt: Date.now() },
            ])
          }
        } finally {
          if (mediaAbortRef.current === controller) mediaAbortRef.current = null
          // 被中止 = 组件已卸载，此时不再 setState
          if (!controller.signal.aborted) {
            setPendingHint(null)
            setTyping(false)
          }
        }
        return
      }

      // ↓↓↓ 以下为**纯文本同步路径**：请求改走 sendChat service，响应处理保持不变 ↓↓↓
      // ⚠️ service 的 apiPost 统一带 credentials、ApiError 与 A1 的 428 出域确认/重试；
      //    旧实现直接 fetch 会绕过这些边界。结构化 payload 作为独立字段传入，不拼进 content。
      //    「在等」提示仍复用带图那套 pendingHint 机制，短问答观感与从前一致。
      const stopTextHint = startTextPendingHint(setPendingHint)
      try {
        const data = await sendChat({ content, structuredPayload })
        const reply = (data && data.reply) || '（未收到回复）'
        const cards = Array.isArray(data?.cards) ? data.cards : []
        setMessages((prev) => [
          ...prev,
          { id: genId('msg'), role: 'ai', content: reply, cards, createdAt: Date.now() },
        ])
      } catch (err) {
        console.error('[chat] request failed', err)
        setMessages((prev) => [
          ...prev,
          { id: genId('msg'), role: 'ai', content: '我暂时接不上你的话，能换个说法再跟我说一次吗？', createdAt: Date.now() },
        ])
      } finally {
        // 清掉提示定时器 + 清掉提示文案：响应已到就不该再弹「在等」了。
        // （文案也要清，否则下一次请求会残留上一条提示）
        stopTextHint()
        setPendingHint(null)
        setTyping(false)
      }
    },
    [typing],
  )

  /** 左侧引用：填入输入框并聚焦 */
  const fillInput = useCallback((text: string) => {
    setDraft(text)
    // 等 textarea 值更新后再聚焦并自适应高度
    requestAnimationFrame(() => {
      const el = inputRef.current
      if (el) {
        el.focus()
        el.style.height = 'auto'
        el.style.height = `${Math.min(el.scrollHeight, 132)}px`
      }
    })
  }, [])

  /**
   * D58 /题目排序（§4.10.4）：难易/掌握度/价值遴选三选项的组发通道。
   * 排序 prompt 随**已传图**走既有 /chat/media 异步链路（掌握度由 chat_engine
   * 画像注入，无需新契约）。守卫与 onSend 同口径：契约只收一个 mediaKey，
   * 多图明确拒绝不静默丢图；发完清引用块，与手动发送同一语义。
   */
  const sendSortPrompt = useCallback(
    (prompt: string) => {
      const mediaRefs = refs.filter((r) => r.source === 'f_media')
      if (mediaRefs.length === 0) return
      if (mediaRefs.length > 1) {
        setMessages((prev) => [
          ...prev,
          {
            id: genId('msg'),
            role: 'ai',
            content: '一次只能看一张题图，请先把多余的图片删掉再问。',
            createdAt: Date.now(),
          },
        ])
        return
      }
      sendMessage(prompt, mediaRefs[0]?.text)
      setRefs([])
    },
    [refs, sendMessage],
  )

  /**
   * D55 作业单生成计划（§design 第 974 行 + lead-1 更正：要做前置确认卡）：
   * 拍题面板「生成计划」→ 抽取（LLM）→ worksheet_confirm 确认卡（D17 形态，
   * ChatCards 渲染，可删改/取消）→ 用户确认后才落计划。
   */
  const handleGeneratePlan = useCallback(
    async (key: string) => {
      if (typing) return
      setTyping(true)
      setPendingHint('正在识别作业单，通常要十几秒…')
      try {
        const extraction = await extractWorksheet(key)
        const items: WorksheetItemInput[] = extraction.items
        setMessages((prev) => [
          ...prev,
          {
            id: genId('msg'),
            role: 'ai',
            content:
              items.length === 1 && items[0].topic === '未识别到作业项'
                ? '这张照片里我没认出作业项。可以拍得再清楚一点，或换张光线好的照片再试。'
                : '我从作业单里认出了这些作业，确认或改完后我就生成今天的计划：',
            cards: [
              {
                type: 'worksheet_confirm',
                title: '作业单确认',
                payload: { worksheetItems: items },
              },
            ],
            createdAt: Date.now(),
          },
        ])
      } catch (err) {
        // 403/404/502 的 ApiError.message 已是面向用户的中文（契约口径），直接展示
        const text =
          err instanceof ApiError
            ? err.message
            : '这次没能识别作业单，请稍后再试。'
        setMessages((prev) => [
          ...prev,
          { id: genId('msg'), role: 'ai', content: text, createdAt: Date.now() },
        ])
      } finally {
        setPendingHint(null)
        setTyping(false)
      }
    },
    [typing],
  )

  /**
   * #47 摘要进收藏（design 第 974 行 D55 欠账）：拍题面板「摘要进收藏」→
   * LLM 要点摘要（服务端返回前已过 privacy_filter，M5 门「入库前脱敏」）→
   * file_summary 卡进消息流展示 → 用户点「存入收藏」才落收藏。
   */
  const handleSummarize = useCallback(
    async (key: string) => {
      if (typing) return
      setTyping(true)
      setPendingHint('正在生成要点摘要，通常要十几秒…')
      try {
        const { summary, subject } = await summarizeMedia(key)
        setMessages((prev) => [
          ...prev,
          {
            id: genId('msg'),
            role: 'ai',
            content: '照片要点摘要已生成（已脱敏），点「存入收藏」即可收进个人中心：',
            cards: [
              {
                type: 'file_summary',
                title: '要点摘要',
                payload: { mediaKey: key, subject },
                display: { summary },
              },
            ],
            createdAt: Date.now(),
          },
        ])
      } catch (err) {
        const text =
          err instanceof ApiError
            ? err.message
            : '这次没能总结这张照片，请稍后再试。'
        setMessages((prev) => [
          ...prev,
          { id: genId('msg'), role: 'ai', content: text, createdAt: Date.now() },
        ])
      } finally {
        setPendingHint(null)
        setTyping(false)
      }
    },
    [typing],
  )

  /** 录入错题保存后：刷新左侧列表 + 自动发一条用户消息（走正常 mock 回复流程） */
  const handleErrorSaved = useCallback(
    (item: ErrorItem, _subject: Subject) => {
      setRefreshKey((k) => k + 1)
      const short =
        item.questionText.length > 30 ? `${item.questionText.slice(0, 30)}…` : item.questionText
      sendMessage(`我刚录入了一道新错题：${short}，帮我分析一下`)
    },
    [sendMessage],
  )

  return (
    <>
      <div className="page-background" aria-hidden="true" />
      <main className="chat-page">
        <header className="chat-header">
          <h1 className="chat-title">
            AI 辅导
            <span className="chat-title-en">AI Tutor</span>
          </h1>
          <div className="chat-header-actions">
            {/* 窄屏：右侧面板改浮层 */}
            <button
              type="button"
              className="chat-header-btn"
              onClick={() => setEntryOpen(true)}
            >
              录入错题
            </button>
            {/* 日/夜切换（复用全局 ThemeContext） */}
            <button
              type="button"
              className="chat-header-btn"
              onClick={toggleTheme}
              aria-label={theme === 'day' ? '切换到夜间模式' : '切换到日间模式'}
              title={theme === 'day' ? '切换到夜间模式' : '切换到日间模式'}
            >
              {theme === 'day' ? (
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
                  <circle cx="12" cy="12" r="4" fill="currentColor" />
                  <path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                </svg>
              ) : (
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
                  <path d="M21 12.79A9 9 0 1 1 11.21 3 7 7 0 0 0 21 12.79z" fill="currentColor" />
                </svg>
              )}
            </button>
          </div>
        </header>

        <div className="chat-layout">
          {/* 聊天主区域（快速引用收进输入框「+」浮层，不再常驻左栏） */}
          <section className="chat-center glass">
            <MessageList
              messages={messages}
              typing={typing}
              pendingHint={pendingHint}
              onCollect={collectMessage}
            />
            <InputArea
              value={draft}
              onChange={setDraft}
              onSend={() => {
                if (!draft.trim() && refs.length === 0) return
                // 媒体 chip 走异步、文本 chip 走同步，这里只负责分流
                const mediaRefs = refs.filter((r) => r.source === 'f_media')
                if (mediaRefs.length > 1) {
                  // 契约 ChatMediaJobRequest 只收**一个** mediaKey。多图时
                  // 明确拒绝并说明，绝不静默丢图——用户刚拍的照片被悄悄吞掉
                  // 是最糟的失败方式（与后端并发上限 429 同一口径）。
                  setMessages((prev) => [
                    ...prev,
                    {
                      id: genId('msg'),
                      role: 'ai',
                      content: '一次只能看一张题图，请先把多余的图片删掉再问。',
                      createdAt: Date.now(),
                    },
                  ])
                  return
                }
                const mediaKey = mediaRefs[0]?.text
                const content = mediaKey
                  ? composeWithoutMedia(draft, refs)
                  : composeWithRefs(draft, refs)
                // payload chip 不再贡献正文；只有结构化上下文、没有草稿时不能发空 content
                if (!content.trim()) {
                  setToast('请先输入想问的问题，再发送推荐卡上下文')
                  return
                }
                let structuredPayload: ChatStructuredPayload | undefined
                try {
                  structuredPayload = structuredPayloadOf(refs)
                } catch (err) {
                  // 多 payload 合并语义未定义：fail-closed，不静默取第一条/覆盖
                  setToast(err instanceof Error ? err.message : '一次只能携带一张结构化推荐卡')
                  return
                }
                sendMessage(content, mediaKey, structuredPayload)
                setRefs([])
              }}
              disabled={typing}
              inputRef={inputRef}
              refs={refs}
              onRemoveRef={removeRef}
              renderMediaCapture={() => (
                <MediaCapturePanel
                  compact
                  onCard={handleMediaCard}
                  onClear={(key) => removeMediaRef(key)}
                  onSortPrompt={sendSortPrompt}
                  onSortCustom={fillInput}
                  onGeneratePlan={handleGeneratePlan}
                  onSummarize={handleSummarize}
                />
              )}
              renderQuickPanel={(close) => {
                // D58 双入口的快捷引用侧：恰好一张题图时「题目排序」可用
                // （多图无法确定排序对象，置灰 + hover 提示；契约只收一个 mediaKey）
                const mediaRefs = refs.filter((r) => r.source === 'f_media')
                const singleMediaKey = mediaRefs.length === 1 ? mediaRefs[0]?.text : undefined
                const sortHint =
                  mediaRefs.length === 0
                    ? '先点「拍题」上传题目照片，排序才有对象'
                    : '一次只能带一张题图，请先删掉多余的图片'
                return (
                  <ReferencePanel
                    compact
                    onFillInput={fillInput}
                    onSendQuick={sendMessage}
                    refreshKey={refreshKey}
                    onPicked={close}
                    renderSortTab={() => (
                      <SortOptionsList
                        enabled={singleMediaKey !== undefined}
                        disabledHint={sortHint}
                        onQuickSort={(prompt) => sendSortPrompt(prompt)}
                        onCustomSort={(template) => {
                          fillInput(template)
                        }}
                        onPicked={close}
                      />
                    )}
                  />
                )
              }}
            />
          </section>
        </div>

        {/* D51 划选工具条（引用主对话 / 随手问 / 收藏） */}
        {sel && (
          <SelectionToolbar
            x={sel.x}
            y={sel.y}
            text={sel.text}
            onQuote={addQuoteRef}
            onFloat={(text) => {
              setFloatInit(text)
              setFloatOpen(true)
            }}
            onCollect={collectSelected}
            onDone={() => setSel(null)}
          />
        )}

        {/* D21/D28 首页推荐卡区：登录态产品首页即 /chat，挂在对话下方；不改 App.jsx 路由 */}
        <HomeCardsSection
          onCardClick={addHomeCardRef}
          onStarter={(text) => void sendMessage(text)}
        />

        {toast && <Toast text={toast} onDone={() => setToast(null)} />}

        {/* D51 随手问浮窗（受限 Chat 基础问答） */}
        {floatOpen && (
          <FloatChat
            initialText={floatInit}
            onAddToMain={addFloatRef}
            onClose={() => setFloatOpen(false)}
          />
        )}

        {/* 录入错题浮层 */}
        {entryOpen && (
          <>
            <div className="chat-entry-mask" onClick={() => setEntryOpen(false)} aria-hidden="true" />
            <div className="chat-entry-pop glass">
              <div className="chat-entry-pop-head">
                <span>录入新错题</span>
                <button type="button" onClick={() => setEntryOpen(false)} aria-label="关闭">
                  ×
                </button>
              </div>
              <ErrorEntryPanel
                onSaved={(item, subject) => {
                  handleErrorSaved(item, subject)
                  setEntryOpen(false)
                }}
              />
            </div>
          </>
        )}
      </main>
    </>
  )
}
