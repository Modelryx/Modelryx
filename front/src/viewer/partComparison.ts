import * as THREE from 'three';

export type PartStatus = 'added' | 'removed' | 'changed' | 'moved' | 'similar' | 'unchanged';

/** One part of a model: all meshes with the same occurrence. */
export interface ComparedPart {
  id: string;
  name: string;
  partId: string;
  meshes: THREE.Mesh[];
}
export interface PartDifference {
  status: PartStatus;
  before?: ComparedPart;
  after?: ComparedPart;
  /** For a changed part: triangles that are not on the surface of the other version. */
  areas?: { before: boolean[][]; after: boolean[][] };
  /** For a similar part: its differences are smaller than this, in meters. */
  within?: number;
}

/** Looking for the changed areas is slow, so very large parts are marked as a whole. */
const AREA_TRIANGLES = 400_000;
const AREA_TRIANGLES_TOTAL = 1_500_000;

/** Answers whether a point is closer to a surface than a fixed distance. */
export class NearSurface {
  private readonly cells = new Map<number, number[]>();
  private readonly origin: THREE.Vector3;
  private readonly cell: number;
  private readonly columns: number;
  private readonly rows: number;
  private readonly layers: number;
  private readonly triangle = new THREE.Triangle();
  private readonly closest = new THREE.Vector3();

  constructor(
    private readonly corners: Float64Array,
    private readonly distance: number
  ) {
    const box = new THREE.Box3();
    const point = new THREE.Vector3();
    for (let i = 0; i < corners.length; i += 3) box.expandByPoint(point.fromArray(corners, i));
    box.expandByScalar(distance);
    this.origin = box.min;
    const size = box.getSize(new THREE.Vector3());
    const count = corners.length / 9;
    const steps = THREE.MathUtils.clamp(Math.cbrt(count) * 1.5, 8, 64);
    this.cell = Math.max(distance * 2, Math.max(size.x, size.y, size.z) / steps);
    [this.columns, this.rows, this.layers] = size
      .toArray()
      .map((length) => Math.max(1, Math.ceil(length / this.cell)));
    const plane = new THREE.Plane();
    const center = new THREE.Vector3();
    const reach = (this.cell * Math.sqrt(3)) / 2 + distance;
    for (let i = 0; i < count; i += 1) {
      this.load(i);
      const { a, b, c } = this.triangle;
      const low = a.clone().min(b).min(c).subScalar(distance);
      const high = a.clone().max(b).max(c).addScalar(distance);
      const [x0, y0, z0] = this.cellOf(low);
      const [x1, y1, z1] = this.cellOf(high);
      this.triangle.getPlane(plane);
      const single = x0 === x1 && y0 === y1 && z0 === z1;
      for (let z = z0; z <= z1; z += 1)
        for (let y = y0; y <= y1; y += 1)
          for (let x = x0; x <= x1; x += 1) {
            center
              .set(x + 0.5, y + 0.5, z + 0.5)
              .multiplyScalar(this.cell)
              .add(this.origin);
            if (!single && Math.abs(plane.distanceToPoint(center)) > reach) continue;
            const key = this.keyOf(x, y, z);
            const list = this.cells.get(key);
            if (list) list.push(i);
            else this.cells.set(key, [i]);
          }
    }
  }

  isNear(point: THREE.Vector3): boolean {
    const x = Math.floor((point.x - this.origin.x) / this.cell);
    const y = Math.floor((point.y - this.origin.y) / this.cell);
    const z = Math.floor((point.z - this.origin.z) / this.cell);
    if (x < 0 || y < 0 || z < 0 || x >= this.columns || y >= this.rows || z >= this.layers)
      return false;
    const list = this.cells.get(this.keyOf(x, y, z));
    if (!list) return false;
    const limit = this.distance * this.distance;
    for (const i of list) {
      this.load(i);
      this.triangle.closestPointToPoint(point, this.closest);
      if (this.closest.distanceToSquared(point) <= limit) return true;
    }
    return false;
  }

