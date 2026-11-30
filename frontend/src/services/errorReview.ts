import { apiGet, apiPost } from './http';
import type { ErrorRecord, ReviewResult } from './errorBook';

export type ErrorReviewMode = 'today' | 'extra';

export interface ErrorReviewItem {
  record: ErrorRecord;
  dueDate: string;
}

export interface ErrorReviewBatch {
  items: ErrorReviewItem[];
  dueCount: number;
  asOfDate: string;
}

export interface ErrorReviewSubmit {
  recallCorrect: boolean;
  reviewAttemptId: string;
}

export function fetchErrorReviewBatch(
  params: { mode: ErrorReviewMode; subject?: string },
  signal?: AbortSignal,
): Promise<ErrorReviewBatch> {
  return apiGet('/error-book/review-batch', params, signal);
}

export function submitErrorReview(
  errorId: string,
  payload: ErrorReviewSubmit,
): Promise<ReviewResult> {
  return apiPost(`/error-book/${errorId}/review`, payload);
}

export function createReviewAttemptId(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID().toLowerCase();
  }
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (char) => {
    const random = Math.floor(Math.random() * 16);
    const value = char === 'x' ? random : (random & 0x3) | 0x8;
    return value.toString(16);
  });
}
