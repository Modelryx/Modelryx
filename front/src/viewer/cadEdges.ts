import * as THREE from 'three';

const DEGREES = Math.PI / 180;
/** A chord wider than this is taken for a straight side unless the surface is seen to bulge. */
const WIDE_CHORD = 40 * DEGREES;
/** Points of a sampled edge lie on the true curve, so a real circle fits very closely. */
const FIT = 3e-4;

export interface EdgeCircle {
  center: THREE.Vector3;
  normal: THREE.Vector3;
  radius: number;
  /** Covered angle in radians; a full turn for a closed circle. */
  sweep: number;
}
export interface CadEdge {
  /** `curve` is any other smooth edge; its length is the sum of its sampled pieces. */
  kind: 'line' | 'arc' | 'curve';
  points: THREE.Vector3[];
  segments: number[];
  circle?: EdgeCircle;
  /** Given when `points` are only some of the points of a curve. */
  length?: number;
}

type Step = { segment: number; node: number };

/** Circle through three points, turning from the first to the last. */
export function circleThrough(
  a: THREE.Vector3,
  b: THREE.Vector3,
  c: THREE.Vector3
): Omit<EdgeCircle, 'sweep'> | undefined {
  const ab = b.clone().sub(a);
  const ac = c.clone().sub(a);
  const normal = new THREE.Vector3().crossVectors(ab, ac);
  const area = normal.lengthSq();
  if (area < 1e-10 * ab.lengthSq() * ac.lengthSq()) return undefined;
  const offset = new THREE.Vector3()
    .crossVectors(normal, ab)
    .multiplyScalar(ac.lengthSq())
    .add(new THREE.Vector3().crossVectors(ac, normal).multiplyScalar(ab.lengthSq()))
    .divideScalar(2 * area);
  return { center: a.clone().add(offset), normal: normal.normalize(), radius: offset.length() };
}

const turn = (
  circle: Omit<EdgeCircle, 'sweep'>,
  from: THREE.Vector3,
  to: THREE.Vector3
): number => {
  const a = from.clone().sub(circle.center);
  const b = to.clone().sub(circle.center);
  const angle = Math.atan2(new THREE.Vector3().crossVectors(a, b).dot(circle.normal), a.dot(b));
  return angle < 0 ? angle + 2 * Math.PI : angle;
};

/** Puts the short line pieces of a part's drawn edges back together into lines and arcs. */
export class CadEdges {
  private readonly nodes: THREE.Vector3[] = [];
  private readonly ends: Array<[number, number]> = [];
  private readonly at: number[][] = [];
  private readonly slack: number;

  /**
   * @param positions start and end points of the line pieces
   * @param surface points of the part's surface, used to tell a coarse circle from a polygon
   */
  constructor(
    positions: ArrayLike<number>,
    private readonly surface?: {
      count: number;
      getX(i: number): number;
      getY(i: number): number;
      getZ(i: number): number;
    }
  ) {
    const box = new THREE.Box3();
    const point = new THREE.Vector3();
    for (let i = 0; i + 2 < positions.length; i += 3)
      box.expandByPoint(point.set(positions[i], positions[i + 1], positions[i + 2]));
    const extent = box.isEmpty() ? 0 : box.getSize(point).length();
    const reach = Math.max(
      0,
      ...box.min.toArray().map(Math.abs),
      ...box.max.toArray().map(Math.abs)
    );
    this.slack = box.isEmpty() ? 0 : Math.max(extent * 2e-6, reach * 2.5e-7);
    const grid = extent * 5e-6 || 1;
    const known = new Map<string, number>();
    const seen = new Set<string>();
    const nodeAt = (i: number): number => {
      const p = new THREE.Vector3(positions[i], positions[i + 1], positions[i + 2]);
      const key = `${Math.round((p.x - box.min.x) / grid)},${Math.round((p.y - box.min.y) / grid)},${Math.round((p.z - box.min.z) / grid)}`;
      let node = known.get(key);
      if (node === undefined) {
        node = this.nodes.push(p) - 1;
        known.set(key, node);
        this.at.push([]);
      }
      return node;
    };
    for (let i = 0; i + 5 < positions.length; i += 6) {
      const a = nodeAt(i);
      const b = nodeAt(i + 3);
      // Workers can write an edge once for each of the two faces that meet there.
      const key = a < b ? `${a}-${b}` : `${b}-${a}`;
      if (a === b || seen.has(key)) continue;
      seen.add(key);
      const segment = this.ends.push([a, b]) - 1;
      this.at[a].push(segment);
      this.at[b].push(segment);
    }
  }

