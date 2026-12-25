import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { correctStepUnits } from './legacyUnits';
import {
  compareParts,
  NearSurface,
  withMarkedTriangles,
  type ComparedPart,
  type PartDifference,
} from './partComparison';

const mm = (value: number) => value / 1000;
const part = (
  id: string,
  geometry: THREE.BufferGeometry,
  at: [number, number, number] = [0, 0, 0],
  partId = id
): ComparedPart => {
  const mesh = new THREE.Mesh(geometry);
  mesh.position.set(...(at.map(mm) as [number, number, number]));
  mesh.updateMatrixWorld(true);
  return { id, name: partId, partId, meshes: [mesh] };
};
const box = (x: number, y = x, z = x) => new THREE.BoxGeometry(mm(x), mm(y), mm(z));
const cylinder = (r: number, h: number, sides = 48) =>
  new THREE.CylinderGeometry(mm(r), mm(r), mm(h), sides);
const summary = (differences: PartDifference[]) =>
  differences
    .map(({ status, before, after }) => `${status}: ${before?.id ?? '-'} > ${after?.id ?? '-'}`)
    .sort();

/** A plate with an optional square hole through it, triangulated like a CAD face. */
const plate = (hole: number, thickness = 8) => {
  const shape = new THREE.Shape(
    [
      [-30, -15],
      [30, -15],
      [30, 15],
      [-30, 15],
    ].map(([x, y]) => new THREE.Vector2(mm(x), mm(y)))
  );
  if (hole)
    shape.holes.push(
      new THREE.Path(
        [
          [-1, -1],
          [-1, 1],
          [1, 1],
          [1, -1],
        ].map(([x, y]) => new THREE.Vector2(mm(10 + (x * hole) / 2), mm((y * hole) / 2)))
      )
    );
  return new THREE.ExtrudeGeometry(shape, { depth: mm(thickness), bevelEnabled: false });
};
const count = (areas: boolean[][]) => areas.flat().filter(Boolean).length;

describe('compareParts', () => {
  it('finds parts that are the same, moved, added and removed', () => {
    const before = [
      part('a', box(10)),
      part('b', box(5), [20, 0, 0]),
      part('c', box(7), [40, 0, 0]),
    ];
    const after = [
      part('a', box(10)),
      part('b', box(5), [20, 3, 0]),
      part('d', box(3), [60, 0, 0]),
    ];
    expect(summary(compareParts(before, after))).toEqual([
      'added: - > d',
      'moved: b > b',
      'removed: c > -',
      'unchanged: a > a',
    ]);
  });

  it('is not confused when parts are numbered anew', () => {
    // As in STEP assemblies: inserting a washer moves the numbers of all later parts.
    const bolt = (id: string, x: number) => part(id, cylinder(3, 20), [x, 0, 0], 'Bolt');
    const before = [bolt('1', 0), bolt('2', 20), bolt('3', 40), part('4', box(9), [0, 50, 0])];
    const after = [
      bolt('1', 0),
      part('2', cylinder(6, 1), [0, 12, 0], 'Washer'),
      bolt('3', 20),
      bolt('4', 40),
      part('5', box(9), [0, 50, 0]),
    ];
    expect(summary(compareParts(before, after))).toEqual([
      'added: - > 2',
      'unchanged: 1 > 1',
      'unchanged: 2 > 3',
      'unchanged: 3 > 4',
      'unchanged: 4 > 5',
    ]);
    // One of several equal parts is gone.
    expect(summary(compareParts(before.slice(0, 3), [bolt('1', 0), bolt('2', 40)]))).toEqual([
      'removed: 2 > -',
      'unchanged: 1 > 1',
      'unchanged: 3 > 2',
    ]);
  });

  it('recognizes a turned part and one whose shape was moved instead of its placement', () => {
    const turned = part('a', box(10, 4, 4));
    turned.meshes[0].rotation.z = 0.5;
    turned.meshes[0].updateMatrixWorld(true);
    expect(compareParts([part('a', box(10, 4, 4))], [turned])[0].status).toBe('moved');
    const shifted = box(10, 4, 4).translate(mm(2), 0, 0);
    expect(compareParts([part('a', box(10, 4, 4))], [part('a', shifted)])[0].status).toBe('moved');
  });

  it('marks only the walls of a new hole', () => {
    const [added] = compareParts([part('p', plate(0))], [part('p', plate(6))]);
    expect(added.status).toBe('changed');
    expect(count(added.areas!.after)).toBe(8);
    expect(added.areas!.after[0]).toHaveLength(plate(6).getAttribute('position').count / 3);
    // The other way round, the walls are what disappeared.
    const [closed] = compareParts([part('p', plate(6))], [part('p', plate(0))]);
    expect(count(closed.areas!.before)).toBe(8);
    expect(count(closed.areas!.after)).toBe(0);
  });

  it('finds a small change of size, with both the old and the new surface', () => {
    const [thicker] = compareParts([part('p', plate(6))], [part('p', plate(6, 8.5))]);
    expect(thicker.status).toBe('changed');
    expect(count(thicker.areas!.after)).toBeGreaterThan(0);
  });

  it('does not report another preview detail as a change', () => {
    const [same] = compareParts(
      [part('pin', cylinder(8, 30, 20))],
      [part('pin', cylinder(8, 30, 48))]
    );
    expect(same.status).toBe('similar');
    expect(same.within).toBeCloseTo(0.0005, 6);
    const [larger] = compareParts(
      [part('pin', cylinder(8, 30, 20))],
      [part('pin', cylinder(9, 30, 48))]
    );
    expect(larger.status).toBe('changed');
  });

  it('compares a part made of several meshes as one', () => {
    const several = (ids: number[]) => ({
      ...part('a', box(1)),
      meshes: ids.flatMap((x) => part('a', box(4), [x, 0, 0]).meshes),
    });
    expect(compareParts([several([0, 10])], [several([0, 10])])[0].status).toBe('unchanged');
    expect(compareParts([several([0, 10])], [several([0, 14])])[0].status).toBe('changed');
  });

  it('allows for rounding far from the origin', () => {
    const at = (x: number) => box(10).translate(x, x, 0);
    const [same] = compareParts([part('a', at(150))], [part('a', at(150.00001))]);
    expect(same.status).toBe('unchanged');
  });

  it('handles empty models', () => {
    expect(compareParts([], [])).toEqual([]);
    expect(compareParts([], [part('a', box(1))])[0].status).toBe('added');
  });
});

