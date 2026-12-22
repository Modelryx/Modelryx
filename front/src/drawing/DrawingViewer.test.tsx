import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { DrawingViewer } from './DrawingViewer';
import type { DrawingView, DrawingViewState } from './types';

// PDF.js needs a real canvas, so these tests cover the controls against a stand-in engine.
const openDrawing = vi.hoisted(() => vi.fn());
vi.mock('./pdfEngine', () => ({ openDrawing }));

const file = new Blob(['%PDF-1.7'], { type: 'application/pdf' });
const initial: DrawingViewState = { page: 1, pageCount: 3, zoom: 0.5, fit: 'page', search: null };

let view: { [Key in keyof DrawingView]: ReturnType<typeof vi.fn> };
let change: (state: DrawingViewState) => void;
let signal: AbortSignal;

beforeEach(() => {
  view = {
    goToPage: vi.fn(),
    zoomIn: vi.fn(),
    zoomOut: vi.fn(),
    fit: vi.fn(),
    rotate: vi.fn(),
    setTool: vi.fn(),
    search: vi.fn(),
  };
  openDrawing.mockReset();
  openDrawing.mockImplementation(
    async (
      _container: HTMLElement,
      _file: Blob,
      onChange: typeof change,
      abortSignal: AbortSignal
    ) => {
      change = onChange;
      signal = abortSignal;
      onChange(initial);
      return view;
    }
  );
});

async function show() {
  const result = render(<DrawingViewer file={file} url="blob:drawing" filename="drawing.pdf" />);
  await waitFor(() => expect(screen.getByRole('button', { name: 'Zoom in' })).toBeEnabled());
  return result;
}

describe('DrawingViewer', () => {
  it('opens the file and shows its page and zoom', async () => {
    await show();
    expect(openDrawing.mock.calls[0][1]).toBe(file);
    expect(screen.getByText('of 3')).toBeInTheDocument();
    expect(screen.getByText('50%')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Fit page' })).toHaveAttribute(
      'aria-pressed',
      'true'
    );
    expect(screen.getByRole('button', { name: 'Previous page' })).toBeDisabled();
  });

  it('moves between pages and ignores an invalid page number', async () => {
    await show();
    await userEvent.click(screen.getByRole('button', { name: 'Next page' }));
    expect(view.goToPage).toHaveBeenLastCalledWith(2);
    const input = screen.getByRole('textbox', { name: 'Page number' });
    await userEvent.clear(input);
    await userEvent.type(input, '3{Enter}');
    expect(view.goToPage).toHaveBeenLastCalledWith(3);
    act(() => change({ ...initial, page: 3 }));
    expect(input).toHaveValue('3');
    expect(screen.getByRole('button', { name: 'Next page' })).toBeDisabled();
    view.goToPage.mockClear();
    await userEvent.clear(input);
    await userEvent.type(input, 'x{Enter}');
    expect(view.goToPage).not.toHaveBeenCalled();
    expect(input).toHaveValue('3');
  });

  it('zooms with the keyboard and switches tools', async () => {
    await show();
    screen.getByRole('region', { name: 'Drawing drawing.pdf' }).focus();
    await userEvent.keyboard('+-0');
    expect(view.zoomIn).toHaveBeenCalledOnce();
    expect(view.zoomOut).toHaveBeenCalledOnce();
    expect(view.fit).toHaveBeenCalledWith('page');
    await userEvent.click(screen.getByRole('button', { name: 'Select text' }));
    expect(view.setTool).toHaveBeenLastCalledWith('select');
  });

  it('searches text and reports when there are no matches', async () => {
    await show();
    await userEvent.type(screen.getByRole('searchbox'), 'M8');
    await waitFor(() => expect(view.search).toHaveBeenLastCalledWith('M8'));
    act(() => change({ ...initial, search: { current: 1, total: 4, pending: false } }));
    expect(screen.getByText('1 of 4')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Next match' }));
    expect(view.search).toHaveBeenLastCalledWith('M8', 'next');
    act(() => change({ ...initial, search: { current: 0, total: 0, pending: false } }));
    expect(screen.getByText('No matches')).toBeInTheDocument();
  });

  it('explains a file it cannot open, keeps the original available and can retry', async () => {
    openDrawing.mockRejectedValueOnce(
      Object.assign(new Error('No password given'), { name: 'PasswordException' })
    );
    render(<DrawingViewer file={file} url="blob:drawing" filename="drawing.pdf" />);
    expect(await screen.findByRole('alert')).toHaveTextContent('protected by a password');
    expect(screen.getByRole('link', { name: 'Download PDF' })).toHaveAttribute(
      'download',
      'drawing.pdf'
    );
    expect(screen.getByRole('link', { name: 'Open original to print' })).toHaveAttribute(
      'href',
      'blob:drawing'
    );
    await userEvent.click(screen.getByRole('button', { name: 'Retry' }));
    await waitFor(() => expect(screen.getByRole('button', { name: 'Zoom in' })).toBeEnabled());
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('releases the document when it is closed', async () => {
    const { unmount } = await show();
    expect(signal.aborted).toBe(false);
    unmount();
    expect(signal.aborted).toBe(true);
  });
});
