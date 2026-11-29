// @vitest-environment jsdom
// 原图预览验收：正常显示；取回失败只降级提示。
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import ErrorPhotoPreview from './index';

vi.mock('@/services/fMedia', () => ({ fetchMedia: vi.fn() }));

import { fetchMedia } from '@/services/fMedia';

beforeEach(() => {
  vi.clearAllMocks();
  vi.stubGlobal('URL', {
    createObjectURL: vi.fn(() => 'blob:preview'),
    revokeObjectURL: vi.fn(),
  });
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe('ErrorPhotoPreview', () => {
  it('有 mediaKey 时取回并显示原图', async () => {
    vi.mocked(fetchMedia).mockResolvedValue(new Blob(['img'], { type: 'image/png' }));
    render(<ErrorPhotoPreview mediaKey="user/u1/a.png" />);
    const img = await screen.findByRole('img', { name: '错题原图' });
    expect(img.getAttribute('src')).toBe('blob:preview');
    expect(fetchMedia).toHaveBeenCalledWith('user/u1/a.png', expect.any(AbortSignal));
  });

  it('原图已删除/取回失败时显示可读降级提示', async () => {
    vi.mocked(fetchMedia).mockRejectedValue(new Error('404'));
    render(<ErrorPhotoPreview mediaKey="user/u1/missing.png" />);
    expect(await screen.findByText('原图已删除或不可用，题目文字仍可读')).toBeTruthy();
  });

  it('没有 mediaKey 时不渲染占位', () => {
    const { container } = render(<ErrorPhotoPreview mediaKey={null} />);
    expect(container.innerHTML).toBe('');
    expect(fetchMedia).not.toHaveBeenCalled();
  });
});
