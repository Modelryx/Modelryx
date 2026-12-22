import * as THREE from 'three';

/** Models above this size keep flat shading so that opening them stays quick. */
export const SMOOTH_TRIANGLE_LIMIT = 2_000_000;

/**
 * Add smooth normals to a CAD tessellation that has none.
 *
 * CAD workers write positions only, one patch per B-Rep face. Vertices are matched
 * by position, so a cylinder split into patches still shades smoothly, while edges
 * sharper than the crease angle stay crisp. A vertex is duplicated only when its
 * triangles need different normals.
 */
export function withCreasedNormals(
  geometry: THREE.BufferGeometry,
  creaseAngle = THREE.MathUtils.degToRad(32)
): THREE.BufferGeometry {
  const position = geometry.getAttribute('position');
  const vertexCount = position.count;
  const cornerCount = Math.floor((geometry.index?.count ?? vertexCount) / 3) * 3;
  const corner = new Uint32Array(cornerCount);
  for (let c = 0; c < cornerCount; c += 1) corner[c] = geometry.index?.getX(c) ?? c;

  const { group, groupCount } = matchPositions(geometry, position);

  // Unit face normals, plus the angle each triangle spans at each corner. Weighting by
  // that angle keeps the result independent of how a face happens to be triangulated.
  const faceNormal = new Float32Array(cornerCount);
  const weight = new Float32Array(cornerCount);
  const points = [new THREE.Vector3(), new THREE.Vector3(), new THREE.Vector3()];
  const ab = new THREE.Vector3();
  const ac = new THREE.Vector3();
  for (let c = 0; c < cornerCount; c += 3) {
    points.forEach((point, i) => point.fromBufferAttribute(position, corner[c + i]));
    ab.subVectors(points[1], points[0]);
    ac.subVectors(points[2], points[0]);
    ab.cross(ac);
    const area = ab.length();
    if (!(area > 0)) continue;
    ab.divideScalar(area).toArray(faceNormal, c);
    for (let i = 0; i < 3; i += 1) {
      ab.subVectors(points[(i + 1) % 3], points[i]);
      ac.subVectors(points[(i + 2) % 3], points[i]);
      weight[c + i] = ab.angleTo(ac);
    }
  }

  // Corners listed by matched position.
  const start = new Uint32Array(groupCount + 1);
  for (let c = 0; c < cornerCount; c += 1) start[group[corner[c]] + 1] += 1;
  for (let g = 0; g < groupCount; g += 1) start[g + 1] += start[g];
  const cursor = start.slice(0, groupCount);
  const members = new Uint32Array(cornerCount);
  for (let c = 0; c < cornerCount; c += 1) members[cursor[group[corner[c]]]++] = c;

  const cosine = Math.cos(creaseAngle);
  const normals = new Float32Array(vertexCount * 3);
  const assigned = new Uint8Array(vertexCount);
  const extraSource: number[] = [];
  const extraNormals: number[] = [];
  const extrasOf = new Map<number, number[]>();
  const index = new Uint32Array(cornerCount);
  for (let c = 0; c < cornerCount; c += 1) {
    const face = c - (c % 3);
    const fx = faceNormal[face];
    const fy = faceNormal[face + 1];
    const fz = faceNormal[face + 2];
    const g = group[corner[c]];
    let x = 0;
    let y = 0;
    let z = 0;
    for (let m = start[g]; m < start[g + 1]; m += 1) {
      const other = members[m];
      const f = other - (other % 3);
      if (fx * faceNormal[f] + fy * faceNormal[f + 1] + fz * faceNormal[f + 2] < cosine) continue;
      x += faceNormal[f] * weight[other];
      y += faceNormal[f + 1] * weight[other];
      z += faceNormal[f + 2] * weight[other];
    }
    const length = Math.hypot(x, y, z);
    if (length > 0) {
      x /= length;
      y /= length;
      z /= length;
    } else {
      x = fx;
      y = fy;
      z = fz;
    }

    const vertex = corner[c];
    if (!assigned[vertex]) {
      assigned[vertex] = 1;
      normals.set([x, y, z], vertex * 3);
      index[c] = vertex;
      continue;
    }
    const same = (values: ArrayLike<number>, at: number) =>
      x * values[at] + y * values[at + 1] + z * values[at + 2] > 0.9999;
    if (same(normals, vertex * 3)) {
      index[c] = vertex;
      continue;
    }
    const extras = extrasOf.get(vertex) ?? [];
    let extra = extras.find((candidate) => same(extraNormals, candidate * 3));
    if (extra === undefined) {
      extra = extraSource.length;
      extraSource.push(vertex);
      extraNormals.push(x, y, z);
      extras.push(extra);
      extrasOf.set(vertex, extras);
    }
    index[c] = vertexCount + extra;
  }

  const result = new THREE.BufferGeometry();
  result.name = geometry.name;
  result.userData = geometry.userData;
  Object.entries(geometry.attributes).forEach(([name, attribute]) => {
    result.setAttribute(name, extendAttribute(attribute, extraSource));
  });
  const allNormals = new Float32Array((vertexCount + extraSource.length) * 3);
  allNormals.set(normals);
  allNormals.set(extraNormals, vertexCount * 3);
  result.setAttribute('normal', new THREE.BufferAttribute(allNormals, 3));
  result.setIndex(new THREE.BufferAttribute(index, 1));
  geometry.groups.forEach(({ start: from, count, materialIndex }) =>
    result.addGroup(from, count, materialIndex)
  );
  return result;
}

