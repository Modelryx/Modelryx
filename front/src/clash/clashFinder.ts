import type { Manifold, ManifoldToplevel } from 'manifold-3d';

/** Triangles of a shape as loaded, in its own coordinates. */
export interface ClashGeometry {
  positions: Float32Array;
  /** Without one, every three positions are a triangle. */
  indices?: Uint32Array;
}
export interface ClashShape {
  /** The part that it belongs to. Shapes of one part are not compared. */
  component: string;
  /** Its place in the list of geometries, because equal parts share one. */
  geometry: number;
  /** Where it is in the assembled model, in meters: 16 numbers, column by column. */
  matrix: number[];
}
export interface ClashInput {
  geometries: ClashGeometry[];
  shapes: ClashShape[];
  /** Only pairs with one of these parts. */
  only?: string[];
  /** And of these, only pairs with one of these. */
  against?: string[];
}
export interface ClashPlace {
  /** Of the two parts that share this space. */
  components: [string, string];
  /** Average thickness of the thickest piece, in millimeters. */
  thickness: number;
  /** In cubic millimeters. */
  volume: number;
  /** The space that both take up, in meters like the model. */
  overlap: { positions: Float32Array; indices: Uint32Array };
}
export interface ClashReport {
  places: ClashPlace[];
  /** Parts next to others that are no closed solid, so nobody knows what is inside them. */
  open: string[];
  /** Pairs of parts that the calculation failed for. */
  failed: number;
}

/**
 * What counts as an overlap. The 3D file draws round parts with flat faces, so a shaft that fits
 * its hole overlaps it where these faces differ from the round shape. An overlap must be thicker
 * than that explains, and than this. See docs/architecture/clash-check.md for the measurements.
 */
export const THINNEST_MM = 0.05;
/**
 * Between a flat face and the corner of another one, the overlap is a flat triangle, so on average
 * it is at most half as thick as the curve is rough. The rest is a margin.
 */
const ROUGH_SHARE = 0.6;
/** Faces that meet at a smaller angle are parts of one curve. */
const CURVE_RADIANS = (30 * Math.PI) / 180;
/** The roughness of a face is stored as a whole number of micrometers. Zero would mean unknown. */
const ROUGH_STEPS = 1000;
const FACE_OFFSET = 1;
/** Corners this close to each other are the same one. The second value is for rough files. */
const WELD_MM = [1e-3, 1e-2];
const MM = 1000;

type Box = { min: number[]; max: number[] };
type Piece = { thickness: number; volume: number; positions: Float32Array; indices: Uint32Array };

/** Yields how many pairs are done, and returns what it found. */
export function* findClashes(
  { Manifold, Mesh }: Pick<ManifoldToplevel, 'Manifold' | 'Mesh'>,
  { geometries, shapes, only, against }: ClashInput
): Generator<{ done: number; total: number }, ClashReport> {
  const boxes = worldBoxes(geometries, shapes);
  const wanted = only && new Set(only);
  const others = against && new Set(against);
  const asked = (one: string, other: string) =>
    (!wanted || wanted.has(one)) && (!others || others.has(other));
  const pairs = nearPairs(boxes).filter(
    ([a, b]) =>
      shapes[a].component !== shapes[b].component &&
      (asked(shapes[a].component, shapes[b].component) ||
        asked(shapes[b].component, shapes[a].component))
  );
  // Solids take a lot of memory, so they are made when needed, and released after the last use.
  const uses = new Map<number, number>();
  pairs.forEach((pair) =>
    pair.forEach((shape) => {
      const { geometry } = shapes[shape];
      uses.set(geometry, (uses.get(geometry) ?? 0) + 1);
    })
  );
  const solids = new Map<number, Manifold | undefined>();
  const solidOf = (shape: ClashShape): Manifold | undefined => {
    if (!solids.has(shape.geometry))
      solids.set(
        shape.geometry,
        toSolid({ Manifold, Mesh }, geometries[shape.geometry], scaleOf(shape.matrix) * MM)
      );
    return solids.get(shape.geometry);
  };
  const release = ({ geometry }: ClashShape) => {
    const left = uses.get(geometry)! - 1;
    uses.set(geometry, left);
    if (left) return;
    solids.get(geometry)?.delete();
    solids.delete(geometry);
  };

  const places: ClashPlace[] = [];
  const open = new Set<string>();
  let failed = 0;
  // The same screw at the same place in its hole gives the same answer.
  const known = new Map<string, Piece[]>();
  try {
    for (const [done, [a, b]] of pairs.entries()) {
      yield { done, total: pairs.length };
      const [first, second] = [shapes[a], shapes[b]];
      const apart = [12, 13, 14].map((i) => (second.matrix[i] - first.matrix[i]) * MM);
      const key = [
        first.geometry,
        second.geometry,
        ...[first, second].flatMap(({ matrix }) => turnOf(matrix).map((v) => v.toFixed(6))),
        ...apart.map((v) => v.toFixed(3)),
      ].join();
      let pieces = known.get(key);
      if (!pieces) {
        const solidA = solidOf(first);
        const solidB = solidOf(second);
        if (!solidA) open.add(first.component);
        if (!solidB) open.add(second.component);
        if (solidA && solidB)
          try {
            pieces = overlapOf(
              solidA,
              inMillimeters(first.matrix, [0, 0, 0]),
              solidB,
              inMillimeters(second.matrix, apart)
            );
          } catch {
            failed += 1;
          }
        if (pieces) known.set(key, pieces);
      }
      release(first);
      release(second);
      if (!pieces?.length) continue;
      places.push({
        components: [first.component, second.component],
        thickness: Math.max(...pieces.map(({ thickness }) => thickness)),
        volume: pieces.reduce((sum, { volume }) => sum + volume, 0),
        overlap: together(pieces, first.matrix.slice(12, 15)),
      });
    }
  } finally {
    solids.forEach((solid) => solid?.delete());
  }
  return { places, open: [...open], failed };
}

