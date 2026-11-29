// @vitest-environment jsdom
// 拍照录入状态机验收：上传、抽取、校对、保存及失败恢复。
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import ErrorPhotoEntry from './index';

vi.mock('@/services/fMedia', () => ({
  uploadMedia: vi.fn(),
  fetchMedia: vi.fn(),
  deleteMedia: vi.fn(),
  validateImageFile: vi.fn(() => null),
}));

vi.mock('@/services/errorBook', () => ({
  createErrorRecord: vi.fn(),
  extractErrorRecordPhoto: vi.fn(),
  ERROR_CAUSE_LABEL: {
    concept_unclear: '概念不清',
    calculation_error: '计算失误',
    misreading: '审题偏差',
    careless: '粗心',
    knowledge_gap: '知识漏洞',
    other: '其他',
  },
  ERROR_INTENT_LABEL: { review: '想复习', good: '好题', typical: '典型题', doubtful: '存疑' },
}));

import {
  uploadMedia,
  fetchMedia,
  deleteMedia,
} from '@/services/fMedia';
import {
  createErrorRecord,
  extractErrorRecordPhoto,
} from '@/services/errorBook';

const uploaded = {
  mediaId: 'm1',
  key: 'user/u1/a.png',
  contentType: 'image/png',
  size: 68,
  getUrl: '/f/media/user/u1/a.png',
};

function pick(file = new File(['x'], 'a.png', { type: 'image/png' })) {
  fireEvent.change(screen.getByTestId('error-photo-input'), { target: { files: [file] } });
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal('matchMedia', vi.fn((query: string) => ({
    matches: false,
    media: query,
    onchange: null,
    addListener: vi.fn(),
    removeListener: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    dispatchEvent: vi.fn(),
  })));
  vi.stubGlobal('URL', {
    createObjectURL: vi.fn(() => 'blob:mock'),
    revokeObjectURL: vi.fn(),
  });
  vi.mocked(uploadMedia).mockResolvedValue(uploaded);
  vi.mocked(fetchMedia).mockResolvedValue(new Blob(['img'], { type: 'image/png' }));
  vi.mocked(deleteMedia).mockResolvedValue(undefined);
  vi.mocked(extractErrorRecordPhoto).mockResolvedValue({
    status: 'ready',
    rawText: '抽取的题目草稿',
    warnings: [],
  });
  vi.mocked(createErrorRecord).mockResolvedValue({ errorId: 'e1' } as never);
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('ErrorPhotoEntry', () => {
  it('上传→抽取→校对→明确保存，payload 带 mediaKey 与 raw stage', async () => {
    const onSaved = vi.fn();
    render(<ErrorPhotoEntry open onClose={vi.fn()} initialSubject="SX" onSaved={onSaved} />);
    pick();
    const draft = await screen.findByTestId('error-photo-draft');
    expect(extractErrorRecordPhoto).toHaveBeenCalledWith('user/u1/a.png', expect.any(AbortSignal));
    fireEvent.change(draft, { target: { value: '校对后的题面' } });
    fireEvent.click(screen.getByRole('button', { name: /确认保存/ }));
    await waitFor(() => expect(createErrorRecord).toHaveBeenCalled());
    expect(createErrorRecord).toHaveBeenCalledWith({
      subject: 'SX',
      rawText: '校对后的题面',
      mediaKey: 'user/u1/a.png',
      errorCause: undefined,
      intent: undefined,
      stage: 'raw',
    });
    expect(onSaved).toHaveBeenCalled();
    // 保存成功不删原图，题本列表之后还要看
    expect(deleteMedia).not.toHaveBeenCalled();
  });

  it('needs_retake 时给可操作的重拍提示，不自动保存', async () => {
    vi.mocked(extractErrorRecordPhoto).mockResolvedValue({
      status: 'needs_retake',
      rawText: null,
      warnings: ['照片模糊，请重拍'],
    });
    render(<ErrorPhotoEntry open onClose={vi.fn()} />);
    pick();
    expect(await screen.findByText('这张照片暂时无法确定题面，请重拍')).toBeTruthy();
    expect(screen.getByText('照片模糊，请重拍')).toBeTruthy();
    expect(createErrorRecord).not.toHaveBeenCalled();
  });

  it('保存失败保留草稿与原图，用户可直接重试', async () => {
    vi.mocked(createErrorRecord).mockRejectedValue(new Error('500'));
    render(<ErrorPhotoEntry open onClose={vi.fn()} />);
    pick();
    const draft = await screen.findByTestId('error-photo-draft');
    fireEvent.change(draft, { target: { value: '不能丢的草稿' } });
    fireEvent.click(screen.getByRole('button', { name: /确认保存/ }));
    expect(await screen.findByText(/保存失败，草稿已保留/)).toBeTruthy();
    expect((screen.getByTestId('error-photo-draft') as HTMLTextAreaElement).value).toBe('不能丢的草稿');
    expect(deleteMedia).not.toHaveBeenCalled();
  });

  it('显式取消删除本次上传原图，不静默遗留', async () => {
    const onClose = vi.fn();
    render(<ErrorPhotoEntry open onClose={onClose} />);
    pick();
    await screen.findByTestId('error-photo-draft');
    fireEvent.click(screen.getByRole('button', { name: /取\s*消/ }));
    expect(deleteMedia).toHaveBeenCalledWith('user/u1/a.png');
    expect(onClose).toHaveBeenCalled();
  });

  it('重拍立即删旧图，再上传并抽取新图', async () => {
    vi.mocked(uploadMedia)
      .mockResolvedValueOnce(uploaded)
      .mockResolvedValueOnce({ ...uploaded, key: 'user/u1/b.png' });
    render(<ErrorPhotoEntry open onClose={vi.fn()} />);
    pick();
    await screen.findByTestId('error-photo-draft');
    pick(new File(['y'], 'b.png', { type: 'image/png' }));
    await waitFor(() => expect(deleteMedia).toHaveBeenCalledWith('user/u1/a.png'));
    expect(extractErrorRecordPhoto).toHaveBeenCalledWith('user/u1/b.png', expect.any(AbortSignal));
  });

  it('弱网上传失败时不抽取、不保存，也不删未上传成功的对象', async () => {
    vi.mocked(uploadMedia).mockRejectedValue(new Error('网络中断'));
    render(<ErrorPhotoEntry open onClose={vi.fn()} />);
    pick();
    expect(await screen.findByText(/上传失败：网络中断/)).toBeTruthy();
    expect(extractErrorRecordPhoto).not.toHaveBeenCalled();
    expect(createErrorRecord).not.toHaveBeenCalled();
    expect(deleteMedia).not.toHaveBeenCalled();
    expect(screen.queryByTestId('error-photo-draft')).toBeNull();
  });

  it('弱网抽取失败保留已上传原图，可重试抽取', async () => {
    vi.mocked(extractErrorRecordPhoto)
      .mockRejectedValueOnce(new Error('弱网'))
      .mockResolvedValueOnce({ status: 'ready', rawText: '重试后的题面', warnings: [] });
    render(<ErrorPhotoEntry open onClose={vi.fn()} />);
    pick();
    expect(await screen.findByText(/抽取失败：弱网/)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /重试抽取/ }));
    expect((await screen.findByTestId('error-photo-draft') as HTMLTextAreaElement).value).toBe('重试后的题面');
    expect(extractErrorRecordPhoto).toHaveBeenCalledTimes(2);
    expect(deleteMedia).not.toHaveBeenCalled();
  });
});
