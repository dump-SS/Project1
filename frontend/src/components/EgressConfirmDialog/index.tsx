/**
 * 带图/题面出域确认弹窗（A1，2026-11-27 Skyer 复核；v1.26.0 题本场景文案分叉）。
 *
 * 文案口径：不出现「出域 / 开关 / data_class」等内部术语（visual-language §6.2），
 * 但必须说清「会发给 AI」，不能只用「不再显示」把权限变更包装成隐藏提示。
 * 勾选框**默认不勾**；勾选 + 继续才会把 `knowledgeAiEgressEnabled` 置 true。
 *
 * v1.26.0（2026-11-29 lead 派单）：题本受限问答的场景是**文字题面**不是照片——
 * 弹窗按事件 detail.scene 切文案（photo 照片 / error_book_text 题面），
 * 授权语义不变：同一开关、同一 `X-Egress-Confirm: 1` 一次性确认。
 *
 * 第二轮联调返工收口（2026-11-29 lead rework）：
 * - **选择与请求身份绑定**：事件 detail 带 `id`（该请求在确认队列里的身份），
 *   所有结算走 `resolveEgressConfirmFor(id, ok)`。`onContinue` 在开始时捕获
 *   当时的 id，异步保存开关完成后用**捕获值**结算——期间遮罩点击若已把该
 *   请求取消并推进队列，旧回调会因 id 不是队首而被模块忽略（修复
 *   「旧保存完成时 finish(true) 误确认下一请求」的竞态）；
 * - **层级**：z-index 提到 1100/1101——Ant Modal 默认 1000，原 300/301 会被
 *   压在下面（拍照场景 Modal 内触发的 428 弹窗必须可见可点）；
 * - **焦点接管**：弹窗打开时把焦点移到主按钮，aria-modal 语义落地；
 * - 监听 `EGRESS_CONFIRM_CLOSE_EVENT`：队列被动清空（最后一个等待请求被
 *   abort）时收起弹窗——没有可结算的请求了，不能留一个悬空弹窗。
 */
import { useEffect, useRef, useState } from 'react'

import Toast from '@/components/Toast'
import { updateSettings } from '@/services/settings'
import {
  EGRESS_CONFIRM_CLOSE_EVENT,
  EGRESS_CONFIRM_EVENT,
  resolveEgressConfirmFor,
  type EgressConfirmScene,
} from '@/services/egressConfirm'
import styles from './index.module.css'

/** 每个场景的弹窗文案（照片场景 = 既有文案，逐字保留）。 */
const SCENE_COPY: Record<EgressConfirmScene, { title: string; body: string }> = {
  photo: {
    title: '这张照片要发给 AI 识别',
    body: '这张照片会发给 AI 识别题目内容。识别完只留下题面和你拍的原图，不会用到别的地方。',
  },
  error_book_text: {
    title: '这道题的题面要发给 AI',
    body: '你在题本里就这道题提问。本次发送的是这道题的文字题面和你的问题，不会发送照片，也不会带上你的其它题目或对话。',
  },
}

