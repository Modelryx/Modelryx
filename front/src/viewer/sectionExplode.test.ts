import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { explodeOffsets, explodePaths } from './explode';
import { sectionCap, sectionSegments } from './section';
import type { ModelryxBomItem } from './types';

const area = (geometry?: THREE.BufferGeometry) => {
  if (!geometry) return 0;
  const position = geometry.getAttribute('position');
  const index = geometry.index!;
  const corner = (i: number) => new THREE.Vector3().fromBufferAttribute(position, index.getX(i));
  let total = 0;
  for (let i = 0; i < index.count; i += 3)
    total += new THREE.Triangle(corner(i), corner(i + 1), corner(i + 2)).getArea();
  return total;
};
const cut = (meshes: THREE.Mesh[], plane: THREE.Plane) => {
  const segments: number[] = [];
  meshes.forEach((mesh) => {
    mesh.updateMatrixWorld(true);
    sectionSegments(mesh, plane, segments);
  });
  return sectionCap(segments, plane);
};
const box = (size: number, x = 0) => {
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(size, size, size));
  mesh.position.x = x;
  return mesh;
};
const plane = (axis: 'x' | 'y' | 'z', at: number) =>
  new THREE.Plane(new THREE.Vector3().setComponent('xyz'.indexOf(axis), -1), at);

describe('section', () => {
  it.each(['x', 'y', 'z'] as const)('fills a solid cut across %s', (axis) => {
    expect(area(cut([box(2)], plane(axis, 0.3)))).toBeCloseTo(4, 5);
  });

  it('fills a turned and scaled part at its place in the assembly', () => {
    const mesh = box(1);
    mesh.scale.set(2, 3, 1);
    mesh.rotation.z = Math.PI / 2;
    mesh.position.set(5, 0, 0);
    const cap = cut([mesh], plane('x', 5))!;
    expect(area(cap)).toBeCloseTo(2, 5);
    cap.computeBoundingBox();
    expect(cap.boundingBox!.min.x).toBeCloseTo(5, 5);
    // The filled face looks at the side that was removed.
    expect(cap.getAttribute('normal').getX(0)).toBe(1);
  });

  it('keeps holes open and fills a separate solid inside one', () => {
    const inside = (size: number) => {
      const mesh = box(size);
      mesh.geometry.scale(-1, 1, 1);
      return mesh;
    };
    expect(area(cut([box(4), inside(2)], plane('z', 0)))).toBeCloseTo(12, 4);
    expect(area(cut([box(4), inside(2), box(1)], plane('z', 0)))).toBeCloseTo(13, 4);
  });

  it('fills solids that touch each other', () => {
    expect(area(cut([box(1), box(1, 1)], plane('z', 0.1)))).toBeCloseTo(2, 5);
  });

  it('cuts exactly through vertices and along a face', () => {
    const sphere = new THREE.Mesh(new THREE.SphereGeometry(1, 48, 24));
    expect(area(cut([sphere], plane('y', 0)))).toBeCloseTo(Math.PI, 1);
    expect([0, 1]).toContain(Math.round(area(cut([box(1)], plane('x', 0.5)))));
  });

  it('closes small cracks and leaves a missing wall unfilled', () => {
    const faces = (skip?: number, crack = 0) =>
      [
        [0, 0, 1],
        [0, 0, -1],
        [1, 0, 0],
        [-1, 0, 0],
        [0, 1, 0],
        [0, -1, 0],
      ].flatMap((direction, i) => {
        if (i === skip) return [];
        const mesh = new THREE.Mesh(new THREE.PlaneGeometry(2, 2));
        mesh.lookAt(new THREE.Vector3(...direction));
        mesh.position.set(...(direction as [number, number, number])).multiplyScalar(1 + crack);
        return [mesh];
      });
    expect(area(cut(faces(undefined, 0.0005), plane('z', 0.2)))).toBeCloseTo(4, 1);
    expect(area(cut(faces(2), plane('z', 0.2)))).toBe(0);
  });

  it('ignores a plane that misses the part', () => {
    expect(cut([box(1)], plane('x', 9))).toBeUndefined();
  });
});

const item = (
  occurrenceId: string,
  parentOccurrenceId?: string,
  nodeType: ModelryxBomItem['nodeType'] = 'part',
  renderOccurrenceId?: string
): ModelryxBomItem => ({
  occurrenceId,
  parentOccurrenceId,
  nodeType,
  renderOccurrenceId,
  partId: occurrenceId,
  name: occurrenceId,
});
const at = (x: number, y = 0, size = 1) =>
  new THREE.Box3().setFromCenterAndSize(
    new THREE.Vector3(x, y, 0),
    new THREE.Vector3(size, size, size)
  );

describe('explode', () => {
  it('keeps the bodies of a part together and follows render links', () => {
    const path = explodePaths([
      item('root', undefined, 'assembly'),
      item('sub', 'root', 'assembly'),
      item('part', 'sub'),
      item('pad', 'part', 'feature', 'body'),
      item('body', 'part', 'body'),
    ]);
    expect(path('body')).toEqual(['root', 'sub', 'part']);
    expect(path('part/2F4')).toEqual(['root', 'sub', 'part']);
    expect(path('unknown')).toEqual(['unknown']);
  });

  it('uses the whole structure when no level is marked as an assembly', () => {
    const path = explodePaths([item('root'), item('a', 'root'), item('b', 'a')]);
    expect(path('b')).toEqual(['root', 'a', 'b']);
  });

  it('does not loop on a structure that refers to itself', () => {
    expect(explodePaths([item('a', 'b'), item('b', 'a')])('a')).toHaveLength(2);
  });

  it('moves components outward and subassemblies as a group', () => {
    const [left, near, far] = explodeOffsets([
      { path: ['root', 'left'], box: at(-10) },
      { path: ['root', 'sub', 'near'], box: at(8) },
      { path: ['root', 'sub', 'far'], box: at(12) },
    ]);
    expect(left.x).toBeLessThan(0);
    expect(near.x).toBeGreaterThan(0);
    expect(far.x).toBeGreaterThan(near.x);
    expect(far.y).toBe(0);
  });

  it('gives two bodies of one part the same movement', () => {
    const [a, b] = explodeOffsets([
      { path: ['root', 'p'], box: at(-10) },
      { path: ['root', 'p'], box: at(-12, 3) },
      { path: ['root', 'q'], box: at(10) },
    ]);
    expect(a.length()).toBeGreaterThan(0);
    expect(b).toEqual(a);
  });

  it('separates parts that share one center', () => {
    const offsets = explodeOffsets([
      { path: ['root', 'housing'], box: at(0, 0, 4) },
      { path: ['root', 'bushing'], box: at(0, 0, 2) },
      { path: ['root', 'shaft'], box: at(0, 0, 1) },
    ]);
    expect(offsets[0].length()).toBe(0);
    expect(offsets[1].x * offsets[2].x).toBeLessThan(0);
    offsets.slice(1).forEach((offset) => expect(offset.length()).toBeGreaterThan(4));
  });

  it('does not move a single component', () => {
    const [only] = explodeOffsets([{ path: ['root', 'only'], box: at(3) }]);
    expect(only.length()).toBe(0);
  });
});
