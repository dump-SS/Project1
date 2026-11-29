/**
 * 题本「带题问 AI」面板（契约 v1.26.0，附录 C 1C；后端 feat/error-book-v126 @ 60954d9）。
 *
 * ## 独立交付说明（2026-11-29 lead 派单）
 *
 * 本组件 + `services/errorBookQa.ts` 是独立交付单元：**未接知识页**——挂载点由
 * lead 与 dev8 一起接（避免双方同时改同一块）。挂载指引：
 *
 * ```tsx
 * import ErrorBookQaPanel from '@/components/ErrorBook/QaPanel'
 *
 * <ErrorBookQaPanel
 *   errorId={record.errorId}          // 后端题本记录 id（errorRecordId）
 *   questionText={record.rawText}     // 题面：只用于本地展示，组件绝不发送
 *   initialSnapshot={record.explanationSnapshot?.text ?? null}  // 已存快照，重开仍可读
 *   onSnapshotSaved={() => reloadList()}  // 可选：保存成功后刷新列表（拿最新快照）
 *   onClose={() => setOpen(null)}     // 可选
 * />
 * ```
 * 约束：调用方**不要**把主对话状态注入本组件（问答不回流主对话）；
 * 题面文本只传展示用，组件内部不会把它放进任何请求。
 *
 * ## 行为纪律（派单逐条）
 *
 * - 每次提问**只发** `content + ephemeral + errorRecordId` 三字段（见 errorBookQa.ts）；
 *   浮窗历史不传（每轮独立）、题面不传（服务端自己读）、图片不传；
 * - 428：全局 EgressConfirmDialog 以**题面文案**弹出（error_book_text 场景），
 *   用户取消则本轮静默不发（ApiError 428「已取消」），不显示错误；
 * - 危机转介照实展示：`crisis=true` 时按转介样式渲染，**不提供保存按钮**（转介不是讲解）；
 * - 保存由用户点按：每条 AI 回答下方「保存为讲解」→ PUT 覆盖式保存；
 *   成功后本面板内立即显示「已保存的讲解」，重开面板（重新挂载/initialSnapshot）仍可读；
 * - 失败保留当前回答：保存/发送失败只提示，不清空面板内容；
 * - 404（记录已删除/非本人）→ 失效态：禁用输入，提示题目不在题本里。
 */
import { useState } from 'react'

import { Button, Input } from 'antd'

import { askErrorRecord, saveExplanationSnapshot } from '@/services/errorBookQa'
import { ApiError, isNetworkError } from '@/services/http'
import styles from './QaPanel.module.css'

interface QaTurn {
  id: string
  role: 'user' | 'ai'
  content: string
  /** 危机转介轮：展示样式不同，且不提供「保存为讲解」 */
  crisis?: boolean
}

interface QaPanelProps {
  /** 后端题本记录 id（errorRecordId） */
  errorId: string
  /** 题面：仅本地展示，绝不进入任何请求 */
  questionText: string
  /** 已保存的讲解快照（重开仍可读）；undefined = 尚未保存过 */
  initialSnapshot?: string | null
  /** 保存成功后回调（挂载方可借此刷新列表取最新快照） */
  onSnapshotSaved?: (text: string) => void
  onClose?: () => void
}

let seq = 0
const genTurnId = () => `qa_${Date.now()}_${(seq += 1)}`

