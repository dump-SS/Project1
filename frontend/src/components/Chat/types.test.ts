/**
 * 引用块分流单测（结构化 refs PR3）：
 * - 无 payload 的普通 chip 继续 `[label] text`，行为逐字不变；
 * - 带 payload 的 chip 不再把 JSON 拼进正文（返回空串），上下文走独立 structuredPayload；
 * - 多 payload 合并语义未定义 → fail-closed 抛错，绝不静默取第一条/覆盖。
 */
import { describe, expect, it } from 'vitest';
import { refChipWireText, structuredPayloadOf, type RefChip } from './types';

describe('refChipWireText', () => {
  it('无 payload 的普通 chip：[label] text，与从前一致', () => {
    const chip: RefChip = { id: 'r1', label: '引用', text: '被划选的原文' };
    expect(refChipWireText(chip)).toBe('[引用] 被划选的原文');
  });

  it('带 payload：不再序列化 JSON 拼正文（返回空串）', () => {
    const chip: RefChip = {
      id: 'r2',
      label: '继续计划',
      text: '继续 11-11 计划',
      payload: { refs: { planId: 'p1' }, instruction: '基于计划现状继续' },
    };
    expect(refChipWireText(chip)).toBe('');
  });

  it('payload 为 null 时按普通 chip 处理', () => {
    const chip: RefChip = { id: 'r3', label: '引用', text: 'x', payload: null };
    expect(refChipWireText(chip)).toBe('[引用] x');
  });
});

describe('structuredPayloadOf', () => {
  it('单个 payload 原样返回', () => {
    const payload = { refs: { planId: 'p1' }, instruction: '继续' };
    expect(structuredPayloadOf([{ id: 'r', label: '卡', text: '标题', payload }])).toBe(payload);
  });

  it('没有 payload 返回 undefined', () => {
    expect(structuredPayloadOf([{ id: 'r', label: '引用', text: 'x' }])).toBeUndefined();
  });

  it('多个 payload 抛错（不静默覆盖）', () => {
    const refs: RefChip[] = [
      { id: 'r1', label: '卡1', text: 'a', payload: { refs: { planId: 'p1' } } },
      { id: 'r2', label: '卡2', text: 'b', payload: { refs: { goalId: 'g1' } } },
    ];
    expect(() => structuredPayloadOf(refs)).toThrow(/一次只能携带一个 structuredPayload/);
  });
});
