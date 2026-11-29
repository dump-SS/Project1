/**
 * 出域确认弹窗的**请求队列**测试（lead rework 2026-11-29 收口①，stub 不走浏览器）。
 *
 * 旧实现单个 resolver 的两个真实缺陷，这里都钉住：
 * 1. 两个请求接连 428 时后一个覆盖前一个 → 前一个 Promise **永远 pending**
 *    （请求永不结束、组件永远 loading）——队列化后所有 Promise 都能 settle；
 * 2. 确认结果可能张冠李戴（文案对应 A、结果给了 B）——队列化后队首的
 *    resolve 只归队首的请求，弹窗事件文案（scene）与请求一一对应。
 *
 * @vitest-environment jsdom
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import {
  EGRESS_CONFIRM_CLOSE_EVENT,
  EGRESS_CONFIRM_EVENT,
  _pendingCountForTest,
  requestEgressConfirm,
  resolveEgressConfirm,
  resolveEgressConfirmFor,
  type EgressConfirmScene,
} from './egressConfirm';

/** 记录每次弹窗事件的 scene 顺序（文案与请求对应性的观察窗口）。 */
function sceneLog(): EgressConfirmScene[] {
  const log: EgressConfirmScene[] = [];
  window.addEventListener(EGRESS_CONFIRM_EVENT, ((e: CustomEvent) => {
    log.push(e.detail?.scene ?? 'photo');
  }) as EventListener);
  return log;
}

/** 记录弹窗事件的 id 顺序（身份绑定观察窗口）。 */
function idLog(): Array<number | undefined> {
  const log: Array<number | undefined> = [];
  window.addEventListener(EGRESS_CONFIRM_EVENT, ((e: CustomEvent) => {
    log.push(e.detail?.id);
  }) as EventListener);
  return log;
}

/** 收到过 CLOSE 事件（弹窗应收起）的计数器（注册一次，读 .n）。 */
function closeCounter(): { n: number } {
  const counter = { n: 0 };
  window.addEventListener(EGRESS_CONFIRM_CLOSE_EVENT, () => {
    counter.n += 1;
  });
  return counter;
}

