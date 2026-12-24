import loadManifold, { type Manifold, type ManifoldToplevel } from 'manifold-3d';
import { beforeAll, describe, expect, it } from 'vitest';
import {
  findClashes,
  nearPairs,
  weld,
  type ClashGeometry,
  type ClashInput,
  type ClashShape,
} from './clashFinder';

let wasm: ManifoldToplevel;
beforeAll(async () => {
  wasm = await loadManifold();
  wasm.setup();
});

/** Made in millimeters, stored in meters with separate corners, as our converters write them. */
const geometry = (solid: Manifold): ClashGeometry => {
  const { vertProperties, triVerts } = solid.getMesh();
  const positions = new Float32Array(triVerts.length * 3);
  triVerts.forEach((vertex, i) =>
    positions.set(
      [0, 1, 2].map((axis) => vertProperties[vertex * 3 + axis] / 1000),
      i * 3
    )
  );
  return { positions };
};
const cylinder = (diameter: number, length: number, sides: number, turned = 0) =>
  wasm.Manifold.cylinder(length, diameter / 2, diameter / 2, sides).rotate([0, 0, turned]);
const at = (x = 0, y = 0, z = 0) =>
  [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x / 1000, y / 1000, z / 1000, 1] as number[];
const shape = (component: string, index: number, matrix = at()): ClashShape => ({
  component,
  geometry: index,
  matrix,
});
const run = (input: ClashInput) => {
  const search = findClashes(wasm, input);
  const steps = [];
  for (let step = search.next(); ; step = search.next()) {
    if (step.done) return { ...step.value, steps };
    steps.push(step.value);
  }
};

