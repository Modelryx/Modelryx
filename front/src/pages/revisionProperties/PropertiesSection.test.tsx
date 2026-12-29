import { fireEvent, render, screen, within } from '@testing-library/react';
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
    schema_version: '2.0',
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

/** The examples of the contract, so that both change together. */
const examples = import.meta.glob<Record<string, Record<string, unknown>>>(
  '../../../../docs/architecture/partmetadata-v2/*.json',
  { eager: true, import: 'default' }
);
const example = (name: string) =>
  structuredClone(examples[`../../../../docs/architecture/partmetadata-v2/${name}.json`]);
const show = (metadata: Record<string, unknown>, item_type = 'PART') =>
  render(<PropertiesSection item={{ item_type } as unknown as Item} metadata={metadata} />);
const panel = (title: string) =>
  within(screen.getByRole('heading', { name: title }).closest('section')!);
const value = (title: string, label: string) =>
  panel(title).getByText(label).nextElementSibling?.textContent;

it('shows a part', () => {
  show(example('part'));
  expect(value('Identity', 'Model State')).toBe('Long');
  expect(value('Geometry', 'Volume')).toMatch(/^108.?000 mm³$/);
  expect(value('Physical', 'Material')).toBe('Aluminum 6061-T6');
  expect(value('Feature history', 'Extrude Feature')).toBe('1');
  expect(value('Metadata quality', 'Features')).toBe('Complete');
});

it('counts the parts of an assembly and shows what is missing', () => {
  show(example('assembly'), 'ASSEMBLY');
  expect(value('Assembly', 'Instances')).toBe('4');
  expect(value('Assembly', 'Unique components')).toBe('3');
  expect(value('Jig:1', 'Reference status')).toBe('missing');
  expect(value('Bolt:2', 'Part number')).toBe('B-1');
  expect(screen.getByText('1 issue affects extracted metadata.')).toBeInTheDocument();
});

it('shows a drawing, which has no geometry', () => {
  const drawing = example('drawing');
  const text = "Drawing title-block revision 'B' does not match Modelryx revision 'A'.";
  drawing.quality.warnings = [
    { code: 'TITLE_BLOCK_MISMATCH', section: 'drawings', text },
    { code: 'UNKNOWN_FIELD', text: 'The metadata field x is not known here and was ignored.' },
  ];
  show(drawing);
  expect(screen.queryByRole('heading', { name: 'Geometry' })).not.toBeInTheDocument();
  expect(value('Drawing', 'Sheets')).toBe('1');
  expect(value('Drawing', 'Annotations')).toBe('1');
  // Only the mismatch is a problem of the file.
  expect(screen.getByText('1 issue affects extracted metadata.')).toBeInTheDocument();

  const open = (label: string) =>
    fireEvent.click(within(panel('Drawing').getByText(label).parentElement!).getByRole('button'));
  open('Dimensions & tolerances');
  expect(screen.getByText('Ø 20 h7 0 / −0.021 mm')).toBeInTheDocument();
  open('Title blocks');
  expect(screen.getByText('Mismatch')).toBeInTheDocument();
  expect(screen.getByText(text)).toBeInTheDocument();
  expect(screen.getByText('A. Engineer')).toBeInTheDocument();
});