/** Give vertices at the same place the same group number. */
function matchPositions(
  geometry: THREE.BufferGeometry,
  position: THREE.BufferAttribute | THREE.InterleavedBufferAttribute
): { group: Uint32Array; groupCount: number } {
  const count = position.count;
  if (!geometry.boundingBox) geometry.computeBoundingBox();
  const box = geometry.boundingBox!;
  const step = Math.max(box.getSize(new THREE.Vector3()).length() * 1e-6, Number.MIN_VALUE);
  const size = 2 ** Math.ceil(Math.log2(Math.max(count, 1) * 2));
  const slots = new Int32Array(size).fill(-1);
  const group = new Uint32Array(count);
  const keys = new Int32Array(count * 3);
  let groupCount = 0;
  for (let v = 0; v < count; v += 1) {
    const x = Math.round((position.getX(v) - box.min.x) / step);
    const y = Math.round((position.getY(v) - box.min.y) / step);
    const z = Math.round((position.getZ(v) - box.min.z) / step);
    let slot =
      (Math.imul(x, 73856093) ^ Math.imul(y, 19349663) ^ Math.imul(z, 83492791)) & (size - 1);
    for (;;) {
      const found = slots[slot];
      if (found < 0) {
        slots[slot] = groupCount;
        keys.set([x, y, z], groupCount * 3);
        group[v] = groupCount;
        groupCount += 1;
        break;
      }
      if (keys[found * 3] === x && keys[found * 3 + 1] === y && keys[found * 3 + 2] === z) {
        group[v] = found;
        break;
      }
      slot = (slot + 1) & (size - 1);
    }
  }
  return { group, groupCount };
}

function extendAttribute(
  attribute: THREE.BufferAttribute | THREE.InterleavedBufferAttribute,
  extraSource: number[]
): THREE.BufferAttribute {
  const { itemSize, normalized, count } = attribute;
  const source =
    attribute instanceof THREE.BufferAttribute ? attribute : (attribute.clone() as never);
  const values = (source as THREE.BufferAttribute).array;
  const Type = values.constructor as new (length: number) => typeof values;
  const extended = new Type((count + extraSource.length) * itemSize);
  extended.set(values.subarray(0, count * itemSize) as never);
  extraSource.forEach((vertex, at) => {
    for (let i = 0; i < itemSize; i += 1)
      extended[(count + at) * itemSize + i] = values[vertex * itemSize + i];
  });
  return new THREE.BufferAttribute(extended, itemSize, normalized);
}
