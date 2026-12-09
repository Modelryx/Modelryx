import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { ActionDialog } from './ActionDialog';
import { Button } from './Button';

describe('ActionDialog', () => {
  it('opens as a modal and returns focus when it closes', () => {
    const opener = document.createElement('button');
    document.body.appendChild(opener);
    opener.focus();
    const { unmount } = render(
      <ActionDialog title="Release revision" onClose={vi.fn()}>
        <p>Release A?</p>
      </ActionDialog>
    );
    const dialog = screen.getByRole('dialog', { name: 'Release revision' });
    expect(dialog).toHaveAttribute('open');
    expect(screen.getByRole('heading', { name: 'Release revision' })).toBeInTheDocument();
    unmount();
    expect(opener).toHaveFocus();
    opener.remove();
  });

  it('calls onClose instead of closing itself on Escape', () => {
    const onClose = vi.fn();
    render(
      <ActionDialog title="Delete" onClose={onClose}>
        body
      </ActionDialog>
    );
    const dialog = screen.getByRole('dialog', { name: 'Delete' });
    const cancel = new Event('cancel', { cancelable: true });
    fireEvent(dialog, cancel);
    expect(onClose).toHaveBeenCalledOnce();
    expect(cancel.defaultPrevented).toBe(true);
  });
});

describe('Button', () => {
  it('defaults to a primary non-submit button', () => {
    render(<Button>Save</Button>);
    const button = screen.getByRole('button', { name: 'Save' });
    expect(button).toHaveAttribute('type', 'button');
    expect(button).toHaveClass('button', 'button--primary');
  });

  it('applies the variant and extra classes', () => {
    render(
      <Button variant="danger" className="wide" type="submit">
        Delete
      </Button>
    );
    const button = screen.getByRole('button', { name: 'Delete' });
    expect(button).toHaveAttribute('type', 'submit');
    expect(button).toHaveClass('button--danger', 'wide');
  });
});
