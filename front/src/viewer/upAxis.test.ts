import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { cubeFaces } from '../pages/viewCubeModel';
import { viewDirection } from './camera';
import type { UpAxis } from './types';
import { axisOf, turnUp, upAxisName } from './upAxis';

const all: UpAxis[] = ['x', '-x', 'y', '-y', 'z', '-z'];
const vectorOf = (up: UpAxis) => {
  const vector = new THREE.Vector3();
  vector[axisOf(up)] = up.length > 1 ? -1 : 1;
  return vector;
};

describe('what is up', () => {
  it.each(all)('turns the model for %s without mirroring it', (up) => {
    const [x, y, z] = (
      [
        [1, 0, 0],
        [0, 1, 0],
        [0, 0, 1],
      ] as const
    ).map(([a, b, c]) => new THREE.Vector3(...turnUp([a, b, c], up)));
    expect(y.distanceTo(vectorOf(up))).toBe(0);
    expect(x.clone().cross(y).distanceTo(z)).toBe(0);
  });

  it.each(all)('looks at the top from above for %s', (up) => {
    expect(viewDirection('top', up).distanceTo(vectorOf(up))).toBeCloseTo(0);
    expect(Math.abs(viewDirection('front', up).dot(vectorOf(up)))).toBeCloseTo(0);
    const top = cubeFaces(up).find(({ view }) => view === 'top')!;
    const middle = top.cells.find(({ isFace }) => isFace)!;
    expect(new THREE.Vector3(...middle.direction).distanceTo(vectorOf(up))).toBe(0);
  });

  it('keeps the usual directions, and has a name for the others', () => {
    expect(turnUp([1, 2, 3], 'y')).toEqual([1, 2, 3]);
    expect(turnUp([1, 2, 3], 'z')).toEqual([1, -3, 2]);
    expect([upAxisName('z'), upAxisName('-y')]).toEqual(['Z axis up', '−Y axis up']);
  });
});
