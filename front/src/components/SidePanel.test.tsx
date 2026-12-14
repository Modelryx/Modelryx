import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { SidePanel } from './SidePanel';

describe('SidePanel', () => {
  it('shows its content and closes from the close button', async () => {
    const onClose = vi.fn();
    render(
      <SidePanel title="Edit revision" onClose={onClose}>
        <p>Editor</p>
      </SidePanel>
    );
    expect(screen.getByRole('dialog', { name: 'Edit revision' })).toBeInTheDocument();
    expect(screen.getByText('Editor')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Close Edit revision' }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('uses the wide variant when asked', () => {
    render(
      <SidePanel title="Compare revisions" onClose={() => undefined} wide>
        <p>Diff</p>
      </SidePanel>
    );
    expect(screen.getByRole('dialog', { name: 'Compare revisions' })).toHaveClass(
      'side-panel--wide'
    );
  });
});