  /** Closest point on the drawn edges, ignoring the given line pieces. */
  nearest(
    point: THREE.Vector3,
    skip?: Set<number>
  ): { segment: number; point: THREE.Vector3; distance: number } | undefined {
    let best = -1;
    let bestSquared = Infinity;
    let bestShare = 0;
    this.ends.forEach(([from, to], segment) => {
      const a = this.nodes[from];
      const b = this.nodes[to];
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const dz = b.z - a.z;
      const px = point.x - a.x;
      const py = point.y - a.y;
      const pz = point.z - a.z;
      const share = Math.min(
        1,
        Math.max(0, (px * dx + py * dy + pz * dz) / (dx * dx + dy * dy + dz * dz))
      );
      const squared = (px - share * dx) ** 2 + (py - share * dy) ** 2 + (pz - share * dz) ** 2;
      if (squared >= bestSquared || skip?.has(segment)) return;
      best = segment;
      bestSquared = squared;
      bestShare = share;
    });
    if (best < 0) return undefined;
    const [from, to] = this.ends[best];
    return {
      segment: best,
      point: this.nodes[from].clone().lerp(this.nodes[to], bestShare),
      distance: Math.sqrt(bestSquared),
    };
  }

  /** Nearest arc or circle, looking past straight edges such as the seam of a hole. */
  nearestArc(point: THREE.Vector3): CadEdge | undefined {
    const skip = new Set<number>();
    for (let tries = 0; tries < 40; tries += 1) {
      const near = this.nearest(point, skip);
      if (!near) return undefined;
      const edge = this.edgeAt(near.segment);
      if (edge.kind === 'arc') return edge;
      edge.segments.forEach((segment) => skip.add(segment));
    }
    return undefined;
  }

  /** The whole edge that a line piece belongs to. */
  edgeAt(segment: number): CadEdge {
    const line = this.grow(segment, (node, direction, last) => {
      const steps = this.steps(node, last);
      if (steps.length !== 1) return undefined;
      return this.angle(direction, node, steps[0].node) < 0.05 * DEGREES ? steps[0] : undefined;
    });
    if (line.segments.length > 1) return { kind: 'line', ...line };
    const arc = this.arcAt(segment);
    if (arc) return arc;
    const curve = this.grow(segment, (node, direction, last) => {
      const steps = this.steps(node, last);
      return steps.length === 1 && this.angle(direction, node, steps[0].node) < WIDE_CHORD
        ? steps[0]
        : undefined;
    });
    // A straight side between two roundings is much longer than the pieces of the roundings.
    const index = curve.segments.indexOf(segment);
    const beside = [curve.segments[index - 1], curve.segments[index + 1]].filter(
      (other) => other !== undefined
    );
    const straight = beside.every((other) => this.length(segment) > 2.5 * this.length(other));
    return straight ? { kind: 'line', ...line } : { kind: 'curve', ...curve };
  }

  private length(segment: number): number {
    const [a, b] = this.ends[segment];
    return this.nodes[a].distanceTo(this.nodes[b]);
  }

  private steps(node: number, except: number): Step[] {
    return this.at[node]
      .filter((segment) => segment !== except)
      .map((segment) => {
        const [a, b] = this.ends[segment];
        return { segment, node: a === node ? b : a };
      });
  }

  private angle(direction: THREE.Vector3, from: number, to: number): number {
    return direction.angleTo(this.nodes[to].clone().sub(this.nodes[from]));
  }

  /** Follows an edge from one of its pieces in both directions. */
  private grow(
    segment: number,
    next: (node: number, direction: THREE.Vector3, last: number) => Step | undefined
  ): { points: THREE.Vector3[]; segments: number[] } {
    const [start, end] = this.ends[segment];
    const path = [start, end];
    const segments = [segment];
    const used = new Set(segments);
    for (const forward of [true, false]) {
      for (;;) {
        const node = forward ? path[path.length - 1] : path[0];
        const previous = forward ? path[path.length - 2] : path[1];
        const last = forward ? segments[segments.length - 1] : segments[0];
        if (path[0] === path[path.length - 1]) break;
        const direction = this.nodes[node].clone().sub(this.nodes[previous]);
        const step = next(node, direction, last);
        if (!step || used.has(step.segment)) break;
        used.add(step.segment);
        if (forward) {
          path.push(step.node);
          segments.push(step.segment);
        } else {
          path.unshift(step.node);
          segments.unshift(step.segment);
        }
      }
    }
    return { points: path.map((node) => this.nodes[node]), segments };
  }

