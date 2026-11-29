/**
 * HTTP 封装。所有 service 统一走这里，不要在组件里直接 fetch。
 *
 * 基础路径与鉴权方式对应 openapi.yaml：
 *   servers.url = /api/v1
 *   securitySchemes.sessionCookie = HttpOnly Session Cookie（sid），credentials: 'include'
 *
 * 鉴权由 AuthContext 在登录时建立（authApi.js 走 Cookie），
 * 这里只需 credentials: 'include' 让浏览器自动携带 sid，无需手动设置 Authorization 头。
 */

import type { ApiErrorBody, Pagination } from '@/types/api';
import { EGRESS_CONFIRM_REQUIRED, requestEgressConfirm, type EgressConfirmScene } from './egressConfirm';

const BASE_URL = import.meta.env.VITE_API_BASE_URL ?? '/api/v1';

/** openapi.yaml 0.2 节的统一错误格式 */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly field?: string;

  constructor(status: number, code: string, message: string, field?: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.field = field;
  }
}

/** 网络层失败判别：true 表示「接口不可达」（无 HTTP 状态），区别于接口返回的 4xx/5xx 业务错误 */
export function isNetworkError(err: unknown): boolean {
  const status = (err as { status?: number })?.status;
  return status === undefined || status === 0;
}

/**
 * 业务接口会话失效（401 UNAUTHENTICATED）时广播，由 AuthContext 接管跳转登录页。
 *
 * 用事件而不是直接 window.location.href：RequireAuth 已经实现了「弹回 /login 并
 * 记下原目标路径、登录后跳回」的完整链路，把登录态置回 anonymous 即可复用，
 * 不必在 service 层再写一套跳转。
 */
export const AUTH_EXPIRED_EVENT = 'epochx:auth-expired';

/**
 * 统一把非 2xx 响应转成 ApiError（各方法共用，避免同一段解析逻辑复制 5 份）。
 *
 * 只有「业务接口的会话失效」才广播 AUTH_EXPIRED_EVENT：
 * - /auth/login-password 密码错误是 401 PASSWORD_INCORRECT
 * - /auth/me 未登录是 401 UNAUTHORIZED（AuthContext 自己按未登录处理）
 * 这两者若一并拦截，会出现「登录失败 → 被弹回登录页」的死循环。
 */
async function throwIfNotOk(response: Response): Promise<void> {
  if (response.ok) return;

  let code = 'INTERNAL_ERROR';
  let message = `请求失败（HTTP ${response.status}）`;
  let field: string | undefined;
  try {
    const body = (await response.json()) as ApiErrorBody;
    if (body?.error) {
      code = body.error.code ?? code;
      message = body.error.message ?? message;
      field = body.error.field;
    }
  } catch {
    // 后端未上线时返回非 JSON（如 HTML 404 页），解析失败属预期，沿用默认文案
  }

  if (response.status === 401 && code === 'UNAUTHENTICATED') {
    if (typeof window !== 'undefined') {
      window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT));
    }
  }

  throw new ApiError(response.status, code, message, field);
}

/**
 * 带图出域的一次性确认（A1，2026-11-27 Skyer 复核）。
 *
 * `knowledgeAiEgressEnabled` 关闭时，后端对带图入口返回 **428
 * `EGRESS_CONFIRM_REQUIRED`**。这里捕获后交给全局弹窗
 * （`services/egressConfirm.ts` + `<EgressConfirmDialog />`）；用户点「继续」
 * 则带 `X-Egress-Confirm: 1` 重试**一次**——只重试一次，避免 428 循环。
 *
 * 只有 `apiPost` / `apiPostBinary` 用它：428 只可能由带图请求触发，
 * GET / PATCH / DELETE 不该被卷进来。
 *
 * `scene` 透传给弹窗做文案分叉（v1.26.0 题本问答）：photo=照片（既有文案，
 * 默认）、error_book_text=文字题面。授权语义不变（同一开关、同一确认头）。
 */
