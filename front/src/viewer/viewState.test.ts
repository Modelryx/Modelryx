import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { edgeLength, type CadEdge } from './cadEdges';
import {
  describeParts,
  matchParts,
  restoreEdge,
  sameViewState,
  storeEdge,
  type ModelViewState,
} from './viewState';

const paths = [
  ['root', 'housing', 'body'],
  ['root', 'housing', 'cover'],
  ['root', 'shaft'],
  ['root', 'bolts', 'bolt1'],
  ['root', 'bolts', 'bolt2'],
];
const shown = (...hidden: string[]) =>
  paths.map((path) => ({ path, hidden: hidden.includes(path[path.length - 1]) }));

describe('parts of a view', () => {
  it.each([
    ['nothing hidden', [], { hidden: [] }],
    ['one part', ['shaft'], { hidden: ['shaft'] }],
    ['a whole assembly as one ID', ['body', 'cover'], { hidden: ['housing'] }],
    ['everything', ['body', 'cover', 'shaft', 'bolt1', 'bolt2'], { hidden: ['root'] }],
    ['only one part left', ['body', 'shaft', 'bolt1', 'bolt2'], { visible: ['cover'] }],
  ])('describes %s', (_, hidden, expected) => {
    const parts = describeParts(shown(...hidden));
    expect(parts).toEqual(expected);
    expect(matchParts(paths, parts)).toEqual({
      hidden: shown(...hidden).map((part) => part.hidden),
      missing: [],
    });
  });

  it('describes a hidden shape without an ID by what is still visible', () => {
    const parts = describeParts([...shown(), { path: [], hidden: true }]);
    expect(parts).toEqual({ visible: ['root'] });
    expect(matchParts([...paths, []], parts).hidden).toEqual([...paths.map(() => false), true]);
  });

  it('hides a new part of a hidden assembly and counts parts that are gone', () => {
    const newer = [...paths, ['root', 'housing', 'gasket']];
    expect(matchParts(newer, { hidden: ['housing', 'old', 'older'] })).toEqual({
      hidden: [true, true, false, false, false, true],
      missing: ['old', 'older'],
    });
  });

  it('shows everything when none of the visible parts exist any more', () => {
    const result = matchParts(paths, { visible: ['old'] });
    expect(result.hidden).not.toContain(true);
    expect(result.missing).toEqual(['old']);
  });
});

describe('measured edges of a view', () => {
  const arc = (sweep: number, pieces: number, turn = 1): CadEdge => {
    const tilt = new THREE.Quaternion().setFromEuler(new THREE.Euler(0.4, 0.7, 1.1));
    const center = new THREE.Vector3(0.3, -0.2, 0.1);
    const points = Array.from({ length: pieces + 1 }, (_, i) => {
      const angle = (turn * sweep * (i % (sweep > 6.28 ? pieces : pieces + 1))) / pieces;
      return new THREE.Vector3(Math.cos(angle), Math.sin(angle), 0)
        .multiplyScalar(0.01)
        .applyQuaternion(tilt)
        .add(center);
    });
    const normal = new THREE.Vector3(0, 0, turn).applyQuaternion(tilt);
    return { kind: 'arc', points, segments: [], circle: { center, normal, radius: 0.01, sweep } };
  };

  it.each([
    [2 * Math.PI, 48, 1],
    [2 * Math.PI, 48, -1],
    [Math.PI / 2, 2, 1],
    [1.6 * Math.PI, 40, -1],
  ])('keeps an arc of %s radians', (sweep, pieces, turn) => {
    const edge = arc(sweep, pieces, turn);
    // Coordinates in the scene can be mirrored, which the stored normal does not follow.
    edge.circle!.normal.negate();
    const stored = JSON.parse(JSON.stringify(storeEdge(edge, edgeLength(edge))));
    expect(JSON.stringify(stored).length).toBeLessThan(250);
    const restored = restoreEdge(stored);
    expect(edgeLength(restored)).toBeCloseTo(sweep * 0.01, 6);
    const last = restored.points.length - 1;
    expect(restored.points[last].distanceTo(edge.points[pieces])).toBeLessThan(1e-6);
    expect(restored.points[0].equals(restored.points[last])).toBe(sweep > 6.28);
    const middle = restored.points[Math.round(last / 4)];
    const nearest = Math.min(...edge.points.map((point) => point.distanceTo(middle)));
    expect(nearest).toBeLessThan(0.0045);
  });

  it('keeps a line and the exact length of a long curve', () => {
    const line: CadEdge = {
      kind: 'line',
      points: [0, 1, 2].map((x) => new THREE.Vector3(x, 0, 0)),
      segments: [0, 1],
    };
    expect(storeEdge(line, 2)).toEqual({
      points: [
        [0, 0, 0],
        [2, 0, 0],
      ],
    });
    expect(edgeLength(restoreEdge(storeEdge(line, 2)))).toBe(2);
    const curve: CadEdge = {
      kind: 'curve',
      points: Array.from({ length: 501 }, (_, i) => new THREE.Vector3(i, Math.sin(i / 20), 0)),
      segments: [],
    };
    const stored = storeEdge(curve, 512.5);
    expect(stored.points).toHaveLength(49);
    expect(restoreEdge(stored).kind).toBe('curve');
    expect(edgeLength(restoreEdge(stored))).toBe(512.5);
  });
});

it('compares two states apart from rounding and order', () => {
  const state: ModelViewState = {
    version: 1,
    camera: { direction: [1, 0, 0], target: [0, 0, 0], size: 1.2, projection: 'parallel', up: 'z' },
    explosion: 0,
    parts: { hidden: ['a', 'b'] },
    display: { mode: 'shaded', transparency: 0 },
    selected: ['a', 'b'],
    measurements: [],
  };
  const changed = (changes: object) => sameViewState(state, { ...state, ...changes });
  expect(changed({ selected: ['b', 'a'], parts: { hidden: ['b', 'a'] } })).toBe(true);
  expect(changed({ camera: { ...state.camera, size: 1.20001 } })).toBe(true);
  expect(changed({ camera: { ...state.camera, size: 1.25 } })).toBe(false);
  expect(changed({ parts: { visible: ['a', 'b'] } })).toBe(false);
  expect(changed({ parts: { hidden: ['a'] } })).toBe(false);
  expect(changed({ section: { axis: 'x', position: 0.5, flipped: false } })).toBe(false);
  expect(changed({ measurements: [{ type: 'point', points: [[0, 0, 0]] }] })).toBe(false);
});
