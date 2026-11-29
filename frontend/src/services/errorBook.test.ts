// 题本拍照服务验收：抽取只带 mediaKey；保存显式带 stage/mediaKey。
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('./http', () => ({
  apiDelete: vi.fn(),
  apiGet: vi.fn(),
  apiPatch: vi.fn(),
  apiPost: vi.fn(),
}));

import { apiPost } from './http';
import { createErrorRecord, extractErrorRecordPhoto } from './errorBook';

beforeEach(() => {
  vi.clearAllMocks();
});

describe('extractErrorRecordPhoto', () => {
  it('POST /f/error-book/extract，请求体只有 mediaKey，signal 原样透传', async () => {
    vi.mocked(apiPost).mockResolvedValue({ status: 'ready', rawText: '题面', warnings: [] } as never);
    const controller = new AbortController();
    await extractErrorRecordPhoto('user/u1/a.png', controller.signal);
    expect(apiPost).toHaveBeenCalledWith(
      '/f/error-book/extract',
      { mediaKey: 'user/u1/a.png' },
      controller.signal,
    );
  });
});

describe('createErrorRecord', () => {
  it('拍照保存带 mediaKey 与 stage，用户显式确认后才调用', async () => {
    vi.mocked(apiPost).mockResolvedValue({ errorId: 'e1' } as never);
    const payload = {
      subject: 'SX',
      rawText: '校对后的题面',
      mediaKey: 'user/u1/a.png',
      errorCause: 'concept_unclear' as const,
      intent: 'review' as const,
      stage: 'organized' as const,
    };
    await createErrorRecord(payload);
    expect(apiPost).toHaveBeenCalledWith('/error-book', payload);
  });
});
