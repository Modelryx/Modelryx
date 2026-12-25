import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import { ModelViewTools, useViewTools } from './ModelViewTools';
import type { ModelryxViewer } from '../viewer';

const viewer = {
  setSection: vi.fn(),
  setExplosion: vi.fn(),
  getSectionCoordinate: () => 12.34,
  sectionFacesAway: (axis: string) => axis === 'y',
};
function Harness() {
  const open = viewer as unknown as ModelryxViewer;
  const tools = useViewTools(() => open);
  return (
    <>
      <button onClick={tools.toggleSection}>Section</button>
      <button onClick={tools.toggleExplosion}>Explode</button>
      <ModelViewTools viewer={open} tools={tools} />
    </>
  );
}

it('cuts, moves, flips and closes the section', async () => {
  const user = userEvent.setup();
  render(<Harness />);
  expect(screen.queryByRole('group')).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Section' }));
  expect(viewer.setSection).toHaveBeenLastCalledWith({ axis: 'x', position: 0.5, flipped: false });
  expect(screen.getByText('12.3 mm')).toBeInTheDocument();
  await user.click(screen.getByRole('button', { name: 'Cut across Y' }));
  fireEvent.change(screen.getByRole('slider', { name: 'Section position' }), {
    target: { value: '250' },
  });
  expect(viewer.setSection).toHaveBeenLastCalledWith({ axis: 'y', position: 0.25, flipped: true });
  await user.click(screen.getByRole('button', { name: 'Flip section' }));
  expect(viewer.setSection).toHaveBeenLastCalledWith({ axis: 'y', position: 0.25, flipped: false });
  await user.click(screen.getByRole('button', { name: 'Close section view' }));
  expect(viewer.setSection).toHaveBeenLastCalledWith(undefined);
  expect(screen.queryByRole('group')).toBeNull();
});

it('explodes, warns about measurements and assembles again', async () => {
  const user = userEvent.setup();
  render(<Harness />);
  await user.click(screen.getByRole('button', { name: 'Explode' }));
  expect(viewer.setExplosion).toHaveBeenLastCalledWith(0.5);
  expect(screen.getByText(/Measurements between components/)).toBeInTheDocument();
  fireEvent.change(screen.getByRole('slider', { name: 'Explode distance' }), {
    target: { value: '0' },
  });
  expect(screen.queryByText(/Measurements between components/)).toBeNull();
  await user.click(screen.getByRole('button', { name: 'Close exploded view' }));
  expect(viewer.setExplosion).toHaveBeenLastCalledWith(0);
});