export default function ErrorBookQaPanel({
  errorId,
  questionText,
  initialSnapshot,
  onSnapshotSaved,
  onClose,
}: QaPanelProps) {
  const [turns, setTurns] = useState<QaTurn[]>([])
  const [draft, setDraft] = useState('')
  const [typing, setTyping] = useState(false)
  /** 保存状态：本面板会话内最新一次保存的结果；saving 时禁用所有保存按钮 */
  const [savedText, setSavedText] = useState<string | null>(initialSnapshot ?? null)
  const [savingId, setSavingId] = useState<string | null>(null)
  const [notice, setNotice] = useState('')
  /** 404 失效态：题目已不在题本里（被删/非本人），禁用输入 */
  const [dead, setDead] = useState(false)

  const send = async () => {
    const content = draft.trim()
    if (!content || typing || dead) return
    setDraft('')
    setNotice('')
    setTurns((prev) => [...prev, { id: genTurnId(), role: 'user', content }])
    setTyping(true)
    try {
      const resp = await askErrorRecord(errorId, content)
      const crisis = resp.crisis === true
      setTurns((prev) => [
        ...prev,
        { id: genTurnId(), role: 'ai', content: resp.reply || '（未收到回复）', crisis },
      ])
    } catch (err) {
      if (err instanceof ApiError) {
        if (err.status === 404) {
          // 记录已删除/失效：进入失效态（派单「404 失效」真跑项）
          setDead(true)
          setNotice('这道题已不在题本里，无法继续提问')
        } else if (err.status === 428 && err.message === '已取消') {
          // 用户在弹窗点了取消：静默，不算错误
        } else {
          setNotice(err.message || '这次没能回答，稍后再试')
        }
      } else if (isNetworkError(err)) {
        setNotice('网络不通，稍后再试')
      } else {
        setNotice('这次没能回答，稍后再试')
      }
    } finally {
      setTyping(false)
    }
  }

  const save = async (turn: QaTurn) => {
    if (savingId || turn.crisis) return
    setSavingId(turn.id)
    setNotice('')
    try {
      const record = await saveExplanationSnapshot(errorId, turn.content)
      const text = record.explanationSnapshot?.text ?? turn.content
      setSavedText(text)
      onSnapshotSaved?.(text)
    } catch (err) {
      // 失败保留当前回答（派单硬性要求）：回答仍在面板，只提示失败
      if (err instanceof ApiError) {
        setNotice(
          err.status === 404
            ? '这道题已不在题本里，讲解没法保存'
            : err.message || '保存没成功，回答还在，可以再试一次',
        )
        if (err.status === 404) setDead(true)
      } else {
        setNotice('保存没成功，回答还在，可以再试一次')
      }
    } finally {
      setSavingId(null)
    }
  }

  const shownSnapshot = savedText ?? initialSnapshot ?? null

  return (
    <section className={styles.panel} aria-label="带题问 AI">
      <header className={styles.head}>
        <span className={styles.title}>带题问 AI</span>
        <span className={styles.hint}>每次提问独立回答，不会带入主对话</span>
        {onClose && (
          <button type="button" className={styles.close} onClick={onClose} aria-label="关闭问答">
            ×
          </button>
        )}
      </header>

      <p className={styles.question}>{questionText}</p>

      {shownSnapshot && (
        <div className={styles.saved}>
          <div className={styles.savedLabel}>已保存的讲解</div>
          <p className={styles.savedText}>{shownSnapshot}</p>
        </div>
      )}

      <div className={styles.turns}>
        {turns.map((t) => (
          <div key={t.id} className={t.role === 'user' ? styles.userTurn : styles.aiTurn}>
            <p className={t.crisis ? styles.crisisText : undefined}>{t.content}</p>
            {t.role === 'ai' && !t.crisis && (
              <Button
                size="small"
                type="text"
                className={styles.saveBtn}
                loading={savingId === t.id}
                onClick={() => save(t)}
              >
                保存为讲解
              </Button>
            )}
          </div>
        ))}
        {typing && <p className={styles.typing}>…</p>}
        {turns.length === 0 && !typing && (
          <p className={styles.empty}>就这道题提问，回答可以保存成讲解，下次打开还在。</p>
        )}
      </div>

      {notice && <p className={styles.notice}>{notice}</p>}

      <div className={styles.composer}>
        <Input
          value={draft}
          disabled={dead || typing}
          placeholder={dead ? '这道题已失效' : '就这道题问点什么…'}
          onChange={(e) => setDraft(e.target.value)}
          onPressEnter={send}
          aria-label="题本问答输入"
        />
        <Button type="primary" onClick={send} disabled={dead || typing || !draft.trim()}>
          问
        </Button>
      </div>
    </section>
  )
}
