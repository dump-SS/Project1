// @vitest-environment jsdom
/**
 * EgressConfirmDialog 组件级回归（lead rework 2026-11-29 联调返工收口）。
 *
 * 钉住的核心竞态：勾选「以后」后异步保存开关**期间**，遮罩点击会结算当前
 * 请求并推进队列；旧保存完成后的 finish(true) 若不与请求身份绑定，会把
 * **下一个请求**误确认。真实模块（egressConfirm 队列）+ mock 的 settings：
 * 保存 Promise 挂起期间构造重叠请求，断言旧回调被 id 绑定忽略。
 *
 * 顺带回归：焦点接管（aria-modal 打开时焦点落主按钮）、
 * 队列被动清空（最后一个请求 abort）时弹窗收起。
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { act } from 'react';

import EgressConfirmDialog from './index';

vi.mock('@/services/settings', () => ({ updateSettings: vi.fn() }));

import { updateSettings } from '@/services/settings';
import {
  EGRESS_CONFIRM_EVENT,
  _pendingCountForTest,
  requestEgressConfirm,
  resolveEgressConfirm,
  resolveEgressConfirmFor,
} from '@/services/egressConfirm';

afterEach(cleanup);
beforeEach(() => {
  vi.clearAllMocks();
  // 测试间隔离：清空模块级队列残留（结算作用于队首，队列空后 no-op）
  while (_pendingCountForTest() > 0) {
    resolveEgressConfirm(false);
  }
});

/** 记录弹窗事件（scene + id）顺序。注册要发生在 requestEgressConfirm 之前。 */
function eventLog(): Array<{ scene: string; id: number | null }> {
  const events: Array<{ scene: string; id: number | null }> = [];
  window.addEventListener(EGRESS_CONFIRM_EVENT, ((e: Event) => {
    const d = (e as CustomEvent<{ scene?: string; id?: number }>).detail;
    events.push({ scene: d?.scene ?? 'photo', id: d?.id ?? null });
  }) as EventListener);
  return events;
}

