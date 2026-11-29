/**
 * 带图/题面出域的一次性确认（A1，2026-11-27 Skyer 复核）。
 *
 * 后端在 `knowledgeAiEgressEnabled` 关闭时，对带图/题面入口返回
 * **428 `EGRESS_CONFIRM_REQUIRED`**；`http.ts` 捕获后调用
 * `requestEgressConfirm()`，由全局 `<EgressConfirmDialog />` 弹窗，
 * 用户选择后 `resolveEgressConfirmFor(id, ok)` 把结果交回去，再带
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
/** 队列被动清空（最后一个等待请求被 abort）时通知弹窗收起。 */
export const EGRESS_CONFIRM_CLOSE_EVENT = 'epochx:egress-confirm-close'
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
 * 等待弹窗选择的请求队列（lead rework 2026-11-29 两轮收口）。
 *
 * 第一轮（单 resolver → FIFO）：两个请求接连 428 时，后一个会覆盖前一个，
 * 前一个 Promise **永远 pending** 且确认结果张冠李戴。FIFO 后所有 Promise 都
 * 能 settle。
 *
 * 第二轮（选择与请求身份绑定，2026-11-29 联调返工收口）：**每个请求有唯一
 * `id`**，弹窗事件与结算调用都带 id——`resolveEgressConfirmFor` 只结算
 * 「id 仍是队首」的请求，**旧回调不能结算新请求**。修复的真实竞态：
 * Dialog 勾选「以后」后异步保存开关期间，遮罩点击会把队首（正在保存的请求）
 * 取消掉并推进队列，而保存完成后的旧回调 `finish(true)` 会把**下一个请求**
 * 误确认——id 绑定后该回调被模块忽略。
 *
 * 另：请求被 abort（组件卸载）时自动退出队列——死请求不再占位、不再为它
 * 弹窗；若它正是队首，弹窗切到下一个或（队列空）广播 CLOSE 事件收起弹窗。
 */
interface PendingConfirm {
  id: number
  scene: EgressConfirmScene
  resolve: (ok: boolean) => void
  signal: AbortSignal | null
  onAbort: (() => void) | null
}

let seq = 0
const queue: PendingConfirm[] = []

/** 把队首弹出去（事件带队首的 scene **和 id**，弹窗文案与结算身份随之绑定）。 */
function announceHead(): void {
  const head = queue[0]
  if (!head || typeof window === 'undefined') return
  window.dispatchEvent(
    new CustomEvent(EGRESS_CONFIRM_EVENT, {
      detail: { scene: head.scene, id: head.id },
    }),
  )
}

/** 队列被动清空（等待者全部 abort）时让弹窗收起——没有可结算的请求了。 */
function announceClose(): void {
  if (typeof window === 'undefined') return
  window.dispatchEvent(new Event(EGRESS_CONFIRM_CLOSE_EVENT))
}

/** 等用户在弹窗里做选择。并发请求按序排队，各自文案与结算身份一一对应。
 *  队列空时本请求立即弹窗；已有等待者时静默入队，轮到它才弹。
 *  `signal`：调用方 fetch 的 AbortSignal——请求死掉时自动退出队列（不再为
 *  它弹窗），其 Promise 以 false 结束（上层按「已取消」处理，不会悬挂）。 */
export function requestEgressConfirm(
  scene: EgressConfirmScene = 'photo',
  signal?: AbortSignal | null,
): Promise<boolean> {
  return new Promise((resolve) => {
    // 已 abort 的请求快速路径：不入队、不弹窗，直接结束
    if (signal?.aborted) {
      resolve(false)
      return
    }
    const entry: PendingConfirm = {
      id: ++seq,
      scene,
      resolve,
      signal: signal ?? null,
      onAbort: null,
    }
    entry.onAbort = () => {
      const wasHead = queue[0] === entry
      const idx = queue.indexOf(entry)
      if (idx !== -1) {
        queue.splice(idx, 1)
        // 只有原队首被移除才需要弹下一张 / 收起弹窗；中间位置移除不影响队首
        if (wasHead) {
          if (queue.length > 0) announceHead()
          else announceClose()
        }
      }
      resolve(false) // 必须 settle：上层拿到 false → 按「已取消」收尾，不悬挂
    }
    if (signal) signal.addEventListener('abort', entry.onAbort, { once: true })
    queue.push(entry)
    // 只有自己成为队首（之前没有任何等待者）才派发弹窗事件；
    // 否则等 resolveEgressConfirmFor 出队后接管（防止后入者覆盖在前的弹窗）。
    if (queue.length === 1) {
      announceHead()
    }
  })
}

/**
 * 结算**指定 id** 的请求：id 必须等于当前队首，否则忽略（无害化）。
 * 这是组件层的正确结算入口——遮罩/按钮回调都应带上自己收到的 id，
 * 让「旧回调不能结算新请求」由模块强制，而不是靠组件自觉。
 *
 * 返回**是否真的结算了**：组件要据此决定后续 UI 动作（如关弹窗）——
 * 过期回调必须对弹窗零副作用（lead rework 2026-11-29 三轮收口：旧回调
 * 不能把下一张弹窗藏掉）。
 */
export function resolveEgressConfirmFor(id: number, ok: boolean): boolean {
  const head = queue[0]
  if (!head || head.id !== id) return false // 身份不匹配：过期回调，忽略
  detachSignal(head)
  queue.shift()
  head.resolve(ok)
  if (queue.length > 0) {
    announceHead()
  } else {
    announceClose()
  }
  return true
}

/** 兼容入口：不带身份的旧调用（只作用于当前队首）。组件层优先用
 *  resolveEgressConfirmFor；测试与既有调用方仍可安全使用。 */
export function resolveEgressConfirm(ok: boolean): void {
  const head = queue[0]
  if (!head) return
  resolveEgressConfirmFor(head.id, ok)
}

function detachSignal(entry: PendingConfirm): void {
  if (entry.signal && entry.onAbort) {
    entry.signal.removeEventListener('abort', entry.onAbort)
  }
  entry.onAbort = null
}

/** 测试辅助：当前排队中的请求数（非导出契约，勿在业务代码使用）。 */
export function _pendingCountForTest(): number {
  return queue.length
}
