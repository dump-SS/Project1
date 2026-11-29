/**
 * 带图出域的一次性确认（A1，2026-11-27 Skyer 复核）。
 *
 * 后端在 `knowledgeAiEgressEnabled` 关闭时，对带图入口返回
 * **428 `EGRESS_CONFIRM_REQUIRED`**；`http.ts` 捕获后调用
 * `requestEgressConfirm()`，由全局 `<EgressConfirmDialog />` 弹窗，
 * 用户选择后 `resolveEgressConfirm()` 把结果交回去，再带
 * `X-Egress-Confirm: 1` 重试一次。
 *
 * 为什么用「事件 + Promise」而不是把弹窗塞进 http.ts：
 * http.ts 是 X1 独占的鉴权/错误处理层，不该依赖 React；组件层监听事件即可。
 *
 * 为什么不用 localStorage 记「不再问」：
 * 那会让「设置里关掉开关」之后弹窗仍被本地状态藏住——关了等于没关。
 * 持久授权只能由后端 `knowledgeAiEgressEnabled` 表达。
 */

export const EGRESS_CONFIRM_EVENT = 'epochx:egress-confirm'
export const EGRESS_CONFIRM_REQUIRED = 'EGRESS_CONFIRM_REQUIRED'

/**
 * 428 弹窗的场景标记（v1.26.0 题本问答加入，2026-11-29 lead 派单）：
 * - `photo`（默认）：带图入口——「这张照片要发给 AI 识别」（既有文案，保留）；
 * - `error_book_text`：题本受限问答——文案明确「本次发送的是文字题面」。
 * 场景只影响弹窗文案，授权语义完全一致（同一个 `knowledgeAiEgressEnabled` 开关、
 * 同一个 `X-Egress-Confirm: 1` 一次性确认）。
 */
export type EgressConfirmScene = 'photo' | 'error_book_text'

let resolver: ((ok: boolean) => void) | null = null

/** 等用户在弹窗里做选择。同一时刻只允许一个（后端请求是串行触发的）。
 *  scene 由调用方声明（apiPost 的 egressScene 参数透传），决定弹窗文案。 */
export function requestEgressConfirm(scene: EgressConfirmScene = 'photo'): Promise<boolean> {
  return new Promise((resolve) => {
    resolver = resolve
    if (typeof window !== 'undefined') {
      window.dispatchEvent(
        new CustomEvent(EGRESS_CONFIRM_EVENT, { detail: { scene } }),
      )
    }
  })
}

/** 弹窗选择结果：true = 本次继续，false = 取消。 */
export function resolveEgressConfirm(ok: boolean): void {
  const pending = resolver
  resolver = null
  pending?.(ok)
}