async function fetchWithEgressConfirm(
  url: string,
  init: RequestInit,
  scene: EgressConfirmScene = 'photo',
): Promise<Response> {
  const first = await fetch(url, init);
  if (first.status !== 428) return first;

  const body = (await first.clone().json().catch(() => null)) as
    | { error?: { code?: string } }
    | null;
  if (body?.error?.code !== EGRESS_CONFIRM_REQUIRED) return first;

  const ok = await requestEgressConfirm(scene, init.signal);
  if (!ok) {
    throw new ApiError(428, EGRESS_CONFIRM_REQUIRED, '已取消');
  }

  const retryHeaders = new Headers(init.headers);
  retryHeaders.set('X-Egress-Confirm', '1');
  return fetch(url, { ...init, headers: retryHeaders });
}

type QueryValue = string | number | boolean | undefined | null;

function buildUrl(path: string, query?: Record<string, QueryValue>): string {
  const search = new URLSearchParams();
  if (query) {
    for (const [key, value] of Object.entries(query)) {
      if (value !== undefined && value !== null && value !== '') {
        search.append(key, String(value));
      }
    }
  }
  const qs = search.toString();
  return `${BASE_URL}${path}${qs ? `?${qs}` : ''}`;
}

export async function apiPost<T>(
  path: string,
  body?: unknown,
  signal?: AbortSignal,
  /** 428 弹窗场景（v1.26.0 题本问答加，默认 photo 保留既有文案）。纯可选参数，既有调用零改动。 */
  egressScene?: EgressConfirmScene,
): Promise<T> {
  const headers: HeadersInit = { 'Content-Type': 'application/json', Accept: 'application/json' };

  const response = await fetchWithEgressConfirm(
    buildUrl(path),
    {
      method: 'POST',
      headers,
      body: body ? JSON.stringify(body) : undefined,
      credentials: 'include',
      signal,
    },
    egressScene,
  );

  await throwIfNotOk(response);

  // 无响应体（204 DELETE / 202 受理类）时容错返回；有 body 则解析
  const text = await response.text().catch(() => '');
  if (!text) return undefined as T;
  return JSON.parse(text) as T;
}

export async function apiPatch<T>(
  path: string,
  body?: unknown,
  signal?: AbortSignal,
  idempotencyKey?: string,
): Promise<T> {
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: 'application/json',
  };
  if (idempotencyKey) headers['Idempotency-Key'] = idempotencyKey;

  const response = await fetch(buildUrl(path), {
    method: 'PATCH',
    headers,
    body: body ? JSON.stringify(body) : undefined,
    credentials: 'include',
    signal,
  });

  await throwIfNotOk(response);

  // 无响应体（204 DELETE / 202 受理类）时容错返回；有 body 则解析
  const text = await response.text().catch(() => '');
  if (!text) return undefined as T;
  return JSON.parse(text) as T;
}

export async function apiPut<T>(
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const headers: HeadersInit = { 'Content-Type': 'application/json', Accept: 'application/json' };

  const response = await fetch(buildUrl(path), {
    method: 'PUT',
    headers,
    body: body ? JSON.stringify(body) : undefined,
    credentials: 'include',
    signal,
  });

  await throwIfNotOk(response);

  // 无响应体（204 DELETE / 202 受理类）时容错返回；有 body 则解析
  const text = await response.text().catch(() => '');
  if (!text) return undefined as T;
  return JSON.parse(text) as T;
}

export async function apiGet<T>(
  path: string,
  query?: Record<string, QueryValue>,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetch(buildUrl(path, query), {
    method: 'GET',
    headers: { Accept: 'application/json' },
    credentials: 'include',
    signal,
  });

  await throwIfNotOk(response);

  // 无响应体（204 DELETE / 202 受理类）时容错返回；有 body 则解析
  const text = await response.text().catch(() => '');
  if (!text) return undefined as T;
  return JSON.parse(text) as T;
}

/**
 * DELETE 方法封装。对应 openapi.yaml 中的 /learning-records/{recordId}、
 * /me/guardian-authorization 等。无请求体；成功时后端可能返回 204 无响应体
 * 或带 JSON（如 LearningRecordDeleted），均做空 body 容错。
 */
export async function apiDelete<T = undefined>(
  path: string,
  signal?: AbortSignal,
): Promise<T> {
  const response = await fetch(buildUrl(path), {
    method: 'DELETE',
    headers: { Accept: 'application/json' },
    credentials: 'include',
    signal,
  });

  await throwIfNotOk(response);

  // 无响应体（204 DELETE / 202 受理类）时容错返回；有 body 则解析
  const text = await response.text().catch(() => '');
  if (!text) return undefined as T;
  return JSON.parse(text) as T;
}

