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
 */
import { useEffect, useState } from 'react'

import Toast from '@/components/Toast'
import { updateSettings } from '@/services/settings'
import {
  EGRESS_CONFIRM_EVENT,
  resolveEgressConfirm,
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
  const [saving, setSaving] = useState(false)
  const [toast, setToast] = useState('')

  useEffect(() => {
    const onAsk = (e: Event) => {
      const detail = (e as CustomEvent<{ scene?: EgressConfirmScene }>).detail
      setScene(detail?.scene === 'error_book_text' ? 'error_book_text' : 'photo')
      setRemember(false)
      setOpen(true)
    }
    window.addEventListener(EGRESS_CONFIRM_EVENT, onAsk)
    return () => window.removeEventListener(EGRESS_CONFIRM_EVENT, onAsk)
  }, [])

  const finish = (ok: boolean) => {
    setOpen(false)
    resolveEgressConfirm(ok)
  }

  const onContinue = async () => {
    if (remember) {
      setSaving(true)
      try {
        await updateSettings({ knowledgeAiEgressEnabled: true })
      } catch {
        // 保存失败**不阻断本次**：单次授权已经成立，照片仍可识别。
        // 但必须让用户知道「下次还会问」，不能静默——这正是 A1 的要求。
        setToast('设置没保存，下次还会问你')
      } finally {
        setSaving(false)
      }
    }
    finish(true)
  }

  if (!open) {
    return toast ? <Toast text={toast} onDone={() => setToast('')} /> : null
  }

  return (
    <>
      <div className={styles.mask} role="presentation" onClick={() => finish(false)} />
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
          <button type="button" className={styles.cancel} onClick={() => finish(false)} disabled={saving}>
            取消
          </button>
          <button type="button" className={styles.primary} onClick={onContinue} disabled={saving}>
            {saving ? '保存中…' : '继续'}
          </button>
        </div>
      </div>
      {toast && <Toast text={toast} onDone={() => setToast('')} />}
    </>
  )
}