describe('egressConfirm 请求队列', () => {
  beforeEach(() => {
    vi.restoreAllMocks();
    // 清空可能残留的队列（模块级状态）：resolve 到空为止
    while (_pendingCountForTest() > 0) {
      resolveEgressConfirm(false);
    }
  });

  afterEach(() => {
    while (_pendingCountForTest() > 0) {
      resolveEgressConfirm(false);
    }
  });

  it('单请求：事件带自己的 scene，选择结果如实返回', async () => {
    const log = sceneLog();
    const p = requestEgressConfirm('error_book_text');
    expect(log).toEqual(['error_book_text']);

    resolveEgressConfirm(true);
    await expect(p).resolves.toBe(true);
    expect(_pendingCountForTest()).toBe(0);
  });

  it('🔴 照片与文字请求重叠：两个 Promise 都能结束，确认结果不串位', async () => {
    const log = sceneLog();
    const photoP = requestEgressConfirm('photo');
    const textP = requestEgressConfirm('error_book_text');

    // 只弹第一张（文案对应先来的照片请求）；第二个静默排队
    expect(log).toEqual(['photo']);
    expect(_pendingCountForTest()).toBe(2);

    // 确认第一个 → photo resolve(true)，第二个弹窗自动接上（scene=error_book_text）
    resolveEgressConfirm(true);
    await expect(photoP).resolves.toBe(true);
    expect(log).toEqual(['photo', 'error_book_text']);
    expect(_pendingCountForTest()).toBe(1);

    // 取消第二个 → text resolve(false)。两个 Promise 全部 settle，没有一个 pending 泄漏
    resolveEgressConfirm(false);
    await expect(textP).resolves.toBe(false);
    expect(_pendingCountForTest()).toBe(0);
  });

  it('🔴 重叠时后一个绝不覆盖前一个（旧实现的主要缺陷）', async () => {
    const results: Array<boolean | 'pending'> = [];
    const p1 = requestEgressConfirm('photo').then((v) => {
      results.push(v);
      return v;
    });
    const p2 = requestEgressConfirm('error_book_text').then((v) => {
      results.push(v);
      return v;
    });

    // p1 尚未选择：p2 的到来不得改变 p1 的等待状态（旧实现这里 resolver 被覆盖）
    resolveEgressConfirm(true); // 只作用于队首 p1
    resolveEgressConfirm(false); // 作用于 p2
    await Promise.all([p1, p2]);
    // 结果顺序与确认顺序一一对应：photo=true、text=false
    expect(results).toEqual([true, false]);
  });

  it('先取消队首，后面的请求接着弹（队列不卡死）', async () => {
    const log = sceneLog();
    const p1 = requestEgressConfirm('photo');
    const p2 = requestEgressConfirm('error_book_text');

    resolveEgressConfirm(false); // 取消 photo
    await expect(p1).resolves.toBe(false);
    expect(log).toEqual(['photo', 'error_book_text']);

    resolveEgressConfirm(true); // 文字请求继续
    await expect(p2).resolves.toBe(true);
    expect(_pendingCountForTest()).toBe(0);
  });

  it('无等待者时 resolve 安全 no-op', () => {
    expect(() => resolveEgressConfirm(true)).not.toThrow();
    expect(_pendingCountForTest()).toBe(0);
  });

  it('scene 缺省为 photo（既有带图调用零改动）', async () => {
    const log = sceneLog();
    const p = requestEgressConfirm();
    expect(log).toEqual(['photo']);
    resolveEgressConfirm(true);
    await expect(p).resolves.toBe(true);
  });

  // ---------- 第二轮联调返工收口（2026-11-29）：身份绑定 + abort 退队 ----------

  it('🔴 旧回调不能结算新请求（id 绑定）', async () => {
    const log = sceneLog();
    const ids = idLog();
    const p1 = requestEgressConfirm('photo');
    const p2 = requestEgressConfirm('error_book_text');
    // photo（异步保存期间）被遮罩取消并推进队列，下一个弹窗接上
    resolveEgressConfirm(true);
    const photoId = ids[0]!; // 旧回调捕获的仍是 photo 的身份

    // 旧保存完成 → 旧回调拿 photo 身份 finish(true)——模块必须忽略（p2 未被误确认）
    resolveEgressConfirmFor(photoId, true);

    expect(log).toEqual(['photo', 'error_book_text']); // 没有多余的第三张弹窗
    expect(_pendingCountForTest()).toBe(1); // p2 还在等用户
    resolveEgressConfirm(true); // 用户真正确认 p2
    await expect(p2).resolves.toBe(true);
    await expect(p1).resolves.toBe(true);
  });

  it('🔴 resolveEgressConfirmFor 身份不匹配时安全忽略（无害化）', async () => {
    const ids = idLog(); // 先注册监听（事件在 requestEgressConfirm 里同步派发）
    const p = requestEgressConfirm('photo');
    const id = ids[0]!;
    // 用错误的大 id / 小 id / 同一 id 之外的一切调用：不影响队列与 promise
    resolveEgressConfirmFor(id + 999, true);
    resolveEgressConfirmFor(0, true);
    expect(_pendingCountForTest()).toBe(1);
    resolveEgressConfirmFor(id, true);
    await expect(p).resolves.toBe(true);
    expect(_pendingCountForTest()).toBe(0);
  });

  it('🔴 已 abort 的队首请求退出队列：弹窗切到下一个', async () => {
    const log = sceneLog();
    const controller1 = new AbortController();
    const p1 = requestEgressConfirm('photo', controller1.signal);
    const p2 = requestEgressConfirm('error_book_text');

    controller1.abort(); // 第一个请求死掉（组件卸载）
    await expect(p1).resolves.toBe(false); // 必须 settle，不悬挂
    expect(log).toEqual(['photo', 'error_book_text']); // 第二个接上弹
    expect(_pendingCountForTest()).toBe(1);

    resolveEgressConfirm(true);
    await expect(p2).resolves.toBe(true);
  });

  it('🔴 已 abort 的最后一个请求退出队列：广播 CLOSE 收起弹窗', async () => {
    const closeCounterRef = closeCounter();
    const controller = new AbortController();
    const p = requestEgressConfirm('photo', controller.signal);
    expect(_pendingCountForTest()).toBe(1);

    controller.abort(); // 唯一等待者死掉：没有可结算的请求，弹窗应收起
    await expect(p).resolves.toBe(false);
    expect(_pendingCountForTest()).toBe(0);
    expect(closeCounterRef.n).toBeGreaterThanOrEqual(1); // CLOSE 事件已派发（Dialog 收起）
  });

  it('🔴 中间位置的请求 abort 不打扰队首弹窗', async () => {
    const log = sceneLog();
    const c2 = new AbortController();
    const p1 = requestEgressConfirm('photo');
    const p2 = requestEgressConfirm('error_book_text', c2.signal);
    const p3 = requestEgressConfirm('photo');

    c2.abort(); // 队列中间的死请求移除，队首 photo 的弹窗不受影响
    await expect(p2).resolves.toBe(false);
    expect(log).toEqual(['photo']); // 没有重新派发队首事件（Dialog 不重置勾选）
    expect(_pendingCountForTest()).toBe(2);

    resolveEgressConfirm(true);
    await expect(p1).resolves.toBe(true);
    resolveEgressConfirm(true);
    await expect(p3).resolves.toBe(true);
  });

  it('请求已 abort 再入队：快速路径直接结束，不入队不弹窗', async () => {
    const log = sceneLog();
    const controller = new AbortController();
    controller.abort(); // 先 abort 再请求
    const p = requestEgressConfirm('photo', controller.signal);
    expect(log).toEqual([]); // 不派发事件
    expect(_pendingCountForTest()).toBe(0);
    await expect(p).resolves.toBe(false);
  });
});
