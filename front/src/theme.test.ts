import { afterEach, describe, expect, it, vi } from 'vitest';
import { act, renderHook } from '@testing-library/react';
import { applyTheme, useTheme } from './theme';

function mockSystem(dark: boolean) {
  vi.stubGlobal(
    'matchMedia',
    vi.fn().mockReturnValue({
      matches: dark,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })
  );
}

describe('theme', () => {
  afterEach(() => {
    localStorage.clear();
    vi.unstubAllGlobals();
    delete document.documentElement.dataset.theme;
  });

  it('follows the system setting until the user chooses', () => {
    mockSystem(true);
    applyTheme();
    expect(document.documentElement.dataset.theme).toBe('dark');
  });

  it('prefers the stored choice over the system setting', () => {
    mockSystem(true);
    localStorage.setItem('modelryx-new-theme', 'light');
    applyTheme();
    expect(document.documentElement.dataset.theme).toBe('light');
  });

  it('toggles and remembers the choice', () => {
    mockSystem(false);
    const { result } = renderHook(() => useTheme());
    expect(result.current.theme).toBe('light');
    act(() => result.current.toggle());
    expect(result.current.theme).toBe('dark');
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(localStorage.getItem('modelryx-new-theme')).toBe('dark');
  });
});
