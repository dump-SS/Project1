import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./http', () => ({
  apiGet: vi.fn(),
  apiPost: vi.fn(),
}));

import { apiGet, apiPost } from './http';
import {
  createReviewAttemptId,
  fetchErrorReviewBatch,
  submitErrorReview,
} from './errorReview';

beforeEach(() => {
  vi.clearAllMocks();
});

describe('fetchErrorReviewBatch', () => {
  it('GET /error-book/review-batch，mode/subject 与 signal 原样透传', async () => {
    const controller = new AbortController();
    vi.mocked(apiGet).mockResolvedValue({ items: [], dueCount: 0, asOfDate: '2026-11-30' } as never);
    await fetchErrorReviewBatch({ mode: 'extra', subject: 'SX' }, controller.signal);
    expect(apiGet).toHaveBeenCalledWith(
      '/error-book/review-batch',
      { mode: 'extra', subject: 'SX' },
      controller.signal,
    );
  });
});

describe('submitErrorReview', () => {
  it('提交评分时带上同一 attempt UUID 与评分', async () => {
    vi.mocked(apiPost).mockResolvedValue({ correct: true, nextReviewAt: '2026-12-01', intervalDays: 1 } as never);
    await submitErrorReview('err_1', {
      recallCorrect: false,
      reviewAttemptId: '123e4567-e89b-42d3-a456-426614174000',
    });
    expect(apiPost).toHaveBeenCalledWith('/error-book/err_1/review', {
      recallCorrect: false,
      reviewAttemptId: '123e4567-e89b-42d3-a456-426614174000',
    });
  });
});

describe('createReviewAttemptId', () => {
  it('生成小写 UUID v4', () => {
    const id = createReviewAttemptId();
    expect(id).toMatch(
      /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/,
    );
  });
});
