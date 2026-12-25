import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it, vi } from 'vitest';
import { ModelToolbar } from './ModelToolbar';
import type { ModelryxViewer } from '../viewer';

it('starts the chosen measuring tool', () => {
  const viewer = {
    canExplode: () => false,
    startEdgeMeasurement: vi.fn(),
    startDiameterMeasurement: vi.fn(),
  };
  const nothing = () => undefined;
  render(
    <ModelToolbar
      viewer={viewer as unknown as ModelryxViewer}
      selected={[]}
      refresh={nothing}
      changeMode={nothing}
      mode="shaded"
      projection="perspective"
      changeProjection={nothing}
      upAxis="z"
      changeUpAxis={nothing}
      tools={{ toggleSection: nothing, toggleExplosion: nothing } as never}
      structure
      details
      toggleStructure={nothing}
      toggleDetails={nothing}
    />
  );
  const tools = screen.getByRole('combobox', { name: 'Measurement tool' });
  fireEvent.change(tools, { target: { value: 'diameter' } });
  expect(viewer.startDiameterMeasurement).toHaveBeenCalledOnce();
  expect(viewer.startEdgeMeasurement).not.toHaveBeenCalled();
});
