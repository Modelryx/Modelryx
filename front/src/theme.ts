import { useCallback, useEffect, useState } from 'react';

/** Stored choice; absent means "follow the system setting". */
const THEME_KEY = 'modelryx-new-theme';
export type Theme = 'light' | 'dark';

function storedTheme(): Theme | null {
  const value = localStorage.getItem(THEME_KEY);
  return value === 'light' || value === 'dark' ? value : null;
}

function systemTheme(): Theme {
  return typeof window.matchMedia === 'function' &&
    window.matchMedia('(prefers-color-scheme: dark)').matches
    ? 'dark'
    : 'light';
}

/** Put the theme on <html> so every screen, sign-in included, uses the same tokens. */
export function applyTheme(theme: Theme = storedTheme() ?? systemTheme()) {
  document.documentElement.dataset.theme = theme;
}

/** The active theme and a toggle that remembers the user's choice. */
export function useTheme() {
  const [theme, setTheme] = useState<Theme>(() => storedTheme() ?? systemTheme());
  useEffect(() => applyTheme(theme), [theme]);
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    const query = window.matchMedia('(prefers-color-scheme: dark)');
    const follow = () => {
      if (!storedTheme()) setTheme(query.matches ? 'dark' : 'light');
    };
    query.addEventListener('change', follow);
    return () => query.removeEventListener('change', follow);
  }, []);
  const toggle = useCallback(() => {
    setTheme((current) => {
      const next = current === 'dark' ? 'light' : 'dark';
      localStorage.setItem(THEME_KEY, next);
      return next;
    });
  }, []);
  return { theme, toggle };
}
