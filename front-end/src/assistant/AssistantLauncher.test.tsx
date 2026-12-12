import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AssistantLauncher, AssistantPanel } from './AssistantPanel';
import { AssistantProvider } from './AssistantProvider';

function mockWidth(docked: boolean) {
  vi.stubGlobal(
    'matchMedia',
    vi.fn((query: string) => ({ matches: docked, media: query }) as MediaQueryList)
  );
}

function renderShell({ fullPage = false } = {}) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async () => new Response('{}', { status: 200 }))
  );
  return render(
    <MemoryRouter initialEntries={['/library']}>
      <AssistantProvider>
        <AssistantLauncher fullPage={fullPage} />
        {fullPage && <textarea id="assistant-question" aria-label="Full page question" />}
        <AssistantPanel hidden={fullPage} />
      </AssistantProvider>
    </MemoryRouter>
  );
}

const pane = () => screen.queryByRole('complementary', { name: 'Ask Modelryx' });

afterEach(() => {
  vi.unstubAllGlobals();
});

describe('Ask Modelryx launcher', () => {
  it('opens the pane from the top-bar box and keeps it open when selected again', async () => {
    renderShell();
    const launcher = screen.getByRole('button', { name: /Ask Modelryx/ });
    expect(launcher).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(launcher);
    expect(pane()).toBeInTheDocument();
    expect(launcher).toHaveAttribute('aria-expanded', 'true');
    fireEvent.click(launcher);
    expect(pane()).toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText('Ask Modelryx a question')).toHaveFocus());
  });

  it('opens with Ctrl+K and Cmd+K', () => {
    renderShell();
    fireEvent.keyDown(window, { key: 'k', ctrlKey: true });
    expect(pane()).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Close Ask Modelryx' }));
    expect(pane()).not.toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'K', metaKey: true });
    expect(pane()).toBeInTheDocument();
  });

  it('focuses the full-page question box on /ai instead of opening the pane', async () => {
    renderShell({ fullPage: true });
    fireEvent.click(screen.getByRole('button', { name: /Ask Modelryx/ }));
    expect(pane()).not.toBeInTheDocument();
    await waitFor(() => expect(screen.getByLabelText('Full page question')).toHaveFocus());
  });

  it('reopens a docked pane on the next visit, but not on a narrow screen', () => {
    mockWidth(true);
    const first = renderShell();
    fireEvent.click(screen.getByRole('button', { name: /Ask Modelryx/ }));
    first.unmount();
    const second = renderShell();
    expect(pane()).toBeInTheDocument();
    second.unmount();
    mockWidth(false);
    renderShell();
    expect(pane()).not.toBeInTheDocument();
  });
});
