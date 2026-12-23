import * as THREE from 'three';

type Values = THREE.TypedArray;
interface EdgeShape {
  position: THREE.BufferAttribute;
  index: Values | undefined;
  edges: THREE.BufferGeometry;
}

const sameValues = (a: Values | undefined, b: Values | undefined): boolean => {
  if (a === b) return true;
  if (!a || !b || a.length !== b.length || a.constructor !== b.constructor) return false;
  for (let i = 0; i < a.length; i += 1) if (a[i] !== b[i]) return false;
  return true;
};

/**
 * Finds the visible edges of meshes. Finding them is slow, and an assembly often has the same
 * bolt or bracket many times, so meshes with exactly the same triangles share the result.
 */
export class EdgeShapes {
  private readonly shapes = new Map<number, EdgeShape[]>();

  find(geometry: THREE.BufferGeometry, angle: number): THREE.BufferGeometry {
    const position = geometry.getAttribute('position');
    const index = geometry.index?.array;
    if (!(position instanceof THREE.BufferAttribute))
      return new THREE.EdgesGeometry(geometry, angle);
    const values = position.array;
    let key = values.length ^ angle;
    // A sample is enough here, because everything is compared below.
    const step = Math.max(1, Math.floor(values.length / 300));
    for (let i = 0; i < values.length; i += step)
      key = (Math.imul(key, 31) + Math.round(values[i] * 1e6)) | 0;
    const known = this.shapes.get(key) ?? [];
    const match = known.find(
      (shape) =>
        shape.position.normalized === position.normalized &&
        sameValues(shape.position.array, values) &&
        sameValues(shape.index, index)
    );
    if (match) return match.edges;
    const edges = new THREE.EdgesGeometry(geometry, angle);
    known.push({ position, index, edges });
    this.shapes.set(key, known);
    return edges;
  }

  clear(): void {
    this.shapes.clear();
  }
}
