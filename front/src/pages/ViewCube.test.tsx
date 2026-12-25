import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { expect, it, vi } from 'vitest';
import * as THREE from 'three';
import { ViewCube } from './ViewCube';
import { cubeFaces, cubeTransform } from './viewCubeModel';
import { viewDirection } from '../viewer/camera';
import type { ModelryxViewer, StandardView, UpAxis } from '../viewer';

const parse = (transform: string) =>
  new THREE.Matrix4().fromArray(transform.slice(9, -1).split(',').map(Number));

it.each(['y', 'z'] as UpAxis[])('matches the standard views with %s up', (up) => {
  const vertical = new THREE.Vector3(0, up === 'y' ? 1 : 0, up === 'z' ? 1 : 0);
  cubeFaces(up).forEach((face) => {
    const center = face.cells.find((cell) => cell.isFace)!;
    const direction = viewDirection(face.view as StandardView, up);
    expect(new THREE.Vector3(...center.direction).distanceTo(direction)).toBeCloseTo(0);

    // Seen from its own side, a face is flat to the page, readable and in front.
    const camera = new THREE.PerspectiveCamera();
    camera.up.copy(vertical);
    if (Math.abs(direction.dot(vertical)) > 0.9)
      camera.up.copy(viewDirection('front', up)).multiplyScalar(-direction.dot(vertical));
    camera.position.copy(direction);
    camera.lookAt(0, 0, 0);
    camera.updateMatrixWorld();
    const onPage = parse(cubeTransform(camera.matrixWorldInverse.toArray())).multiply(
      parse(face.transform)
    );
    const flat = new THREE.Matrix4().setPosition(0, 0, 32);
    onPage.toArray().forEach((value, i) => expect(value).toBeCloseTo(flat.elements[i], 4));
  });
});

it('names all 26 directions', () => {
  const cells = cubeFaces('z').flatMap((face) => face.cells);
  const labels = new Map(cells.map((cell) => [cell.label, cell.direction.join()]));
  expect(labels.size).toBe(26);
  expect(labels.get('Top front right')).toBe('1,-1,1');
  cells.forEach((cell) => expect(labels.get(cell.label)).toBe(cell.direction.join()));
});

it('turns with the camera and looks from the clicked side', async () => {
  let turn: (event: { rotation: number[] }) => void = () => undefined;
  const off = vi.fn();
  const viewer = {
    getViewRotation: () => new THREE.Matrix4().toArray(),
    setViewDirection: vi.fn(),
    on: (_: string, listener: typeof turn) => {
      turn = listener;
      return off;
    },
  };
  const { unmount } = render(<ViewCube viewer={viewer as unknown as ModelryxViewer} upAxis="z" />);
  const cube = screen.getByRole('group', { name: 'View cube' }).firstElementChild as HTMLElement;
  const before = cube.style.transform;
  act(() => turn({ rotation: new THREE.Matrix4().makeRotationZ(1).toArray() }));
  expect(cube.style.transform).not.toBe(before);
  await userEvent.click(screen.getByRole('button', { name: 'Front view' }));
  expect(viewer.setViewDirection).toHaveBeenCalledWith([0, -1, 0]);
  expect(screen.getAllByRole('button').filter((button) => button.tabIndex === 0)).toHaveLength(6);
  unmount();
  expect(off).toHaveBeenCalled();
});