describe('EgressConfirmDialog 竞态收口', () => {
  it('🔴 异步保存期间遮罩取消推进队列：旧回调不得误确认下一个请求', async () => {
    // settings 保存挂起（可控 resolve）
    let releaseSave!: (value: never) => void;
    vi.mocked(updateSettings).mockImplementation(
      // eslint-disable-next-line @typescript-eslint/no-misused-promises
      () =>
        new Promise((resolve) => {
          releaseSave = resolve;
        }),
    );

    render(<EgressConfirmDialog />);

    const events = eventLog();
    const p1 = requestEgressConfirm('photo').then((v) => ({ req: 'photo', v }));
    const p2 = requestEgressConfirm('error_book_text').then((v) => ({ req: 'text', v }));
    const photoId = events[0]?.id ?? null; // Dialog 在 onAsk 时捕获的身份
    expect(photoId).not.toBeNull();
    expect(events.map((e) => e.scene)).toEqual(['photo']); // 只弹第一张，text 静默排队
    await act(async () => {}); // flush：Dialog 收到弹窗事件渲染出 checkbox/按钮

    // 勾选「以后」→ 点继续 → 进入异步保存（saving 态，按钮 disabled 但遮罩仍可点）
    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: '继续' }));
    // 遮罩点击：结算 photo（false）并推进队列——text 弹窗接上（Dialog currentId 已切到 text）
    fireEvent.click(document.querySelector('[role="presentation"]')!);
    expect(events.map((e) => e.scene)).toEqual(['photo', 'error_book_text']);
    const textId = events[1]?.id ?? null; // text 的事件在 photo 结算后才派发
    expect(textId).not.toBeNull();

    // 旧保存完成 → 旧 onContinue 用**捕获的 photoId** finish(true)
    releaseSave(undefined as never);
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    const photoResult = await p1;
    expect(photoResult).toEqual({ req: 'photo', v: false }); // 遮罩取消生效

    // 🔴 核心断言：text 未被旧回调结算（身份 photo ≠ 队首 text，模块忽略）
    let textSettled = false;
    const probe = p2.then(() => {
      textSettled = true;
    });
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(textSettled).toBe(false);

    // 🔴 核心断言 2（lead 三轮收口）：**第二张弹窗仍然可见**——过期回调的
    // setOpen(false) 必须被模块「未结算」结果挡住，不能把下一张藏掉
    expect(screen.getByRole('dialog')).toBeTruthy();
    expect(screen.getByText('这道题的题面要发给 AI')).toBeTruthy();

    // 🔴 核心断言 3：第二张的按钮**可点**（旧回调已把自己的 savingId 清成中性态，
    // 不会被旧请求的「保存中…」污染）——**真实点击**让它完成，不直接调结算 API
    const continueBtn = screen.getByRole('button', { name: '继续' }) as HTMLButtonElement;
    expect(continueBtn.disabled).toBe(false);
    fireEvent.click(continueBtn);

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    await probe;
    const textResult = await p2;
    expect(textResult).toEqual({ req: 'text', v: true });
    expect(_pendingCountForTest()).toBe(0);
    // 结算成功后才关弹窗
    expect(screen.queryByRole('dialog')).toBeNull();
    // settings 只被旧回调调用过一次（第二张没勾「以后」，不重复保存）
    expect(updateSettings).toHaveBeenCalledTimes(1);
  });

  it('弹窗打开时焦点落在主按钮（aria-modal 焦点接管）', async () => {
    render(<EgressConfirmDialog />);
    const events = eventLog();
    const p = requestEgressConfirm('photo');
    await act(async () => {
      await new Promise((r) => requestAnimationFrame(() => r(null)));
    });
    expect(document.activeElement?.textContent).toBe('继续'); // 焦点接管
    resolveEgressConfirmFor(events[0]?.id ?? 0, true);
    await expect(p).resolves.toBe(true);
  });

  it('队列被动清空（最后一个请求 abort）时弹窗收起', async () => {
    render(<EgressConfirmDialog />);
    const controller = new AbortController();
    void requestEgressConfirm('photo', controller.signal);
    await act(async () => {}); // flush：Dialog 收到弹窗事件并打开
    expect(screen.getByRole('dialog')).toBeTruthy();
    controller.abort(); // 唯一等待者死掉 → 模块广播 CLOSE → 弹窗收起
    await act(async () => {}); // flush：Dialog 收到关闭事件
    expect(screen.queryByRole('dialog')).toBeNull(); // 不留悬空弹窗
  });

  // ---------- 四轮收口（lead 2026-11-29 22:40）：savingId 生命周期 ----------

  it('🔴 不勾「以后」连续确认两次：按钮始终可点，settings 零调用', async () => {
    render(<EgressConfirmDialog />);
    const events = eventLog();
    const p1 = requestEgressConfirm('photo');
    const p2 = requestEgressConfirm('error_book_text');
    await act(async () => {}); // flush：第一张渲染

    // 第一次：默认不勾 → 直接继续
    fireEvent.click(screen.getByRole('button', { name: '继续' }));
    await act(async () => {});
    await expect(p1).resolves.toBe(true);
    expect(events.map((e) => e.scene)).toEqual(['photo', 'error_book_text']); // 第二张接上

    // 第二张：按钮**可点**（不勾路径不得残留 savingId）
    const btn2 = screen.getByRole('button', { name: '继续' }) as HTMLButtonElement;
    expect(btn2.disabled).toBe(false);
    fireEvent.click(btn2);
    await act(async () => {});
    await expect(p2).resolves.toBe(true);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(updateSettings).not.toHaveBeenCalled(); // 没勾「以后」就绝不该 PATCH
  });

  it('🔴 队列清空后重新触发：新弹窗不被残留 savingId 卡死', async () => {
    render(<EgressConfirmDialog />);
    const events = eventLog();
    const p1 = requestEgressConfirm('photo');
    await act(async () => {});
    fireEvent.click(screen.getByRole('button', { name: '继续' })); // 不勾直接继续
    await act(async () => {});
    await expect(p1).resolves.toBe(true);
    expect(screen.queryByRole('dialog')).toBeNull(); // 队列清空，弹窗已收

    // 队列清空后再来一个新请求（模拟用户稍后在别处再次触发 428）
    const p2 = requestEgressConfirm('error_book_text');
    await act(async () => {}); // flush：新弹窗打开
    expect(screen.getByRole('dialog')).toBeTruthy();

    // 🔴 若上一轮残留 savingId，这里继续/取消/勾选会全部 disabled——死 UI
    const btn = screen.getByRole('button', { name: '继续' }) as HTMLButtonElement;
    expect(btn.disabled).toBe(false);
    fireEvent.click(btn);
    await act(async () => {});
    await expect(p2).resolves.toBe(true);
    void events;
  });

  it('🔴 旧保存挂起时第二张仍可操作；被取消的旧回调不弹误导 toast', async () => {
    // 保存**必然失败**：若旧回调不被身份守卫，会弹「设置没保存，下次还会问你」
    // 的误导 toast（该请求其实早被遮罩取消了，用户没拿到持久授权）
    vi.mocked(updateSettings).mockRejectedValue(new Error('network down'));

    render(<EgressConfirmDialog />);
    const events = eventLog();
    const p1 = requestEgressConfirm('photo'); // 勾选继续 → PATCH 挂起（reject 未到）
    const p2 = requestEgressConfirm('error_book_text');
    await act(async () => {});

    fireEvent.click(screen.getByRole('checkbox'));
    fireEvent.click(screen.getByRole('button', { name: '继续' })); // 进入保存挂起
    // PATCH 尚未返回，遮罩取消第一张并推进队列
    fireEvent.click(document.querySelector('[role="presentation"]')!);
    await act(async () => {}); // flush：第二张接上

    // 🔴 第二张必须立即可操作（saving 只对当前展示 id 生效）
    const btn2 = screen.getByRole('button', { name: '继续' }) as HTMLButtonElement;
    expect(btn2.disabled).toBe(false);
    expect(screen.queryByText('设置没保存，下次还会问你')).toBeNull(); // 误导 toast 未弹

    // 用户确认第二张
    fireEvent.click(btn2);
    await act(async () => {});
    await expect(p2).resolves.toBe(true);

    // 旧保存这时才 reject：旧回调 finishFor 身份不匹配被忽略，误导 toast 不得出现
    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });
    await expect(p1).resolves.toBe(false);
    expect(screen.queryByText('设置没保存，下次还会问你')).toBeNull();
    void events;
  });
});
