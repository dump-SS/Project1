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
  EGRESS_CONFIRM_EVENT,
  _pendingCountForTest,
  requestEgressConfirm,
  resolveEgressConfirm,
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
});