/** The pieces that both solids share and that are thicker than the 3D file is rough there. */
function overlapOf(a: Manifold, placeA: Mat4, b: Manifold, placeB: Mat4): Piece[] {
  const [movedA, movedB] = [a.transform(placeA), b.transform(placeB)];
  const both = movedA.intersect(movedB);
  const pieces: Piece[] = [];
  try {
    if (both.isEmpty()) return pieces;
    // One by one, so that a sliding fit does not hide a real clash of the same two parts.
    both.decompose().forEach((piece) => {
      try {
        const volume = piece.volume();
        const surface = piece.surfaceArea();
        if (!(volume > 0) || !(surface > 0)) return;
        // A thin sheet has two sides and hardly any edge.
        const thickness = (2 * volume) / surface;
        if (thickness <= THINNEST_MM) return;
        const mesh = piece.getMesh();
        const positions = new Float32Array(mesh.numVert * 3);
        for (let v = 0; v < mesh.numVert; v += 1)
          for (let i = 0; i < 3; i += 1)
            positions[v * 3 + i] = mesh.vertProperties[v * mesh.numProp + i];
        if (thickness <= ROUGH_SHARE * typicalRoughness(positions, mesh)) return;
        pieces.push({ thickness, volume, positions, indices: new Uint32Array(mesh.triVerts) });
      } finally {
        piece.delete();
      }
    });
  } finally {
    [movedA, movedB, both].forEach((solid) => solid.delete());
  }
  return pieces;
}

/** The one that half of the surface stays below. Two flat faces at a small angle can look rough. */
function typicalRoughness(
  positions: Float32Array,
  { triVerts, faceID }: { triVerts: Uint32Array; faceID: Uint32Array }
): number {
  const areas = normalsOf(positions, triVerts).lengths;
  const order = [...areas.keys()].sort((a, b) => faceID[a] - faceID[b]);
  let left = areas.reduce((sum, area) => sum + area, 0) / 2;
  const middle = order.find((t) => (left -= areas[t]) <= 0) ?? 0;
  return (faceID[middle] - FACE_OFFSET) / ROUGH_STEPS;
}

function together(pieces: Piece[], origin: number[]): ClashPlace['overlap'] {
  const sum = (count: (piece: Piece) => number) => pieces.reduce((n, piece) => n + count(piece), 0);
  const positions = new Float32Array(sum((piece) => piece.positions.length));
  const indices = new Uint32Array(sum((piece) => piece.indices.length));
  let vertex = 0;
  let corner = 0;
  pieces.forEach((piece) => {
    piece.indices.forEach((index, i) => (indices[corner + i] = vertex / 3 + index));
    piece.positions.forEach((v, i) => (positions[vertex + i] = v / MM + origin[i % 3]));
    vertex += piece.positions.length;
    corner += piece.indices.length;
  });
  return { positions, indices };
}