  private load(i: number): void {
    this.triangle.a.fromArray(this.corners, i * 9);
    this.triangle.b.fromArray(this.corners, i * 9 + 3);
    this.triangle.c.fromArray(this.corners, i * 9 + 6);
  }
  private cellOf(point: THREE.Vector3): [number, number, number] {
    const at = (value: number, from: number, count: number) =>
      THREE.MathUtils.clamp(Math.floor((value - from) / this.cell), 0, count - 1);
    return [
      at(point.x, this.origin.x, this.columns),
      at(point.y, this.origin.y, this.rows),
      at(point.z, this.origin.z, this.layers),
    ];
  }
  private keyOf(x: number, y: number, z: number): number {
    return (z * this.rows + y) * this.columns + x;
  }
}

const triangleCount = ({ geometry }: THREE.Mesh): number =>
  Math.floor((geometry.index?.count ?? geometry.getAttribute('position')?.count ?? 0) / 3);
const partTriangles = (part: ComparedPart): number =>
  part.meshes.reduce((sum, mesh) => sum + triangleCount(mesh), 0);

/** Corners of all triangles in the scene, in meters. */
function cornersOf(meshes: THREE.Mesh[]): Float64Array {
  const corners = new Float64Array(meshes.reduce((sum, mesh) => sum + triangleCount(mesh), 0) * 9);
  const point = new THREE.Vector3();
  let at = 0;
  meshes.forEach((mesh) => {
    const position = mesh.geometry.getAttribute('position');
    const { index } = mesh.geometry;
    const count = triangleCount(mesh) * 3;
    for (let i = 0; i < count; i += 1, at += 3)
      point
        .fromBufferAttribute(position, index ? index.getX(i) : i)
        .applyMatrix4(mesh.matrixWorld)
        .toArray(corners, at);
  });
  return corners;
}

/** A number that is the same for exactly the same shape, wherever it is placed. */
function shapeKey(part: ComparedPart): string {
  return part.meshes
    .map((mesh) => {
      const { array: values } = mesh.geometry.getAttribute('position');
      const array = values instanceof Float32Array ? values : Float32Array.from(values);
      const bits = new Uint32Array(array.buffer, array.byteOffset, array.byteLength >> 2);
      let hash = 0x811c9dc5;
      for (let i = 0; i < bits.length; i += 1) hash = Math.imul(hash ^ bits[i], 0x01000193);
      const scale = new THREE.Vector3().setFromMatrixScale(mesh.matrixWorld);
      return [
        array.length,
        triangleCount(mesh),
        hash >>> 0,
        ...scale.toArray().map((value) => value.toPrecision(4)),
      ].join(':');
    })
    .sort()
    .join('|');
}

/**
 * How far each point moved when the two parts have the same points in the same order: the largest
 * distance, and whether all moved alike.
 */
function movement(
  before: ComparedPart,
  after: ComparedPart,
  exact: number
): { largest: number; together: boolean } | undefined {
  if (before.meshes.length !== after.meshes.length) return undefined;
  const a = new THREE.Vector3();
  const b = new THREE.Vector3();
  let first: THREE.Vector3 | undefined;
  let largest = 0;
  let spread = 0;
  for (let m = 0; m < before.meshes.length; m += 1) {
    const [one, two] = [before.meshes[m], after.meshes[m]];
    const from = one.geometry.getAttribute('position');
    const to = two.geometry.getAttribute('position');
    if (from.count !== to.count || triangleCount(one) !== triangleCount(two)) return undefined;
    for (let i = 0; i < from.count; i += 1) {
      b.fromBufferAttribute(to, i).applyMatrix4(two.matrixWorld);
      b.sub(a.fromBufferAttribute(from, i).applyMatrix4(one.matrixWorld));
      first ??= b.clone();
      largest = Math.max(largest, b.length());
      spread = Math.max(spread, b.distanceTo(first));
    }
  }
  return { largest, together: spread <= exact * 4 };
}

/** Whether all meshes of a part were moved or turned in the same way. */
function movedAsOne(before: ComparedPart, after: ComparedPart, exact: number): boolean {
  const step = (i: number) =>
    after.meshes[i].matrixWorld
      .clone()
      .multiply(before.meshes[i].matrixWorld.clone().invert())
      .toArray();
  const first = step(0);
  return before.meshes.every(
    (_, i) => !i || step(i).every((value, k) => Math.abs(value - first[k]) <= exact * 10)
  );
}

