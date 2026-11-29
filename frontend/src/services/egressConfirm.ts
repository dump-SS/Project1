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

/**
 * 等待弹窗选择的请求队列（lead rework 2026-11-29 收口①）。
 *
 * 旧实现是单个 `resolver` 变量：两个请求接连 428 时，后一个 `requestEgressConfirm`
 * 会覆盖 `resolver`，前一个 Promise **永远 pending**（该请求永不结束、组件永远
 * loading），且确认结果可能张冠李戴。改为 FIFO 队列：
 *
 * - 每个请求入队，队首先弹（事件带自己的 scene → 弹窗文案与该请求对应）；
 * - 用户选择后 resolve 队首并出队，队里还有就接着弹下一个（文案切到下一个场景）；
 * - **所有 Promise 都能结束**（选了就 settle），没有任何请求被静默覆盖。
 */
interface PendingConfirm {
  scene: EgressConfirmScene
  resolve: (ok: boolean) => void
}

const queue: PendingConfirm[] = []

/** 把队首弹出去（事件带队首的 scene，弹窗文案随之切换）。 */
function announceHead(): void {
  const head = queue[0]
  if (!head || typeof window === 'undefined') return
  window.dispatchEvent(
    new CustomEvent(EGRESS_CONFIRM_EVENT, { detail: { scene: head.scene } }),
  )
}

/** 等用户在弹窗里做选择。并发请求按序排队，各自文案对应各自的确认结果。
 *  队列空时本请求立即弹窗；已有等待者时静默入队，轮到它才弹。 */
export function requestEgressConfirm(scene: EgressConfirmScene = 'photo'): Promise<boolean> {
  return new Promise((resolve) => {
    queue.push({ scene, resolve })
    // 只有自己成为队首（之前没有任何等待者）才派发弹窗事件；
    // 否则等 resolveEgressConfirm 出队后接管（防止后入者覆盖在前的弹窗）。
    if (queue.length === 1) {
      announceHead()
    }
  })
}

/** 弹窗选择结果：true = 本次继续，false = 取消。只作用于**当前队首**；
 *  队列里还有等待者时接着弹下一个（文案切到它自己的 scene）。 */
export function resolveEgressConfirm(ok: boolean): void {
  const head = queue.shift()
  if (!head) return
  head.resolve(ok)
  if (queue.length > 0) {
    announceHead()
  }
}

/** 测试辅助：当前排队中的请求数（非导出契约，勿在业务代码使用）。 */
export function _pendingCountForTest(): number {
  return queue.length
}
