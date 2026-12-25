import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { RevisionThumbnail } from './RevisionThumbnail';

const mocks = vi.hoisted(() => ({
  api: vi.fn(),
  fetchPreviewBlob: vi.fn(),
  renderFirstPage: vi.fn(),
}));
vi.mock('../api', () => ({ api: mocks.api, fetchPreviewBlob: mocks.fetchPreviewBlob }));
// PDF.js needs a real canvas.
vi.mock('../drawing/pdfEngine', () => ({ renderFirstPage: mocks.renderFirstPage }));

const pdf = new Blob(['%PDF-1.7'], { type: 'application/pdf' });
const png = new Blob(['png'], { type: 'image/png' });
const drawing = (id: string, media_type = 'application/pdf', state = 'READY') => ({
  id,
  kind: '2D',
  media_type,
  state,
  preview_url: state === 'READY' ? `/revisions/r1/preview/drawings/${id}` : null,
});

function show(snapshotId?: string) {
  render(
    <MemoryRouter>
      <RevisionThumbnail
        revisionId="r1"
        itemNumber="P-1"
        revisionCode="A"
        previewPath="/preview"
        snapshotId={snapshotId}
      />
    </MemoryRouter>
  );
}

beforeEach(() => {
  Object.values(mocks).forEach((mock) => mock.mockReset());
  URL.createObjectURL = vi.fn(() => 'blob:image');
  URL.revokeObjectURL = vi.fn();
  mocks.fetchPreviewBlob.mockImplementation(async (path: string) => {
    if (path.includes('/thumbnail')) throw new Error('Revision thumbnail is unavailable');
    return path.endsWith('image') ? png : pdf;
  });
  mocks.renderFirstPage.mockResolvedValue(png);
});

describe('RevisionThumbnail', () => {
  it('shows the 3D model when there is one', async () => {
    mocks.fetchPreviewBlob.mockResolvedValue(png);
    show();
    expect(await screen.findByAltText('P-1 revision A model thumbnail')).toBeInTheDocument();
    expect(screen.getByText('Current 3D representation')).toBeInTheDocument();
    expect(mocks.api).not.toHaveBeenCalled();
  });

  it('shows the first ready drawing of a 2D part', async () => {
    mocks.api.mockResolvedValue([
      drawing('failed', 'application/pdf', 'FAILED'),
      drawing('first'),
      drawing('second'),
    ]);
    show();
    expect(await screen.findByAltText('P-1 revision A drawing thumbnail')).toBeInTheDocument();
    expect(screen.getByText('Current drawing')).toBeInTheDocument();
    expect(mocks.fetchPreviewBlob.mock.lastCall?.[0]).toBe('/revisions/r1/preview/drawings/first');
    expect(mocks.renderFirstPage.mock.calls[0][0]).toBe(pdf);
  });

  it('uses the drawing of the selected version', async () => {
    mocks.api.mockResolvedValue([drawing('first')]);
    show('s1');
    expect(await screen.findByText("Selected version's drawing")).toBeInTheDocument();
    expect(mocks.api).toHaveBeenCalledWith('/revisions/r1/preview/representations?snapshot_id=s1');
  });

  it('shows a picture of a drawing as it is', async () => {
    mocks.api.mockResolvedValue([drawing('image', 'image/png')]);
    show();
    expect(await screen.findByText('Current drawing')).toBeInTheDocument();
    expect(mocks.renderFirstPage).not.toHaveBeenCalled();
  });

  it.each([
    ['nothing is ready', []],
    ['a 3D model has no picture', [{ ...drawing('model'), kind: '3D' }, drawing('first')]],
  ])('explains the missing image when %s', async (_case, representations) => {
    mocks.api.mockResolvedValue(representations);
    show();
    expect(
      await screen.findByText('An image appears after processing completes.')
    ).toBeInTheDocument();
  });

  it.each([
    [
      'the 3D model was not made',
      {
        diagnostics_json: {
          warnings: ['Other.', "Preferred output 'glb' was not produced because X."],
        },
      },
      'The 3D model was not produced because X.',
    ],
    ['no reason was given', { diagnostics_json: null }, 'Processing completed without an image.'],
    [
      'processing failed',
      { state: 'FAILED', error_detail: 'No license' },
      'Processing failed: No license',
    ],
    ['processing runs', { state: 'RUNNING' }, 'An image appears after processing completes.'],
  ])('gives the reason when %s', async (_case, job, text) => {
    const base = { type: 'EXTERNAL_CAD_TO_MODELRYX', state: 'SUCCEEDED', snapshot_id: 's1' };
    const other = { ...base, state: 'FAILED', error_detail: 'Other job' };
    mocks.api.mockImplementation(async (path: string) =>
      path.endsWith('/processing-jobs')
        ? [
            { ...other, type: 'ASSEMBLY_SOURCE_BUNDLE' },
            { ...other, snapshot_id: 's2' },
            { ...base, ...job },
          ]
        : []
    );
    show('s1');
    expect(await screen.findByText(text)).toBeInTheDocument();
  });

  it('offers a retry when the drawing cannot be drawn', async () => {
    mocks.api.mockResolvedValue([drawing('first')]);
    mocks.renderFirstPage.mockRejectedValue(new Error('damaged'));
    show();
    expect(await screen.findByRole('button', { name: 'Retry' })).toBeInTheDocument();
  });
});