/** A closed solid, or nothing. CAD files store each face with corners of its own. */
function toSolid(
  { Manifold, Mesh }: Pick<ManifoldToplevel, 'Manifold' | 'Mesh'>,
  geometry: ClashGeometry,
  millimeters: number
): Manifold | undefined {
  for (const distance of WELD_MM) {
    const { positions, triVerts } = weld(geometry, distance / millimeters);
    if (!triVerts.length) return undefined;
    // The calculation tells for each face of the overlap which number the original face had.
    const faceID = Uint32Array.from(
      roughness(positions, triVerts),
      (height) => Math.round(height * millimeters * ROUGH_STEPS) + FACE_OFFSET
    );
    const make = () => {
      try {
        return new Manifold(new Mesh({ numProp: 3, vertProperties: positions, triVerts, faceID }));
      } catch {
        return undefined;
      }
    };
    let solid = make();
    if (solid && solid.volume() < 0) {
      // All faces look inwards.
      solid.delete();
      for (let i = 0; i < triVerts.length; i += 3)
        [triVerts[i + 1], triVerts[i + 2]] = [triVerts[i + 2], triVerts[i + 1]];
      solid = make();
    }
    if (solid && solid.volume() > 0) return solid;
    solid?.delete();
  }
  return undefined;
}

/** Joins corners at the same place. Triangles that shrink to a line are left out. */
export function weld({ positions, indices }: ClashGeometry, distance: number) {
  const count = positions.length / 3;
  const joined = new Uint32Array(count);
  const kept: number[] = [];
  // Cells of twice the distance. Neighbors are looked at too, because a corner can be at a border.
  const cells = new Map<string, number[]>();
  const size = distance * 2;
  for (let v = 0; v < count; v += 1) {
    const [x, y, z] = [positions[v * 3], positions[v * 3 + 1], positions[v * 3 + 2]];
    const cell = [x, y, z].map((value) => Math.floor(value / size));
    const sides = [x, y, z].map((value, i) => (value / size - cell[i] < 0.5 ? -1 : 1));
    let match = -1;
    for (let n = 0; n < 8 && match < 0; n += 1) {
      const key = cell.map((value, i) => value + (n & (1 << i) ? sides[i] : 0)).join();
      match =
        cells
          .get(key)
          ?.find(
            (k) =>
              Math.abs(kept[k * 3] - x) <= distance &&
              Math.abs(kept[k * 3 + 1] - y) <= distance &&
              Math.abs(kept[k * 3 + 2] - z) <= distance
          ) ?? -1;
    }
    if (match < 0) {
      match = kept.length / 3;
      kept.push(x, y, z);
      const key = cell.join();
      const known = cells.get(key);
      if (known) known.push(match);
      else cells.set(key, [match]);
    }
    joined[v] = match;
  }
  const triVerts: number[] = [];
  const corners = indices?.length ?? count;
  for (let i = 0; i + 2 < corners; i += 3) {
    const [a, b, c] = [i, i + 1, i + 2].map((corner) => joined[indices ? indices[corner] : corner]);
    if (a !== b && b !== c && c !== a) triVerts.push(a, b, c);
  }
  return { positions: new Float32Array(kept), triVerts: new Uint32Array(triVerts) };
}

/** Normals of triangles, as long as twice their area. */
function normalsOf(positions: Float32Array, triVerts: Uint32Array) {
  const normals = new Float32Array(triVerts.length);
  const lengths = new Float32Array(triVerts.length / 3);
  for (let t = 0; t < triVerts.length; t += 3) {
    const [a, b, c] = [triVerts[t] * 3, triVerts[t + 1] * 3, triVerts[t + 2] * 3];
    const ux = positions[b] - positions[a];
    const uy = positions[b + 1] - positions[a + 1];
    const uz = positions[b + 2] - positions[a + 2];
    const vx = positions[c] - positions[a];
    const vy = positions[c + 1] - positions[a + 1];
    const vz = positions[c + 2] - positions[a + 2];
    normals[t] = uy * vz - uz * vy;
    normals[t + 1] = uz * vx - ux * vz;
    normals[t + 2] = ux * vy - uy * vx;
    lengths[t / 3] = Math.hypot(normals[t], normals[t + 1], normals[t + 2]);
  }
  return { normals, lengths };
}

/**
 * For each triangle, how far the round shape can be from it. Two equal faces of a circle that meet
 * at an angle show how round it is; the wider the faces, the rougher.
 */