type Unit = ComparedPart & { key: string; center: THREE.Vector3; size: number };

function unitOf(part: ComparedPart): Unit {
  const box = new THREE.Box3();
  part.meshes.forEach((mesh) => {
    if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox();
    box.union(mesh.geometry.boundingBox!.clone().applyMatrix4(mesh.matrixWorld));
  });
  return {
    ...part,
    key: shapeKey(part),
    center: box.getCenter(new THREE.Vector3()),
    size: box.getSize(new THREE.Vector3()).length(),
  };
}

/** Whether both share many exact points, as when the previews were made with the same detail. */
function sharesPoints(before: Float64Array, after: Float64Array, exact: number): boolean {
  const keys = (corners: Float64Array) => {
    const result = new Set<string>();
    for (let i = 0; i < corners.length; i += 3)
      result.add(
        `${Math.round(corners[i] / exact / 4)},${Math.round(corners[i + 1] / exact / 4)},${Math.round(corners[i + 2] / exact / 4)}`
      );
    return result;
  };
  const [one, two] = [keys(before), keys(after)];
  let shared = 0;
  one.forEach((key) => {
    if (two.has(key)) shared += 1;
  });
  // A finer mesh can contain all points of a coarse one, so both must share them.
  return shared > Math.max(one.size, two.size) * 0.4;
}

/** Marks the triangles of which an inner point is away from the other surface. */
function awayFrom(meshes: THREE.Mesh[], corners: Float64Array, other: NearSurface): boolean[][] {
  const point = new THREE.Vector3();
  let at = 0;
  return meshes.map((mesh) =>
    Array.from({ length: triangleCount(mesh) }, () => {
      const start = at;
      at += 9;
      const value = (corner: number, axis: number) => corners[start + corner * 3 + axis];
      // The corners of a new hole lie on the old faces, so look inside the triangle.
      const inner = [
        [1 / 3, 1 / 3, 1 / 3],
        [2 / 3, 1 / 6, 1 / 6],
        [1 / 6, 2 / 3, 1 / 6],
        [1 / 6, 1 / 6, 2 / 3],
      ];
      let away = 0;
      inner.forEach(([a, b, c]) => {
        point.set(
          a * value(0, 0) + b * value(1, 0) + c * value(2, 0),
          a * value(0, 1) + b * value(1, 1) + c * value(2, 1),
          a * value(0, 2) + b * value(1, 2) + c * value(2, 2)
        );
        if (!other.isNear(point)) away += 1;
      });
      return away >= 2;
    })
  );
}

const cornersNear = (corners: Float64Array, other: NearSurface): boolean => {
  const point = new THREE.Vector3();
  for (let i = 0; i < corners.length; i += 3)
    if (!other.isNear(point.fromArray(corners, i))) return false;
  return true;
};

function compareShapes(
  before: Unit,
  after: Unit,
  exact: number,
  lookForAreas: boolean
): PartDifference {
  if (!lookForAreas) return { status: 'changed', before, after };
  const from = cornersOf(before.meshes);
  const to = cornersOf(after.meshes);
  const size = Math.max(before.size, after.size);
  // Curved surfaces made with another detail differ a little without a change of the part.
  const within = sharesPoints(from, to, exact)
    ? Math.max(THREE.MathUtils.clamp(size * 5e-4, 1e-5, 1e-4), exact * 4)
    : Math.max(Math.min(size * 0.02, 5e-4), exact * 4);
  const beforeSurface = new NearSurface(from, within);
  const afterSurface = new NearSurface(to, within);
  const areas = {
    before: awayFrom(before.meshes, from, afterSurface),
    after: awayFrom(after.meshes, to, beforeSurface),
  };
  const marked = [...areas.before, ...areas.after].some((mesh) => mesh.includes(true));
  if (marked) return { status: 'changed', before, after, areas };
  // Something thin or small can lie between the inner points.
  return cornersNear(from, afterSurface) && cornersNear(to, beforeSurface)
    ? { status: 'similar', before, after, within }
    : { status: 'changed', before, after };
}

