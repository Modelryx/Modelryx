import * as THREE from 'three';
import { circleThrough, type CadEdge } from './cadEdges';
import type {
  AnnotationMode,
  MeasurementType,
  Projection,
  RenderMode,
  SectionView,
  UpAxis,
} from './types';

type Vector = [number, number, number];

/** A measurement in meters. It holds all that is needed to draw it again. */
export interface ViewMeasurement {
  type: MeasurementType;
  /** Picked points; for an edge its ends, the start of its arc, or points along the curve. */
  points: Vector[];
  /** An arc turns from the first point around the center; `sweep` is in radians. */
  circle?: { center: Vector; normal: Vector; sweep: number };
  /** Length of a freeform edge, of which only some points are kept. */
  length?: number;
}

/** What someone sees in the 3D view, independent of the size of the window. */
export interface ModelViewState {
  version: 1;
  camera: {
    /** From the target to the camera. */
    direction: Vector;
    /** Offset of the target from the middle of the model, as a share of the model's diagonal. */
    target: Vector;
    /**
     * Diameter of the largest ball around the target that fits in the picture, as a share of the
     * model's diagonal. It stays the same when the window changes its shape.
     */
    size: number;
    projection: Projection;
    up: UpAxis;
    /** The upper side of the screen, if the model does not stand upright. */
    top?: Vector;
  };
  section?: SectionView;
  explosion: number;
  /** Structure items that are hidden, or the only ones that are shown. */
  parts: { hidden: string[] } | { visible: string[] };
  display: { mode: RenderMode; transparency: number };
  /** What the parts are colored by. The colors follow from the data at the time of opening. */
  colorBy?: string;
  /** Dimensions and tolerances on the model, without or with those that the CAD system hides. */
  pmi?: AnnotationMode;
  /** Only those of this view of the CAD file, by its name. It comes with `pmi`. */
  cadView?: string;
  selected: string[];
  measurements: ViewMeasurement[];
}

export interface ViewStateResult {
  /** Parts of the view that this model does not have. */
  missingParts: number;
  measurementsLeftOut: number;
}

export interface ShownPart {
  /** Structure IDs from the top down to the part. Empty for a shape without an ID. */
  path: string[];
  hidden: boolean;
}

/** Names the hidden parts, or the visible ones if they are fewer, with one ID for a whole group. */
export function describeParts(parts: ShownPart[]): ModelViewState['parts'] {
  const list = (hidden: boolean): string[] => {
    const counts = new Map<string, { all: number; matching: number }>();
    parts.forEach((part) =>
      part.path.forEach((id) => {
        const count = counts.get(id) ?? { all: 0, matching: 0 };
        count.all += 1;
        if (part.hidden === hidden) count.matching += 1;
        counts.set(id, count);
      })
    );
    const ids = new Set<string>();
    parts.forEach((part) => {
      if (part.hidden !== hidden) return;
      const id = part.path.find((entry) => counts.get(entry)!.all === counts.get(entry)!.matching);
      if (id !== undefined) ids.add(id);
    });
    return [...ids];
  };
  const hidden = list(true);
  if (!parts.some((part) => part.hidden)) return { hidden };
  const visible = list(false);
  // A hidden shape without an ID can only be described by what is still visible.
  const unnamed = parts.some((part) => part.hidden && !part.path.length);
  return visible.length && (unnamed || visible.length < hidden.length) ? { visible } : { hidden };
}

/** Which parts to hide so that the model looks as described, and how many IDs it does not have. */
export function matchParts(
  paths: string[][],
  parts: ModelViewState['parts']
): { hidden: boolean[]; missing: string[] } {
  const only = 'visible' in parts;
  const listed = only ? parts.visible : parts.hidden;
  const known = new Set(paths.flat());
  const ids = new Set(listed.filter((id) => known.has(id)));
  const missing = listed.filter((id) => !known.has(id));
  // Showing nothing would look like an error when none of the parts exist any more.
  if (only && !ids.size) return { hidden: paths.map(() => false), missing };
  return { hidden: paths.map((path) => path.some((id) => ids.has(id)) !== only), missing };
}