export function roughness(positions: Float32Array, triVerts: Uint32Array): Float32Array {
  const { normals, lengths } = normalsOf(positions, triVerts);
  const result = new Float32Array(lengths.length);
  const corners = positions.length / 3;
  const edges = new Map<number, number>();
  for (let corner = 0; corner < triVerts.length; corner += 1) {
    const t = Math.floor(corner / 3);
    const from = triVerts[corner];
    const to = triVerts[corner % 3 === 2 ? corner - 2 : corner + 1];
    const key = Math.min(from, to) * corners + Math.max(from, to);
    const other = edges.get(key);
    if (other === undefined) {
      edges.set(key, t);
      continue;
    }
    const length = Math.hypot(
      positions[from * 3] - positions[to * 3],
      positions[from * 3 + 1] - positions[to * 3 + 1],
      positions[from * 3 + 2] - positions[to * 3 + 2]
    );
    if (!lengths[t] || !lengths[other] || !length) continue;
    const dot =
      normals[t * 3] * normals[other * 3] +
      normals[t * 3 + 1] * normals[other * 3 + 1] +
      normals[t * 3 + 2] * normals[other * 3 + 2];
    const angle = Math.acos(Math.min(1, Math.max(-1, dot / lengths[t] / lengths[other])));
    if (angle > CURVE_RADIANS) continue;
    // A flat face next to a rounding is wide, but not rough.
    const width = Math.min(lengths[t], lengths[other]) / length;
    const height = (width / 2) * Math.tan(angle / 4);
    result[t] = Math.max(result[t], height);
    result[other] = Math.max(result[other], height);
  }
  return result;
}

type Mat4 = Parameters<Manifold['transform']>[0];
const turnOf = (matrix: number[]) => [0, 1, 2, 4, 5, 6, 8, 9, 10].map((i) => matrix[i]);
const inMillimeters = (matrix: number[], place: number[]): Mat4 =>
  [
    ...matrix.slice(0, 12).map((value, i) => (i % 4 === 3 ? 0 : value * MM)),
    ...place,
    1,
  ] as unknown as Mat4;

/** How much larger the shape is in the model than in its own coordinates. */
function scaleOf(matrix: number[]): number {
  const [a, b, c, d, e, f, g, h, i] = turnOf(matrix);
  return Math.cbrt(Math.abs(a * (e * i - f * h) - b * (d * i - f * g) + c * (d * h - e * g))) || 1;
}

function worldBoxes(geometries: ClashGeometry[], shapes: ClashShape[]): Box[] {
  const own = geometries.map(({ positions }) => {
    const box = emptyBox();
    for (let i = 0; i < positions.length; i += 1) {
      const axis = i % 3;
      if (positions[i] < box.min[axis]) box.min[axis] = positions[i];
      if (positions[i] > box.max[axis]) box.max[axis] = positions[i];
    }
    return box;
  });
  return shapes.map(({ geometry, matrix }) => {
    const box = emptyBox();
    const { min, max } = own[geometry];
    for (let axis = 0; axis < 3; axis += 1) {
      box.min[axis] = matrix[12 + axis];
      box.max[axis] = matrix[12 + axis];
      for (let from = 0; from < 3; from += 1) {
        const ends = [min[from], max[from]].map((value) => value * matrix[from * 4 + axis]);
        box.min[axis] += Math.min(...ends);
        box.max[axis] += Math.max(...ends);
      }
    }
    return box;
  });
}
const emptyBox = (): Box => ({
  min: [Infinity, Infinity, Infinity],
  max: [-Infinity, -Infinity, -Infinity],
});

/** Pairs of boxes that share some space, along the axis on which the model is the longest. */
export function nearPairs(boxes: Box[]): [number, number][] {
  const lengths = [0, 1, 2].map(
    (axis) =>
      boxes.reduce((most, { max }) => Math.max(most, max[axis]), -Infinity) -
      boxes.reduce((least, { min }) => Math.min(least, min[axis]), Infinity)
  );
  const long = lengths.indexOf(Math.max(...lengths));
  const order = boxes
    .map((_, i) => i)
    .filter((i) => boxes[i].min[0] <= boxes[i].max[0])
    .sort((a, b) => boxes[a].min[long] - boxes[b].min[long]);
  const pairs: [number, number][] = [];
  let active: number[] = [];
  order.forEach((i) => {
    active = active.filter((j) => boxes[j].max[long] > boxes[i].min[long]);
    active.forEach((j) => {
      const near = [0, 1, 2].every(
        (axis) => boxes[i].min[axis] < boxes[j].max[axis] && boxes[j].min[axis] < boxes[i].max[axis]
      );
      if (near) pairs.push([j, i]);
    });
    active.push(i);
  });
  return pairs;
}