  private arcAt(segment: number): CadEdge | undefined {
    const [a, b] = this.ends[segment];
    let best: CadEdge | undefined;
    [
      [a, b],
      [b, a],
    ].forEach(([from, to]) =>
      this.steps(to, segment).forEach((step) => {
        const circle = circleThrough(this.nodes[from], this.nodes[to], this.nodes[step.node]);
        const arc = circle && this.followCircle(segment, from, to, circle);
        if (arc && arc.segments.length > (best?.segments.length ?? 0)) best = arc;
      })
    );
    return best;
  }

  private followCircle(
    segment: number,
    from: number,
    to: number,
    start: Omit<EdgeCircle, 'sweep'>
  ): CadEdge | undefined {
    let circle = start;
    const path = [from, to];
    const segments = [segment];
    const chords = [turn(circle, this.nodes[from], this.nodes[to])];
    const bulges = (start: number, end: number) =>
      this.surfaceFollows(circle, this.nodes[start], this.nodes[end]);
    // A wide piece without proof can still be half of a small rounding; see below.
    let proven = chords[0] <= WIDE_CHORD || bulges(from, to);
    if (!proven && chords[0] > 60 * DEGREES) return undefined;
    // Three neighbouring points give only a rough circle when they are close together. It gets
    // better with every point, as long as all points so far still lie on it.
    const refine = (next: number[], chord: number): Omit<EdgeCircle, 'sweep'> | undefined => {
      const at = (share: number) => this.nodes[next[Math.floor((next.length - 1) * share)]];
      const covered = chords.reduce((sum, value) => sum + value, chord);
      const better =
        covered > 240 * DEGREES
          ? circleThrough(at(0), at(1 / 3), at(2 / 3))
          : circleThrough(at(0), at(1 / 2), at(1));
      return better && next.every((node) => off(node, better) <= allowed(better))
        ? better
        : undefined;
    };
    const allowed = (on: Omit<EdgeCircle, 'sweep'>) => on.radius * FIT + this.slack;
    const off = (node: number, on = circle): number => {
      const radial = this.nodes[node].clone().sub(on.center);
      return Math.max(Math.abs(radial.dot(on.normal)), Math.abs(radial.length() - on.radius));
    };
    for (const forward of [true, false]) {
      while (path[0] !== path[path.length - 1]) {
        const node = forward ? path[path.length - 1] : path[0];
        const last = forward ? segments[segments.length - 1] : segments[0];
        const widest = Math.max(...chords);
        // The next point is judged by a circle that is still rough; `refine` checks it again.
        const tolerance = circle.radius * FIT + this.slack * 8;
        const found = this.steps(node, last)
          .map((step) => ({
            ...step,
            off: off(step.node),
            chord: forward
              ? turn(circle, this.nodes[node], this.nodes[step.node])
              : turn(circle, this.nodes[step.node], this.nodes[node]),
          }))
          .map((step) => {
            // Both ends of a flat on a shaft lie on the circle, but its side does not.
            const wide =
              step.chord > WIDE_CHORD || (chords.length > 2 && step.chord > 2.2 * widest);
            return {
              ...step,
              proven:
                !wide ||
                (step.off <= tolerance &&
                  (forward ? bulges(node, step.node) : bulges(step.node, node))),
            };
          })
          .filter((step) => {
            if (step.off > tolerance || step.chord > 120 * DEGREES) return false;
            if (segments.length === 1) return step.proven || step.chord <= 60 * DEGREES;
            return proven && step.proven;
          })
          .sort((x, y) => x.off - y.off)[0];
        if (!found || segments.includes(found.segment)) break;
        const next = forward ? [...path, found.node] : [found.node, ...path];
        const refined = next.length > 3 ? refine(next, found.chord) : circle;
        if (!refined) break;
        circle = refined;
        proven &&= found.proven;
        chords[forward ? 'push' : 'unshift'](found.chord);
        path[forward ? 'push' : 'unshift'](found.node);
        segments[forward ? 'push' : 'unshift'](found.segment);
      }
    }
    const closed = path[0] === path[path.length - 1];
    const sweep = closed ? 2 * Math.PI : chords.reduce((sum, chord) => sum + chord, 0);
    const own = chords[segments.indexOf(segment)];
    const others = chords.filter((_, i) => segments[i] !== segment);
    if (
      others.length > 1 &&
      own > 2.2 * Math.max(...others) &&
      !this.surfaceFollows(circle, this.nodes[from], this.nodes[to])
    )
      return undefined;
    if (segments.length < 2 || sweep < 20 * DEGREES) return undefined;
    // Any three points lie on a circle. Two pieces count only as a rounding between tangents.
    if (segments.length === 2 && !this.isRounding(path, segments, chords, circle)) return undefined;
    if (!closed && [true, false].some((atEnd) => this.runsOn(path, segments, circle, atEnd)))
      return undefined;
    const points = path.map((node) => this.nodes[node]);
    return { kind: 'arc', points, segments, circle: { ...circle, sweep } };
  }