/** Whether two states show the same picture, apart from rounding. */
export function sameViewState(a: ModelViewState, b: ModelViewState): boolean {
  const same = (x: unknown, y: unknown): boolean => {
    if (typeof x === 'number' && typeof y === 'number')
      return Math.abs(x - y) <= 1e-4 * Math.max(1, Math.abs(x));
    if (!x || !y || typeof x !== 'object' || typeof y !== 'object') return x === y;
    const keys = new Set([...Object.keys(x), ...Object.keys(y)]);
    return [...keys].every((key) =>
      same((x as Record<string, unknown>)[key], (y as Record<string, unknown>)[key])
    );
  };
  // The order in which parts were hidden or selected does not matter.
  const sorted = (state: ModelViewState) => ({
    ...state,
    parts: Object.fromEntries(
      Object.entries(state.parts).map(([key, ids]) => [key, [...(ids as string[])].sort()])
    ),
    selected: [...state.selected].sort(),
  });
  return same(sorted(a), sorted(b));
}

const round = (value: number, digits: number): number => Number(value.toFixed(digits));
/** Meters to a tenth of a micrometer. */
export const toPoint = (point: THREE.Vector3): Vector => [
  round(point.x, 7),
  round(point.y, 7),
  round(point.z, 7),
];
export const fromPoint = (point: Vector): THREE.Vector3 => new THREE.Vector3(...point);

const CURVE_POINTS = 48;
const FULL_TURN = 2 * Math.PI;

/** Keeps an edge with a few numbers, whatever the number of its drawn pieces. */
export function storeEdge(edge: CadEdge, length: number): Omit<ViewMeasurement, 'type'> {
  const { points, circle, kind } = edge;
  const last = points.length - 1;
  if (circle) {
    // The direction of the turn follows from the points, also for a mirrored part.
    const turn =
      circle.sweep > (4 / 3) * Math.PI
        ? circleThrough(points[0], points[Math.floor(last / 3)], points[Math.floor((2 * last) / 3)])
        : circleThrough(points[0], points[Math.floor(last / 2)], points[last]);
    const normal = (turn ?? circle).normal;
    return {
      points: [toPoint(points[0])],
      circle: {
        center: toPoint(circle.center),
        normal: [round(normal.x, 9), round(normal.y, 9), round(normal.z, 9)],
        sweep: round(circle.sweep, 9),
      },
    };
  }
  if (kind === 'line') return { points: [toPoint(points[0]), toPoint(points[last])] };
  const count = Math.min(last, CURVE_POINTS);
  return {
    points: Array.from({ length: count + 1 }, (_, i) =>
      toPoint(points[Math.round((i * last) / count)])
    ),
    length: round(length, 7),
  };
}

export function restoreEdge({ points, circle, length }: Omit<ViewMeasurement, 'type'>): CadEdge {
  const corners = points.map(fromPoint);
  if (!circle)
    return length === undefined
      ? { kind: 'line', points: corners, segments: [] }
      : { kind: 'curve', points: corners, segments: [], length };
  const center = fromPoint(circle.center);
  const normal = fromPoint(circle.normal).normalize();
  const start = corners[0].clone().sub(center);
  const closed = circle.sweep > FULL_TURN - 1e-6;
  const pieces = Math.max(8, Math.ceil(circle.sweep / 0.13));
  const drawn = Array.from({ length: pieces + 1 }, (_, i) =>
    closed && i === pieces
      ? corners[0].clone()
      : start
          .clone()
          .applyAxisAngle(normal, (circle.sweep * i) / pieces)
          .add(center)
  );
  drawn[0].copy(corners[0]);
  return {
    kind: 'arc',
    points: drawn,
    segments: [],
    circle: { center, normal, radius: start.length(), sweep: circle.sweep },
  };
}
