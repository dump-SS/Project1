// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { ApiError } from '@/services/http';
import type { ErrorRecord } from '@/services/errorBook';
import ErrorReviewPage from './index';

vi.mock('@/services/errorReview', () => ({
  fetchErrorReviewBatch: vi.fn(),
  submitErrorReview: vi.fn(),
  createReviewAttemptId: vi.fn(),
}));

import {
  createReviewAttemptId,
  fetchErrorReviewBatch,
  submitErrorReview,
} from '@/services/errorReview';

function record(errorId: string, rawText: string, extra: Partial<ErrorRecord> = {}): ErrorRecord {
  return {
    errorId,
    subject: 'SX',
    rawText,
    status: 'open',
    points: [],
    createdAt: '2026-11-29T10:00:00Z',
    ...extra,
  };
}

function batch(items: Array<{ record: ErrorRecord; dueDate?: string }>, dueCount = items.length) {
  return {
    items: items.map((item) => ({ record: item.record, dueDate: item.dueDate ?? '2026-11-30' })),
    dueCount,
    asOfDate: '2026-11-30',
  };
}

function renderPage(entry = '/knowledge/review?mode=today&subject=SX') {
  return render(
    <MemoryRouter initialEntries={[entry]}>
      <Routes>
        <Route path="/knowledge/review" element={<ErrorReviewPage />} />
        <Route path="/knowledge" element={<div>知识题本页</div>} />
      </Routes>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(createReviewAttemptId).mockReturnValue('11111111-1111-4111-8111-111111111111');
  vi.mocked(submitErrorReview).mockResolvedValue({
    correct: true,
    nextReviewAt: '2026-12-01',
    intervalDays: 1,
  });
});

afterEach(cleanup);

describe('ErrorReviewPage', () => {
  it('按 mode/subject 拉一轮，先题面后翻面，成功后才进入下一题', async () => {
    vi.mocked(fetchErrorReviewBatch).mockResolvedValue(batch([
      {
        record: record('e1', '第一题题面', {
          studentAnswer: '第一题作答',
          correctAnswer: '第一题答案',
          explanationSnapshot: { text: '第一题讲解' },
        }),
      },
      { record: record('e2', '第二题题面') },
    ]));

    renderPage();
    expect(await screen.findByText('第一题题面')).toBeTruthy();
    expect(screen.queryByText('第二题题面')).toBeNull();
    expect(screen.queryByText('正确答案')).toBeNull();
    expect(fetchErrorReviewBatch).toHaveBeenCalledWith(
      { mode: 'today', subject: 'SX' },
      expect.any(AbortSignal),
    );

    fireEvent.click(screen.getByRole('button', { name: '翻面看答案' }));
    expect(screen.getByText('第一题答案')).toBeTruthy();
    expect(screen.getByText('第一题讲解')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: '记住了' }));
    await waitFor(() => expect(submitErrorReview).toHaveBeenCalledWith('e1', {
      recallCorrect: true,
      reviewAttemptId: '11111111-1111-4111-8111-111111111111',
    }));
    expect(await screen.findByText('第二题题面')).toBeTruthy();
    expect(fetchErrorReviewBatch).toHaveBeenCalledTimes(1);
  });

  it('提交失败保留同一评分与 UUID，重试不换 ID', async () => {
    vi.mocked(fetchErrorReviewBatch).mockResolvedValue(batch([{ record: record('e1', '唯一题面') }]));
    vi.mocked(submitErrorReview)
      .mockRejectedValueOnce(new Error('网络中断'))
      .mockResolvedValueOnce({ correct: false, nextReviewAt: '2026-12-01', intervalDays: 1 });

    renderPage();
    await screen.findByText('唯一题面');
    fireEvent.click(screen.getByRole('button', { name: '翻面看答案' }));
    fireEvent.click(screen.getByRole('button', { name: '没记住' }));

    expect(await screen.findByText(/提交失败：网络中断/)).toBeTruthy();
    expect(screen.getByText(/已锁定为「没记住」/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '重试提交' }));

    await waitFor(() => expect(submitErrorReview).toHaveBeenCalledTimes(2));
    expect(submitErrorReview).toHaveBeenNthCalledWith(1, 'e1', {
      recallCorrect: false,
      reviewAttemptId: '11111111-1111-4111-8111-111111111111',
    });
    expect(submitErrorReview).toHaveBeenNthCalledWith(2, 'e1', {
      recallCorrect: false,
      reviewAttemptId: '11111111-1111-4111-8111-111111111111',
    });
    expect(await screen.findByText('这一轮结束')).toBeTruthy();
  });

  it('单题被删按 404 提示，可继续且不计完成', async () => {
    vi.mocked(fetchErrorReviewBatch).mockResolvedValue(batch([
      { record: record('e1', '已删除题面') },
      { record: record('e2', '下一题题面') },
    ]));
    vi.mocked(submitErrorReview).mockRejectedValueOnce(new ApiError(404, 'NOT_FOUND', 'not found'));

    renderPage();
    await screen.findByText('已删除题面');
    fireEvent.click(screen.getByRole('button', { name: '翻面看答案' }));
    fireEvent.click(screen.getByRole('button', { name: '记住了' }));

    expect(await screen.findByText('这道题已被删除或不可访问，无法评分。')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '继续下一题' }));
    expect(await screen.findByText('下一题题面')).toBeTruthy();
    expect(screen.queryByText('已删除题面')).toBeNull();
  });

  it('无答案时如实提示，不伪造内容', async () => {
    vi.mocked(fetchErrorReviewBatch).mockResolvedValue(batch([{ record: record('e1', '没有答案的题') }]));

    renderPage();
    await screen.findByText('没有答案的题');
    fireEvent.click(screen.getByRole('button', { name: '翻面看答案' }));
    expect(screen.getByText('这道题没有保存答案或讲解，只能按自己是否能回忆来判断。')).toBeTruthy();
    expect(screen.getByText('没有保存正确答案。')).toBeTruthy();
    expect(screen.getByText('没有保存讲解快照。')).toBeTruthy();
  });

  it('今日无到期题时给加练入口，加练无题则正常空态', async () => {
    vi.mocked(fetchErrorReviewBatch)
      .mockResolvedValueOnce(batch([], 0))
      .mockResolvedValueOnce(batch([], 0));

    renderPage();
    expect(await screen.findByText('今天没有到期题')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '加练一组' }));

    expect(await screen.findByText('暂时没有可加练的题')).toBeTruthy();
    expect(fetchErrorReviewBatch).toHaveBeenLastCalledWith(
      { mode: 'extra', subject: 'SX' },
      expect.any(AbortSignal),
    );
  });
});