  /**
   * Whether an arc ends in the middle of a smooth curve, so that it is only a part of a freeform
   * edge that happens to look round. Edges of a solid end where other edges meet, except that a
   * rounding can change into a straight side.
   */
  private runsOn(
    path: number[],
    segments: number[],
    circle: Omit<EdgeCircle, 'sweep'>,
    atEnd: boolean
  ): boolean {
    const node = atEnd ? path[path.length - 1] : path[0];
    const last = atEnd ? segments[segments.length - 1] : segments[0];
    const steps = this.steps(node, last);
    if (steps.length !== 1) return false;
    const [next] = steps;
    const tangent = new THREE.Vector3()
      .crossVectors(circle.normal, this.nodes[node].clone().sub(circle.center))
      .multiplyScalar(atEnd ? 1 : -1);
    const turned = this.angle(tangent, node, next.node);
    const straight = turned < DEGREES || this.length(next.segment) > 2.5 * this.length(last);
    // A corner turns by more than the pieces of the arc do.
    const chord = this.length(last) / circle.radius;
    return !straight && turned < 1.5 * chord;
  }

  private isRounding(
    path: number[],
    segments: number[],
    chords: number[],
    circle: Omit<EdgeCircle, 'sweep'>
  ): boolean {
    if (Math.max(...chords) > 1.1 * Math.min(...chords)) return false;
    return [0, 2].every((i) => {
      const node = path[i];
      const tangent = new THREE.Vector3()
        .crossVectors(circle.normal, this.nodes[node].clone().sub(circle.center))
        .multiplyScalar(i ? 1 : -1);
      return this.steps(node, segments[i ? 1 : 0]).some(
        (step) => this.angle(tangent, node, step.node) < 3 * DEGREES
      );
    });
  }

  /** Whether the part's surface has a point on the circle between two edge points. */
  private surfaceFollows(
    circle: Omit<EdgeCircle, 'sweep'>,
    from: THREE.Vector3,
    to: THREE.Vector3
  ): boolean {
    if (!this.surface) return false;
    const chord = turn(circle, from, to);
    const tolerance = circle.radius * 1e-3 + this.slack;
    const point = new THREE.Vector3();
    for (let i = 0; i < this.surface.count; i += 1) {
      point
        .set(this.surface.getX(i), this.surface.getY(i), this.surface.getZ(i))
        .sub(circle.center);
      if (Math.abs(point.length() - circle.radius) > tolerance) continue;
      if (Math.abs(point.dot(circle.normal)) > tolerance) continue;
      const share = turn(circle, from, point.add(circle.center)) / chord;
      if (share > 0.1 && share < 0.9) return true;
    }
    return false;
  }
}

/** Length of an edge; exact for lines and arcs. */
export function edgeLength(edge: CadEdge): number {
  if (edge.circle) return edge.circle.radius * edge.circle.sweep;
  if (edge.length !== undefined) return edge.length;
  let total = 0;
  for (let i = 1; i < edge.points.length; i += 1)
    total += edge.points[i].distanceTo(edge.points[i - 1]);
  return total;
}