/**
 * 分页拉取全部数据。
 * openapi.yaml 约定 pageSize 上限 50，跨月查询时单页装不下，这里按页累加。
 *
 * maxPages 只是防止后端 total 异常时打成死循环的保险丝，不应成为静默截断数据的上限——
 * 之前设为 10（最多 500 条）会让高频用户的月度记录被悄悄丢掉，导致学科占比、
 * 时长趋势等聚合结果失真。这里放到 200 页（1 万条，远超任何真实用户的单次查询量），
 * 真触顶时打印告警，把"沉默的数据错误"变成"可见的信号"。
 */
export async function apiGetAllPages<T>(
  path: string,
  query: Record<string, QueryValue>,
  signal?: AbortSignal,
  maxPages = 200,
): Promise<T[]> {
  const pageSize = 50;
  const collected: T[] = [];
  let page = 1;

  while (page <= maxPages) {
    const result = await apiGet<{ items: T[]; pagination: Pagination }>(
      path,
      { ...query, page, pageSize },
      signal,
    );

    collected.push(...result.items);

    const total = result.pagination?.total ?? collected.length;
    if (collected.length >= total || result.items.length === 0) break;
    page += 1;

    if (page > maxPages) {
      // eslint-disable-next-line no-console
      console.warn(
        `[apiGetAllPages] ${path} 达到 ${maxPages} 页上限仍未取完（已取 ${collected.length}/${total}），数据可能被截断`,
      );
    }
  }

  return collected;
}

/**
 * 二进制上传（raw body，**非** multipart/form-data）。
 *
 * ## 为什么单独加这个方法，而不复用 apiPost
 *
 * F 板块「多模态拍题」要上传题目图片。后端 `backend/routes/f_media.py` 收的是**原始字节**，
 * 原因在那边有注释：`python-multipart` 没装，写 `File(...)` 会让 FastAPI **启动即报错**。
 * 所以这里必须能「把 Blob 原样当请求体发出去」，而 apiPost 会 `JSON.stringify(body)` ——
 * 那是错的（会把图片序列化成 JSON，且体积膨胀）。
 *
 * ## 为什么放在 http.ts 而不是 services/fMedia.ts 里自己 fetch
 *
 * 为了复用 `throwIfNotOk`：它统一处理了两件容易漏的事——把后端 `{error:{code,message}}`
 * 翻成 `ApiError`（否则调用方得自己判形状），以及 401 时广播 `AUTH_EXPIRED_EVENT`
 * 触发全局登出。复制一份必然随时间漂移（这文件已经 254 行，再复制一份错误处理是负债）。
 *
 * 改动范围说明（共享文件，按规矩写清）：**纯新增两个导出函数，既有 5 个方法一行未动。**
 */
export async function apiPostBinary<T>(
  path: string,
  body: Blob,
  contentType: string,
  signal?: AbortSignal,
): Promise<T> {
  // Content-Type 用**真实类型**：后端会拿它和文件魔数交叉校验，不一致直接 400。
  const headers: HeadersInit = { 'Content-Type': contentType, Accept: 'application/json' };

  const response = await fetchWithEgressConfirm(buildUrl(path), {
    method: 'POST',
    headers,
    body,
    credentials: 'include',
    signal,
  });

  await throwIfNotOk(response);

  const text = await response.text().catch(() => '');
  if (!text) return undefined as T;
  return JSON.parse(text) as T;
}

/**
 * 取回二进制（图片字节）。
 *
 * 返回 Blob 而不是 dataURL：base64 会让体积涨约 33%，且 `createObjectURL` 是浏览器
 * 唯一不需要复制整份数据的路径。调用方记得在组件卸载时 `revokeObjectURL`。
 */
export async function apiGetBlob(
  path: string,
  signal?: AbortSignal,
): Promise<Blob> {
  const response = await fetch(buildUrl(path), {
    method: 'GET',
    headers: { Accept: '*/*' },
    credentials: 'include',
    signal,
  });

  await throwIfNotOk(response);
  return response.blob();
}
