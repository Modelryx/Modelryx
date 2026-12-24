import { render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { api, type Item } from '../../api';
import { PropertiesSection } from './PropertiesSection';

vi.mock('../../api', async (original) => ({
  ...(await original<typeof import('../../api')>()),
  api: vi.fn(),
}));

it('says which CAD system processed the file', async () => {
  vi.mocked(api).mockResolvedValue([
    { id: 'solidedge', label: 'Solid Edge', aliases: [], hasWorker: true },
  ] as never);
  const metadata = (source: object) => ({
    schema_version: '1.0',
    identity: { name: 'Plate' },
    geometry: { bounding_box: { x_mm: 1, y_mm: 2, z_mm: 3 } },
    source,
  });
  const item = { item_number: 'PLATE-1' } as unknown as Item;
  const { rerender } = render(
    <PropertiesSection
      item={item}
      metadata={metadata({ system: 'solidedge', system_version: '2026', worker: 'w' })}
    />
  );
  expect(await screen.findByText('Solid Edge 2026')).toBeInTheDocument();
  expect(screen.getByText('Processed by')).toBeInTheDocument();
  // A neutral file has no CAD version.
  rerender(<PropertiesSection item={item} metadata={metadata({ system: 'step', worker: 'w' })} />);
  expect(screen.queryByText('Processed by')).not.toBeInTheDocument();
});
