import { render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { SignIn } from './SignIn';

afterEach(() => {
  vi.unstubAllGlobals();
  localStorage.clear();
});

it.each([
  ['https://pdm.example', 'https://pdm.example'],
  ['https://192.168.1.20:8443', 'https://192.168.1.20:8443'],
  ['http://192.168.1.20:5173', 'http://192.168.1.20:8000'],
])('opened at %s, suggests the server %s', (page, server) => {
  vi.stubGlobal('location', new URL(page));
  render(<SignIn onSession={vi.fn()} />);
  expect(screen.getByLabelText('Server URL')).toHaveValue(server);
});

it('keeps the server that was used before', () => {
  localStorage.setItem('modelryx-server', 'https://api.example');
  vi.stubGlobal('location', new URL('https://pdm.example'));
  render(<SignIn onSession={vi.fn()} />);
  expect(screen.getByLabelText('Server URL')).toHaveValue('https://api.example');
});
