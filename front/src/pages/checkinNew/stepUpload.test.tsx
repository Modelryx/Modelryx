import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CheckinWorkflow } from './CheckinWorkflow';
import { isStepFilename, STEP_FILE_ACCEPT } from './model';

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

function renderNewItem(query = '') {
  const requests = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input);
    if (url.includes('/workers/preflight')) {
      return Response.json({ available: true, compatible: true, status: 'READY', message: '' });
    }
    if (url.endsWith('/staging') && init?.method === 'POST') {
      const body = JSON.parse(String(init.body));
      return Response.json({
        id: 'stage',
        snapshot_version: 1,
        files: body.files.map((file: { logical_path: string }, index: number) => ({
          id: `file-${index}`,
          logical_path: file.logical_path,
          state: 'PENDING',
          duplicates: [],
        })),
      });
    }
    return Response.json([]);
  });
  vi.stubGlobal('fetch', requests);
  render(
    <MemoryRouter initialEntries={[`/${query}`]}>
      <CheckinWorkflow />
    </MemoryRouter>
  );
  return requests;
}

describe('STEP upload from the browser', () => {
  it('recognises .step and .stp files only', () => {
    expect(STEP_FILE_ACCEPT).toBe('.step,.stp');
    expect(isStepFilename('bracket.STEP')).toBe(true);
    expect(isStepFilename('bracket.stp')).toBe(true);
    expect(isStepFilename('bracket.ipt')).toBe(false);
    expect(isStepFilename('step')).toBe(false);
  });

  it('offers an Upload STEP File button that opens a STEP-only picker', async () => {
    const user = userEvent.setup();
    renderNewItem();
    const button = await screen.findByRole('button', { name: 'Upload STEP File' });
    const input = screen.getByTestId('step-file-input') as HTMLInputElement;
    expect(input.accept).toBe('.step,.stp');
    const click = vi.spyOn(input, 'click');
    await user.click(button);
    expect(click).toHaveBeenCalled();
  });

  it('stages a selected STEP file without the Local CAD Agent', async () => {
    const requests = renderNewItem();
    const input = (await screen.findByTestId('step-file-input')) as HTMLInputElement;
    const file = new File(['ISO-10303-21;'], 'bracket.step', { type: 'model/step' });
    fireEvent.change(input, { target: { files: [file] } });

    await waitFor(() =>
      expect(
        requests.mock.calls.some(
          ([url, init]) => String(url).endsWith('/staging') && init?.method === 'POST'
        )
      ).toBe(true)
    );
    const urls = requests.mock.calls.map(([url]) => String(url));
    expect(urls.some((url) => url.includes('/workers/preflight?worker_type=STEP'))).toBe(true);
    expect(urls.some((url) => url.includes('127.0.0.1:47832'))).toBe(false);
    const staging = requests.mock.calls.find(
      ([url, init]) => String(url).endsWith('/staging') && init?.method === 'POST'
    );
    expect(JSON.parse(String(staging?.[1]?.body)).files).toEqual([
      expect.objectContaining({ logical_path: 'bracket.step', filename: 'bracket.step' }),
    ]);
    expect(await screen.findByText('bracket.step')).toBeInTheDocument();
  });

  it('stages the first file of an item without a revision for that item', async () => {
    const requests = renderNewItem('?itemId=i1&revisionId=&itemNumber=SCR-1&itemName=Screw');
    const input = (await screen.findByTestId('step-file-input')) as HTMLInputElement;
    fireEvent.change(input, { target: { files: [new File(['ISO-10303-21;'], 'screw.step')] } });
    const staging = await waitFor(() => {
      const call = requests.mock.calls.find(
        ([url, init]) => String(url).endsWith('/staging') && init?.method === 'POST'
      );
      expect(call).toBeDefined();
      return JSON.parse(String(call?.[1]?.body));
    });
    expect(staging).toMatchObject({
      operation: 'CREATE_REVISION',
      item_id: 'i1',
      base_revision_id: null,
    });
  });

  it('rejects a file that is not STEP', async () => {
    const requests = renderNewItem();
    const input = (await screen.findByTestId('step-file-input')) as HTMLInputElement;
    const file = new File(['x'], 'bracket.ipt');
    fireEvent.change(input, { target: { files: [file] } });
    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Select a STEP file (.step or .stp).'
    );
    expect(
      requests.mock.calls.some(
        ([url, init]) => String(url).endsWith('/staging') && init?.method === 'POST'
      )
    ).toBe(false);
  });
});