/** Finds out what happened to every part. World matrices must be up to date. */
export function compareParts(before: ComparedPart[], after: ComparedPart[]): PartDifference[] {
  const left = new Set(before.map(unitOf));
  const right = new Set(after.map(unitOf));
  const result: PartDifference[] = [];
  // Graphics coordinates are rounded, the more the further they are from the origin.
  const reach = Math.max(
    0,
    ...[...left, ...right].map(({ center, size }) => center.length() + size / 2)
  );
  const exact = Math.max(2e-6, reach * 3e-7);
  const settle = (status: PartStatus, from: Unit, to: Unit) => {
    result.push({ status, before: from, after: to });
    left.delete(from);
    right.delete(to);
  };
  const nearest = (from: Unit, candidates: Unit[]): Unit | undefined =>
    candidates.reduce<Unit | undefined>(
      (best, unit) =>
        !best ||
        unit.center.distanceToSquared(from.center) < best.center.distanceToSquared(from.center)
          ? unit
          : best,
      undefined
    );
  const byKey = () => {
    const map = new Map<string, Unit[]>();
    right.forEach((unit) => {
      const list = map.get(unit.key);
      if (list) list.push(unit);
      else map.set(unit.key, [unit]);
    });
    return map;
  };

  // The same shape in the same place is the same part, even if the parts were numbered anew.
  let shapes = byKey();
  [...left].forEach((from) => {
    const to = nearest(
      from,
      (shapes.get(from.key) ?? []).filter((unit) => right.has(unit))
    );
    const moved = to && movement(from, to, exact);
    if (to && moved && moved.largest <= exact * 4) settle('unchanged', from, to);
  });
  const byId = new Map([...right].map((unit) => [unit.id, unit]));
  const pairs: Array<[Unit, Unit]> = [];
  [...left].forEach((from) => {
    const to = byId.get(from.id);
    if (!to || !right.has(to)) return;
    const moved = movement(from, to, exact);
    if (moved && moved.largest <= exact * 4) settle('unchanged', from, to);
    else if (moved?.together || (from.key === to.key && movedAsOne(from, to, exact)))
      settle('moved', from, to);
    else if (from.partId === to.partId || from.name === to.name) pairs.push([from, to]);
  });
  pairs.forEach(([from, to]) => {
    left.delete(from);
    right.delete(to);
  });
  shapes = byKey();
  [...left].forEach((from) => {
    const to = nearest(
      from,
      (shapes.get(from.key) ?? []).filter((unit) => right.has(unit))
    );
    if (to && movedAsOne(from, to, exact)) settle('moved', from, to);
  });
  [...left].forEach((from) => {
    const to = nearest(
      from,
      [...right].filter((unit) => unit.partId === from.partId || unit.name === from.name)
    );
    if (!to) return;
    pairs.push([from, to]);
    left.delete(from);
    right.delete(to);
  });

  let budget = AREA_TRIANGLES_TOTAL;
  pairs.forEach(([from, to]) => {
    const triangles = partTriangles(from) + partTriangles(to);
    const affordable = triangles <= AREA_TRIANGLES && triangles <= budget;
    if (affordable) budget -= triangles;
    result.push(compareShapes(from, to, exact, affordable));
  });
  left.forEach((from) => result.push({ status: 'removed', before: from }));
  right.forEach((to) => result.push({ status: 'added', after: to }));
  return result;
}

/** A geometry with the marked triangles in its second group. It shares the points. */
export function withMarkedTriangles(
  geometry: THREE.BufferGeometry,
  marked: boolean[]
): THREE.BufferGeometry {
  const result = new THREE.BufferGeometry();
  Object.entries(geometry.attributes).forEach(([name, value]) => result.setAttribute(name, value));
  const { index } = geometry;
  const order: number[] = [];
  let plain = 0;
  [false, true].forEach((wanted) => {
    marked.forEach((mark, i) => {
      if (mark !== wanted) return;
      for (let corner = i * 3; corner < i * 3 + 3; corner += 1)
        order.push(index ? index.getX(corner) : corner);
    });
    if (!wanted) plain = order.length;
  });
  result.setIndex(order);
  result.addGroup(0, plain, 0);
  result.addGroup(plain, order.length - plain, 1);
  return result;
}
