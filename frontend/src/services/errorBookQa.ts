/**
 * 题本问答 + 讲解快照服务（契约 v1.26.0，后端 feat/error-book-v126 @ 60954d9）。
 *
 * 附录 C 1C：题本里可带题问 AI → 用户显式保存可见讲解 → 快照归档进题本，重开仍可读。
 *
 * ## 纪律（派单硬性要求，对应契约 errorRecordId L8678）
 *
 * - 请求**只发三个字段**：`content`（当轮问题）+ `ephemeral: true` + `errorRecordId`；
 * - **不发** `structuredPayload`（题本问答不冒充普通结构化引用）、不发 `floatContext`
 *   （客户端历史，服务端不校验不拼入）、不发 `mediaKey`（不传图片）、不发题面
 *   （服务端自己从题本读，客户端只负责展示）；
 * - 不回流主对话：后端受限路径保证；前端也不把问答写进主对话状态；
 * - 428 一次性确认：`apiPost` 的 egressScene='error_book_text' 让全局弹窗显示
 *   **题面文案**（照片场景文案保留），用户同意后自动带 `X-Egress-Confirm: 1` 重试。
 *
 * ## 为什么独立成文件而不是塞进 chat.ts / errorBook.ts
 *
 * chat.ts 管带图异步任务；errorBook.ts 管题本 CRUD。本文件的这两条链路横跨
 * 两者（问答走 /chat、快照走 /error-book），且派单要求「问答组件和问答/快照
 * 服务独立交付」——独立文件 = 独立 review 单元，挂载方（知识页 / 题本页）只
 * 需要认这一个入口。
 */

import { apiPost, apiPut } from './http';

/** 同步 /chat 的受限回答（契约 ChatReply；题本问答只消费 reply / crisis）。 */
export interface ErrorRecordQaReply {
  reply: string;
  intent?: string | null;
  /** true = 危机转介：reply 是转介文案，不是讲解——展示但不提供保存 */
  crisis?: boolean;
  cards?: unknown[];
  sessionId?: string | null;
}

/**
 * 题本受限问答。**调用方只传 errorId 与当轮问题**——其余字段一律由本函数固定，
 * 调用方无法（也不应能）通过参数把历史/题面/图片带出去。
 */
export function askErrorRecord(errorId: string, content: string, signal?: AbortSignal) {
  return apiPost<ErrorRecordQaReply>(
    '/chat',
    {
      content,
      ephemeral: true,
      errorRecordId: errorId,
    },
    signal,
    // 428 弹窗场景标记：题本场景的文案明确「本次发送的是文字题面」，
    // 与照片场景（默认）区分。见 EgressConfirmDialog。
    'error_book_text',
  );
}

/** 讲解快照请求体（契约 ErrorExplanationSnapshot：纯文本 1-8000 字）。 */
export interface ExplanationSnapshotBody {
  text: string;
}

/**
 * 保存/替换讲解快照（契约 saveErrorExplanationSnapshot L3333）。
 *
 - 覆盖不追加：同一道题只保留一份，重复保存直接替换；
 - 失败时抛 ApiError——**调用方保留当前回答**（派单：失败保留当前回答），
   由组件层负责提示重试；
 - 404 = 记录已删除/非本人：组件应进入失效态。
 */
export function saveExplanationSnapshot(errorId: string, text: string) {
  return apiPut<import('./errorBook').ErrorRecord>(
    `/error-book/${encodeURIComponent(errorId)}/explanation-snapshot`,
    { text } satisfies ExplanationSnapshotBody,
  );
}