export default function EgressConfirmDialog() {
  const [open, setOpen] = useState(false)
  const [scene, setScene] = useState<EgressConfirmScene>('photo')
  const [remember, setRemember] = useState(false)
  /** 保存中的请求身份：与队列 id 绑定，过期回调只清自己的（lead rework 三轮收口）。
   *  用 id 而非布尔——遮罩取消推进队列后，第二张弹窗不能被旧请求的 saving 态
   *  污染成「保存中…」而无法操作。 */
  const [savingId, setSavingId] = useState<number | null>(null)
  const [toast, setToast] = useState('')
  /** 当前展示的请求身份（队列 id）。ref 而非 state：结算回调要拿最新值且不重渲染。 */
  const currentIdRef = useRef<number | null>(null)
  const primaryRef = useRef<HTMLButtonElement>(null)
  /** saving 只对**当前展示的请求**生效（lead 四轮收口）：保存挂起期间若遮罩
   *  取消推进了队列，第二张弹窗不能被旧请求的 savingId 卡成不可操作。 */
  const saving = savingId !== null && savingId === currentIdRef.current

  useEffect(() => {
    const onAsk = (e: Event) => {
      const detail = (e as CustomEvent<{ scene?: EgressConfirmScene; id?: number }>).detail
      setScene(detail?.scene === 'error_book_text' ? 'error_book_text' : 'photo')
      currentIdRef.current = typeof detail?.id === 'number' ? detail.id : null
      setRemember(false)
      setOpen(true)
    }
    const onClose = () => {
      setOpen(false)
    }
    window.addEventListener(EGRESS_CONFIRM_EVENT, onAsk)
    window.addEventListener(EGRESS_CONFIRM_CLOSE_EVENT, onClose)
    return () => {
      window.removeEventListener(EGRESS_CONFIRM_EVENT, onAsk)
      window.removeEventListener(EGRESS_CONFIRM_CLOSE_EVENT, onClose)
    }
  }, [])

  // 焦点接管：弹窗出现时把焦点交给主按钮（aria-modal 的键盘语义落地）。
  // open 翻转时 dialog 节点已随本次提交挂载，直接 focus（jsdom 无 rAF 也不受影响）。
  useEffect(() => {
    if (open) {
      primaryRef.current?.focus()
    }
  }, [open])

  /** 按**捕获的请求身份**结算。结算后的开/关**完全由模块广播驱动**：
   *  - 结算后队列还有等待者 → 模块 announceHead（onAsk 保持开着并切文案）；
   *  - 队列空 → 模块 announceClose（onClose 收起）；
   *  - 过期回调（id 不是队首）→ 模块返回 false、不广播 → **零副作用**，
   *    弹窗保留给当前请求（lead rework 三轮收口）。
   *  这里刻意**不 setOpen(false)**：结算的可能不是当前展示那张——即使 id
   *  校验通过，盲目关窗也会和紧随的 announceHead 竞态，把下一张藏掉。 */
  const finishFor = (id: number | null, ok: boolean): boolean => {
    if (id === null) return false
    return resolveEgressConfirmFor(id, ok)
  }

  const onContinue = async () => {
    // 🔴 竞态修复核心：进函数时捕获身份。异步保存期间遮罩点击可能已把本请求
    // 结算掉并推进队列——保存完成后的这个 finish(true) 若还用「最新 id」就会
    // 误确认下一个请求；用捕获值则模块按 id 核对，不是队首直接忽略。
    const myId = currentIdRef.current
    // 🔴 四轮收口（lead 2026-11-29）：**只在实际 PATCH 时标记保存**。
    // 上一版无条件 setSavingId(myId)、只有 remember=true 才在 finally 清空——
    // 默认不勾直接继续会残留 savingId，后续弹窗（含队列下一张与队列清空后
    // 重新打开）的继续/取消/勾选全部 disabled，弹窗成死 UI。
    if (!remember) {
      finishFor(myId, true)
      return
    }
    setSavingId(myId)
    let saveFailed = false
    try {
      await updateSettings({ knowledgeAiEgressEnabled: true })
    } catch {
      // 保存失败**不阻断本次**：单次授权已经成立，照片仍可识别。
      // 但必须让用户知道「下次还会问」，不能静默——这正是 A1 的要求。
      saveFailed = true
    }
    // 收尾只清**自己的** savingId：若本请求已被遮罩取消、弹窗已切到下一张，
    // 这里恢复的是中性态（下一张的按钮可点），而不是把下一张标成保存中
    setSavingId((cur) => (cur === myId ? null : cur))
    const settled = finishFor(myId, true)
    // 误导 toast 守卫：保存失败的提示只在**本次继续真的生效**（结算成功）时
    // 弹——若本请求早被遮罩取消（settled=false），用户并没有拿到持久授权，
    // 「下次还会问你」就是误导。
    if (saveFailed && settled) {
      setToast('设置没保存，下次还会问你')
    }
  }

  if (!open) {
    return toast ? <Toast text={toast} onDone={() => setToast('')} /> : null
  }

  return (
    <>
      <div
        className={styles.mask}
        role="presentation"
        onClick={() => finishFor(currentIdRef.current, false)}
      />
      <div
        className={styles.dialog}
        role="dialog"
        aria-modal="true"
        aria-labelledby="egress-confirm-title"
        aria-describedby="egress-confirm-body"
      >
        <h2 id="egress-confirm-title" className={styles.title}>
          {SCENE_COPY[scene].title}
        </h2>
        <p id="egress-confirm-body" className={styles.body}>
          {SCENE_COPY[scene].body}
        </p>
        <label className={styles.remember}>
          <input
            type="checkbox"
            checked={remember}
            onChange={(e) => setRemember(e.target.checked)}
            disabled={saving}
          />
          {/* 保存的是照片与文字题面**共享**的同一个开关（knowledgeAiEgressEnabled），
              勾选文案必须写明作用范围与可撤回（lead rework 2026-11-29 收口②）——
              不能只说「直接识别」让用户以为只对当前这种内容生效。 */}
          <span>以后照片和题目文字都直接发给 AI，不再问我（可以在设置里改回来）</span>
        </label>
        <div className={styles.actions}>
          <button
            type="button"
            className={styles.cancel}
            onClick={() => finishFor(currentIdRef.current, false)}
            disabled={saving}
          >
            取消
          </button>
          <button
            type="button"
            ref={primaryRef}
            className={styles.primary}
            onClick={onContinue}
            disabled={saving}
          >
            {saving ? '保存中…' : '继续'}
          </button>
        </div>
      </div>
      {toast && <Toast text={toast} onDone={() => setToast('')} />}
    </>
  )
}