describe('finding clashes', () => {
  it('measures an overlap of two boxes', () => {
    const box = geometry(wasm.Manifold.cube([20, 20, 20]));
    const { places, open, failed, steps } = run({
      geometries: [box],
      shapes: [shape('a', 0), shape('b', 0, at(18, 5, 5)), shape('c', 0, at(100))],
    });
    expect(places).toHaveLength(1);
    expect(places[0].components).toEqual(['a', 'b']);
    expect(places[0].volume).toBeCloseTo(2 * 15 * 15, 2);
    // Twice the volume by the surface; a thin sheet would have exactly its thickness.
    expect(places[0].thickness).toBeCloseTo(900 / (2 * 225 + 4 * 30), 3);
    const { positions, indices } = places[0].overlap;
    const xs = positions.filter((_, i) => i % 3 === 0);
    expect(Math.min(...xs)).toBeCloseTo(0.018, 6);
    expect(Math.max(...xs)).toBeCloseTo(0.02, 6);
    expect(Math.max(...indices)).toBeLessThan(positions.length / 3);
    expect({ open, failed }).toEqual({ open: [], failed: 0 });
    // The box far away is not even looked at.
    expect(steps).toEqual([{ done: 0, total: 1 }]);
  });

  it('leaves out parts that touch, and shapes of the same part', () => {
    const box = geometry(wasm.Manifold.cube([20, 20, 20]));
    const { places } = run({
      geometries: [box],
      shapes: [shape('a', 0), shape('b', 0, at(20)), shape('a', 0, at(10, 0, 10))],
    });
    expect(places).toHaveLength(1);
    expect(places[0].components).toContain('b');
    const same = run({ geometries: [box], shapes: [shape('a', 0), shape('a', 0, at(5))] });
    expect(same.places).toEqual([]);
  });

  // The corners of the shaft lie in the flat faces of the hole.
  it.each([5, 20, 100])('does not report a shaft of %i mm that fits its hole', (diameter) => {
    const sides = 21;
    const plate = wasm.Manifold.cube([diameter * 2, diameter * 2, diameter], true)
      .translate([0, 0, diameter / 2])
      .subtract(cylinder(diameter, diameter * 3, sides).translate([0, 0, -diameter]));
    const shaft = cylinder(diameter, diameter, sides, 360 / sides / 2);
    const check = (extra: number) =>
      run({
        geometries: [geometry(plate), geometry(shaft.scale([1 + extra, 1 + extra, 1]))],
        shapes: [shape('plate', 0), shape('shaft', 1)],
      }).places;
    expect(plate.intersect(shaft).volume()).toBeGreaterThan(0);
    expect(check(0)).toEqual([]);
    expect(check(0.05)).toHaveLength(1);
  });

  it('finds a small clash next to a sliding fit of the same two parts', () => {
    const plate = wasm.Manifold.cube([80, 80, 40], true).subtract(
      cylinder(40, 60, 21).translate([0, 0, -30])
    );
    const shaft = cylinder(40, 38, 21, 360 / 42).translate([0, 0, -19]);
    const pin = wasm.Manifold.cube([4, 3, 3]).translate([18, 0, 0]);
    const { places } = run({
      geometries: [geometry(plate), geometry(shaft.add(pin))],
      shapes: [shape('plate', 0), shape('shaft', 1)],
    });
    expect(places).toHaveLength(1);
    // About 2 x 3 x 3 mm and the sliver of the fit that touches it, of more than 280 all around.
    expect(places[0].volume).toBeGreaterThan(18);
    expect(places[0].volume).toBeLessThan(40);
    expect(plate.intersect(shaft).volume()).toBeGreaterThan(250);
  });

  it('works with parts that are turned, mirrored, scaled or inside out', () => {
    const box = wasm.Manifold.cube([20, 20, 20]);
    const large = geometry(box.scale(10));
    const inside = geometry(box);
    for (let i = 0; i < inside.positions.length; i += 9) {
      const second = inside.positions.slice(i + 3, i + 6);
      inside.positions.copyWithin(i + 3, i + 6, i + 9);
      inside.positions.set(second, i + 6);
    }
    const quarter = [0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 0.02, 0, 0, 1];
    const mirrored = [-1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0.02, 0, 0, 1];
    const tenth = [0.1, 0, 0, 0, 0, 0.1, 0, 0, 0, 0, 0.1, 0, 0, 0, 0, 1];
    for (const other of [
      shape('b', 0, quarter),
      shape('b', 0, mirrored),
      shape('b', 1, tenth),
      shape('b', 2),
    ]) {
      const { places } = run({
        geometries: [geometry(box), large, inside],
        shapes: [shape('a', 0, at(15)), other],
      });
      expect(places).toHaveLength(1);
      expect(places[0].volume).toBeCloseTo(5 * 20 * 20, 1);
    }
  });

  it('puts the overlap of every repeated screw at its own place', () => {
    const plate = wasm.Manifold.cube([200, 20, 10]);
    const { places } = run({
      geometries: [geometry(plate), geometry(cylinder(6, 20, 24))],
      shapes: [
        shape('plate', 0),
        ...[20, 60, 100].map((x) => shape(`screw ${x}`, 1, at(x, 10, 5))),
        // Another plate with a screw at the same place in it.
        shape('second plate', 0, at(0, 100)),
        shape('its screw', 1, at(20, 110, 5)),
      ],
    });
    const centers = places.map(({ overlap: { positions } }) =>
      [0, 1].map((axis) => {
        const values = positions.filter((_, i) => i % 3 === axis);
        return Math.round(((Math.min(...values) + Math.max(...values)) / 2) * 1000);
      })
    );
    expect(centers.sort((a, b) => a[1] - b[1] || a[0] - b[0])).toEqual([
      [20, 10],
      [60, 10],
      [100, 10],
      [20, 110],
    ]);
  });

  it('can compare only some parts with the others', () => {
    const box = geometry(wasm.Manifold.cube([20, 20, 20]));
    const shapes = [shape('a', 0), shape('b', 0, at(15)), shape('c', 0, at(30))];
    const pairs = (only?: string[], against?: string[]) =>
      run({ geometries: [box], shapes, only, against }).places.map(({ components }) =>
        components.join()
      );
    expect(pairs()).toEqual(['a,b', 'b,c']);
    expect(pairs(['c'])).toEqual(['b,c']);
    expect(pairs(['b'])).toEqual(['a,b', 'b,c']);
    expect(pairs([])).toEqual([]);
    expect(pairs(['b'], ['c'])).toEqual(['b,c']);
    expect(pairs(['c'], ['b'])).toEqual(['b,c']);
    expect(pairs(['a'], ['c'])).toEqual([]);
    // Several of one kind among each other.
    expect(pairs(['a', 'b'], ['a', 'b'])).toEqual(['a,b']);
  });

  it('names parts that are not closed', () => {
    const box = geometry(wasm.Manifold.cube([20, 20, 20]));
    const lid = { positions: box.positions.slice(18) };
    const { places, open } = run({
      geometries: [box, lid],
      shapes: [shape('a', 0), shape('open', 1, at(10)), shape('open far away', 1, at(500))],
    });
    expect(places).toEqual([]);
    // Nobody is next to the other one, so it does not matter.
    expect(open).toEqual(['open']);
  });
});

it('joins corners at the border of a cell', () => {
  const positions = new Float32Array([
    0, 0, 0, 1, 0, 0, 0, 1, 0, 1.0009, 0, 0, 1, 1, 0, -0.0009, 1, 0,
  ]);
  const { positions: joined, triVerts } = weld({ positions }, 0.001);
  expect(joined).toHaveLength(12);
  expect([...triVerts]).toEqual([0, 1, 2, 1, 3, 2]);
});

it('compares only boxes that are near each other', () => {
  const box = (x: number, y = 0) => ({ min: [x, y, 0], max: [x + 2, y + 2, 2] });
  expect(nearPairs([box(0), box(1), box(2), box(1, 5), box(50)])).toEqual([
    [0, 1],
    [1, 2],
  ]);
  expect(nearPairs([])).toEqual([]);
});