it('answers like a check of every triangle', () => {
  const geometry = new THREE.TorusKnotGeometry(1, 0.3, 90, 10).toNonIndexed();
  const corners = Float64Array.from(geometry.getAttribute('position').array);
  const surface = new NearSurface(corners, 0.05);
  const triangle = new THREE.Triangle();
  const closest = new THREE.Vector3();
  let seed = 7;
  const random = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  let near = 0;
  for (let i = 0; i < 300; i += 1) {
    const point = new THREE.Vector3(random() - 0.5, random() - 0.5, random() - 0.5).multiplyScalar(
      4
    );
    let distance = Infinity;
    for (let t = 0; t < corners.length; t += 9) {
      triangle.a.fromArray(corners, t);
      triangle.b.fromArray(corners, t + 3);
      triangle.c.fromArray(corners, t + 6);
      distance = Math.min(distance, triangle.closestPointToPoint(point, closest).distanceTo(point));
    }
    expect(surface.isNear(point)).toBe(distance <= 0.05);
    if (distance <= 0.05) near += 1;
  }
  expect(near).toBeGreaterThan(5);
});

it('puts marked triangles in a second group and keeps the points', () => {
  const geometry = box(1);
  const marked = Array.from({ length: 12 }, (_, i) => i % 4 === 0);
  const result = withMarkedTriangles(geometry, marked);
  expect(result.groups.map(({ start, count: length }) => [start, length])).toEqual([
    [0, 27],
    [27, 9],
  ]);
  expect(result.getAttribute('position')).toBe(geometry.getAttribute('position'));
  expect([...result.index!.array].slice(27, 30)).toEqual([...geometry.index!.array].slice(0, 3));
});

describe('correctStepUnits', () => {
  const scene = (modelryx: object, scale?: number) => {
    const root = new THREE.Group();
    const parent = new THREE.Group();
    const mesh = new THREE.Mesh();
    mesh.userData = { modelryx };
    if (scale) parent.scale.setScalar(scale);
    root.add(parent.add(mesh));
    return root;
  };
  it.each([
    ['an old part', { partId: 'step-model' }, undefined, 0.001],
    ['an old assembly', { partId: 'x', occurrenceId: 'step-root' }, undefined, 0.001],
    ['a new part', { partId: 'step-model' }, 0.001, 1],
    ['another CAD system', { partId: 'Bracket' }, undefined, 1],
  ])('corrects only old STEP previews: %s', (_, metadata, scale, expected) => {
    const root = scene(metadata, scale);
    expect(correctStepUnits(root)).toBe(expected !== 1);
    expect(root.scale.x).toBe(expected);
  });
});
