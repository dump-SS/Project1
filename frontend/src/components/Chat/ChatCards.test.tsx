// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import ChatCards from './ChatCards';
import type { ChatCard } from './types';

vi.mock('./cardAnalytics', () => ({
  trackCardShown: vi.fn(),
  trackCardClicked: vi.fn(),
}));

vi.mock('../../context/ThemeContext.jsx', () => ({
  useTheme: () => ({ setTheme: vi.fn() }),
}));

import { trackCardClicked } from './cardAnalytics';

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location">{location.pathname}{location.search}</div>;
}

function renderCards(cards: ChatCard[]) {
  return render(
    <MemoryRouter initialEntries={['/chat']}>
      <ChatCards cards={cards} />
      <Routes>
        <Route path="/knowledge/review" element={<LocationProbe />} />
        <Route path="/study-guide" element={<LocationProbe />} />
      </Routes>
    </MemoryRouter>,
  );
}

function confirmation(payload: NonNullable<ChatCard['payload']>, title = '复习确认'): ChatCard {
  return { type: 'confirmation', title, payload };
}

beforeEach(() => {
  vi.clearAllMocks();
});

afterEach(cleanup);

describe('ChatCards 2C 复习确认卡', () => {
  it('单按钮卡去固定题本复习路由，保留合法学科并忽略 payload.path', () => {
    const card = confirmation({ action: 'open_error_review', subject: 'SX', path: '/evil' });
    renderCards([card]);

    expect(screen.getByText('复习确认')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '复习题本' }));

    expect(screen.getByTestId('location').textContent).toBe(
      '/knowledge/review?mode=today&subject=SX',
    );
    expect(trackCardClicked).toHaveBeenCalledWith(card, 'open_error_review');
  });

  it.each(['other', '数学', 'MATH'])('非法或 other 学科 %s 不进入查询参数', (subject) => {
    renderCards([confirmation({ action: 'open_error_review', subject })]);
    fireEvent.click(screen.getByRole('button', { name: '复习题本' }));
    expect(screen.getByTestId('location').textContent).toBe('/knowledge/review?mode=today');
  });

  it('二选一卡：复习题本走固定题本路由，安排复习时间固定去导学', () => {
    const card = confirmation({ action: 'choose_review_path', subject: 'SX' });
    renderCards([card]);

    expect(screen.getByRole('button', { name: '安排复习时间' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: '复习题本' }));
    expect(screen.getByTestId('location').textContent).toBe(
      '/knowledge/review?mode=today&subject=SX',
    );
    expect(trackCardClicked).toHaveBeenCalledWith(card, 'choose_review_path_review');

    fireEvent.click(screen.getByRole('button', { name: '安排复习时间' }));
    expect(screen.getByTestId('location').textContent).toBe('/study-guide');
    expect(trackCardClicked).toHaveBeenCalledWith(card, 'choose_review_path_schedule');
  });

  it('旧 start_study 确认卡行为保留', () => {
    renderCards([confirmation({
      action: 'start_study',
      task: '函数练习',
      plan: { availableMinutes: 30 },
    }, '开始学习任务')]);

    expect(screen.getByText('开始学习任务')).toBeTruthy();
    expect(screen.getByRole('button', { name: '开始学习' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: '复习题本' })).toBeNull();
  });
});
