import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { api } from '../../workflow-api';
import type { StagingResult } from './model';
import { NativeBomReview } from './NativeBomReview';

vi.mock('../../workflow-api', async (original) => ({
  ...(await original<typeof import('../../workflow-api')>()),
  api: vi.fn(),
}));

const [example] = Object.values(
  import.meta.glob<{
    assembly: { components: { parent_id?: string; transform?: number[] }[] };
  }>('../../../../docs/architecture/partmetadata-v2/assembly.json', {
    eager: true,
    import: 'default',
  })
);

it('stages a component of the CAD file with its placement', async () => {
  const metadata = structuredClone(example);
  metadata.assembly.components[1].parent_id = '1';
  vi.mocked(api).mockImplementation(async (path) => {
    if (path.endsWith('/metadata')) return { current: { metadata } };
    if (path.startsWith('/items'))
      return {
        items: [
          {
            id: 'item',
            item_number: 'B-1',
            name: 'Bolt',
            item_type: 'PART',
            current_revision_id: 'bolt-a',
            current_revision_code: 'A',
          },
        ],
      };
    return {};
  });
  const staging = {
    id: 'stage',
    base_revision_id: 'revision',
    snapshot_version: 1,
    proposal: { item: { item_type: 'ASSEMBLY' }, bom: [] },
  } as unknown as StagingResult;
  render(<NativeBomReview staging={staging} disabled={false} onUpdate={vi.fn()} />);

  // A nested component is resolved in its own subassembly.
  expect(await screen.findByText('Bolt:2')).toBeInTheDocument();
  expect(screen.queryByText('Bolt:1')).not.toBeInTheDocument();
  expect(screen.getByText('Jig:1').parentElement).toHaveTextContent('Placement unavailable');

  fireEvent.click(screen.getAllByRole('button', { name: 'Resolve' })[1]);
  expect(screen.getByLabelText('Item number')).toHaveValue('B-1');
  fireEvent.click(screen.getByRole('button', { name: 'Find Items' }));
  fireEvent.click(await screen.findByRole('button', { name: /^Use B-1/ }));
  await vi.waitFor(() =>
    expect(api).toHaveBeenLastCalledWith(
      '/staging/stage/proposal',
      'PUT',
      expect.objectContaining({
        bom: [
          expect.objectContaining({
            child_revision_id: 'bolt-a',
            instance_name: '3',
            quantity: 1,
            source_reference: 'parts/bolt.par',
            transform: metadata.assembly.components[2].transform,
          }),
        ],
      })
    )
  );
});
