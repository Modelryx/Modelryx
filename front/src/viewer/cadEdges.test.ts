import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { CadEdges, edgeLength } from './cadEdges';

type P = [number, number, number];
const pairs = (points: P[], closed = false) => {
  const list = closed ? [...points, points[0]] : points;
  return list.slice(1).flatMap((point, i) => [...list[i], ...point]);
};
const arc = (radius: number, from: number, to: number, count: number, x = 0, y = 0): P[] =>
  Array.from({ length: count + 1 }, (_, i) => {
    const angle = ((from + ((to - from) * i) / count) * Math.PI) / 180;
    return [x + radius * Math.cos(angle), y + radius * Math.sin(angle), 0];
  });
const circle = (radius: number, count: number) => arc(radius, 0, 360, count).slice(0, -1);
const surface = (points: P[]) => new THREE.Float32BufferAttribute(points.flat(), 3);
const pick = (edges: CadEdges, x: number, y: number) =>
  edges.edgeAt(edges.nearest(new THREE.Vector3(x, y, 0))!.segment);

describe('CAD edges', () => {
  it.each([48, 96, 180])('follows a small hole far from the origin with %s pieces', (count) => {
    // Graphics coordinates are rounded to about a ten-millionth of their size.
    const rim = pairs(
      circle(0.0041, count).map(([x, y]): P => [x - 1.2, y * 0.6 + 0.9, y * 0.8 - 1.1]),
      true
    );
    const edges = new CadEdges(new Float32Array(rim));
    for (let i = 0; i < 12; i += 1) {
      const edge = edges.edgeAt(Math.floor((i * count) / 12));
      expect([edge.kind, edge.segments.length]).toEqual(['arc', count]);
      expect(edge.circle!.radius).toBeCloseTo(0.0041, 6);
    }
  });

  it('gives the exact circumference and center of a round hole', () => {
    const edge = pick(new CadEdges(pairs(circle(5, 16), true)), 5, 1);
    expect(edge.kind).toBe('arc');
    expect(edge.segments).toHaveLength(16);
    expect(edge.circle!.radius).toBeCloseTo(5, 9);
    expect(edge.circle!.center.length()).toBeCloseTo(0, 9);
    expect(edgeLength(edge)).toBeCloseTo(10 * Math.PI, 6);
  });

  it('follows a circle past the seam of the hole and past a repeated edge', () => {
    const rim = pairs(circle(5, 16), true);
    const edges = new CadEdges([...rim, 5, 0, 0, 5, 0, -8, ...rim]);
    expect(pick(edges, -5, 0).segments).toHaveLength(16);
    // The seam is the closest edge halfway down the hole, but it has no diameter.
    expect(edges.nearestArc(new THREE.Vector3(5, 0, -4))!.circle!.radius).toBeCloseTo(5, 9);
  });

  it('separates the straight sides and round ends of a slot', () => {
    const right = arc(2, -90, 90, 8, 6);
    const left = arc(2, 90, 270, 8, -6);
    const edges = new CadEdges(pairs([...right, ...left], true));
    const side = pick(edges, 0, 2);
    expect([side.kind, edgeLength(side)]).toEqual(['line', 12]);
    const end = pick(edges, 8, 0);
    expect(end.kind).toBe('arc');
    expect(edgeLength(end)).toBeCloseTo(2 * Math.PI, 6);
  });

  it('joins the pieces of a straight edge and stops at corners', () => {
    const edges = new CadEdges(
      pairs(
        [
          [0, 0, 0],
          [2, 0, 0],
          [4, 0, 0],
          [6, 0, 0],
          [6, 3, 0],
          [0, 3, 0],
        ],
        true
      )
    );
    expect(edgeLength(pick(edges, 3, 0))).toBe(6);
    expect(edgeLength(pick(edges, 6, 1))).toBe(3);
  });

  it.each([4, 6, 8])('measures one side of a polygon with %s sides', (sides) => {
    const corners = circle(5, sides);
    const edge = pick(new CadEdges(pairs(corners, true), surface(corners)), 5, 0.5);
    expect([edge.kind, edge.segments.length]).toEqual(['line', 1]);
  });

  it('recognizes a small hole with few edge points from its surface', () => {
    const rim = circle(1, 6);
    const edge = pick(new CadEdges(pairs(rim, true), surface(circle(1, 24))), 1, 0.2);
    expect(edgeLength(edge)).toBeCloseTo(2 * Math.PI, 6);
  });

  it('does not count the flat of a D-shaped hole as round', () => {
    const edges = new CadEdges(pairs(arc(5, 35, 325, 24), true), surface(arc(5, 35, 325, 24)));
    const flat = pick(edges, 5 * Math.cos((35 * Math.PI) / 180), 0);
    expect(flat.kind).toBe('line');
    const round = pick(edges, -5, 0.1);
    expect(round.segments).toHaveLength(24);
    expect(round.circle!.sweep).toBeCloseTo((290 * Math.PI) / 180, 6);
  });

  it('recognizes a small rounding between two straight edges', () => {
    const edges = new CadEdges(
      pairs([[10, 0, 0], [10, 8, 0], ...arc(2, 0, 90, 2, 8, 8).slice(1), [0, 10, 0]])
    );
    // The first straight edge ends where the rounding starts.
    expect(pick(edges, 9.4, 9.4).circle?.radius).toBeCloseTo(2, 6);
    expect(edgeLength(pick(edges, 10, 3))).toBe(8);
  });

  it('adds up a freeform curve', () => {
    const points: P[] = Array.from({ length: 41 }, (_, i) => [i / 4, Math.sin(i / 4), 0]);
    const edge = pick(new CadEdges(pairs(points)), 5, Math.sin(5));
    expect(edge.kind).toBe('curve');
    expect(edge.segments).toHaveLength(40);
    const ellipse = circle(1, 48).map(([x, y]): P => [3 * x, y, 0]);
    expect(pick(new CadEdges(pairs(ellipse, true)), 3, 0).kind).toBe('curve');
  });

  it('does not take the round part of a freeform curve for an arc', () => {
    // Nearly circular around its middle, like a spline.
    const points: P[] = Array.from({ length: 61 }, (_, i) => {
      const angle = (i - 30) / 12;
      const radius = 5 + 0.02 * angle ** 4;
      return [radius * Math.cos(angle), radius * Math.sin(angle), 0];
    });
    const edges = new CadEdges(pairs(points));
    [2, 20, 30, 45, 58].forEach((segment) => {
      const edge = edges.edgeAt(segment);
      expect([edge.kind, edge.segments.length]).toEqual(['curve', 60]);
    });
  });

  it('handles a part without edges', () => {
    const edges = new CadEdges([]);
    expect(edges.nearest(new THREE.Vector3())).toBeUndefined();
    expect(edges.nearestArc(new THREE.Vector3())).toBeUndefined();
  });
});
