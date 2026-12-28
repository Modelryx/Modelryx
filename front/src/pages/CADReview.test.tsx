import { render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { CADReviewPage } from './CADReview';

vi.mock('../drawing/DrawingViewer', () => ({
  DrawingViewer: ({ file, filename }: { file: Blob; filename: string }) => (
    <p>
      Viewer {filename} {file.size}
    </p>
  ),
}));

function renderReview(plan: object, result: object) {
  localStorage.setItem('modelryx-server', 'https://api.example');
  const urls: string[] = [];
  vi.stubGlobal(
    'URL',
    Object.assign(URL, { createObjectURL: () => 'blob:1', revokeObjectURL() {} })
  );
  vi.stubGlobal(
    'fetch',
    vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      urls.push(url);
      if (url.endsWith('/result/drawing'))
        return new Response('%PDF-', { headers: { 'Content-Type': 'application/pdf' } });
      return new Response(
        JSON.stringify({
          session: { id: 's1', revision_id: 'r1', status: 'READY_TO_REVIEW', source_sha256: 'a' },
          plan: { target_id: 'document', unit: null, ...plan },
          execution: { result: { validation: { passed: true }, ...result } },
        }),
        { headers: { 'Content-Type': 'application/json' } }
      );
    })
  );
  render(
    <MemoryRouter initialEntries={['/items/i1/revisions/r1/cad-sessions/s1']}>
      <Routes>
        <Route
          path="/items/:itemId/revisions/:revisionId/cad-sessions/:sessionId"
          element={<CADReviewPage />}
        />
      </Routes>
    </MemoryRouter>
  );
  return urls;
}

afterEach(() => vi.unstubAllGlobals());

describe('Review of a CAD result', () => {
  it('shows a new drawing before it is saved', async () => {
    const urls = renderReview(
      {
        operation: 'drawing.create',
        parameter: 'drawing',
        expected_value: {},
        new_value: { number: 'P-1' },
        preview: { summary: 'Make a drawing of P-1' },
      },
      {
        artifacts: { drawing_pdf: 'execution/drawing.pdf' },
        postconditions: { drawing: { status: 'created' } },
      }
    );
    expect(await screen.findByRole('heading', { name: 'Review drawing' })).toBeInTheDocument();
    expect(await screen.findByText('Viewer drawing.pdf 5')).toBeInTheDocument();
    expect(urls.some((url) => url.endsWith('/api/v1/cad-sessions/s1/result/drawing'))).toBe(true);
    expect(screen.getByText(/This is a draft/)).toBeInTheDocument();
    // The values of the title block are no change of the part.
    expect(screen.queryByText('Requested value')).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Save as new version/ })).toBeEnabled();
  });

  it('warns when an edit removed the drawing', async () => {
    const urls = renderReview(
      {
        operation: 'feature.parameter.set_value',
        parameter: 'length_mm',
        expected_value: 6,
        new_value: 8,
        unit: 'mm',
      },
      {
        artifacts: {},
        postconditions: { drawing: { status: 'removed', message: 'The drawing was removed: x' } },
      }
    );
    expect(await screen.findByRole('alert')).toHaveTextContent('The drawing was removed: x');
    expect(screen.getByText('Requested value')).toBeInTheDocument();
    await waitFor(() => expect(urls.length).toBeGreaterThan(0));
    expect(urls.some((url) => url.endsWith('/result/drawing'))).toBe(false);
  });
});
