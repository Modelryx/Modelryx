import * as THREE from 'three';
import type { Projection, StandardView, UpAxis } from './types';
import { turnUp } from './upAxis';

/**
 * Parallel projection uses a very narrow lens from far away instead of a second camera
 * type. The difference is not visible, and orbit, zoom, picking and measuring all keep
 * working in one way.
 */
export const FIELD_OF_VIEW: Record<Projection, number> = { perspective: 30, parallel: 1.5 };

const Y_UP_VIEWS: Record<StandardView, [number, number, number]> = {
  front: [0, 0, 1],
  back: [0, 0, -1],
  left: [-1, 0, 0],
  right: [1, 0, 0],
  top: [0, 1, 0],
  bottom: [0, -1, 0],
  iso: [1, 0.8, 1],
};

/** Convert a direction written for a Y-up model to the model's own up axis. */
export function toUpAxis(vector: THREE.Vector3, up: UpAxis): THREE.Vector3 {
  return vector.set(...turnUp([vector.x, vector.y, vector.z], up));
}

export function viewDirection(view: StandardView, up: UpAxis): THREE.Vector3 {
  return toUpAxis(new THREE.Vector3(...Y_UP_VIEWS[view]), up).normalize();
}

/** Smallest distance from the box centre at which the whole box is in the picture. */
export function framingDistance(
  box: THREE.Box3,
  direction: THREE.Vector3,
  up: THREE.Vector3,
  fov: number,
  aspect: number,
  margin = 1.18
): number {
  const back = direction.clone().normalize();
  const right = new THREE.Vector3().crossVectors(up, back);
  if (right.lengthSq() < 1e-6) right.set(1, 0, 0);
  right.normalize();
  const above = new THREE.Vector3().crossVectors(back, right);
  const tangent = Math.tan(THREE.MathUtils.degToRad(fov / 2)) / margin;
  const half = box.getSize(new THREE.Vector3()).multiplyScalar(0.5);
  const corner = new THREE.Vector3();
  let distance = 0;
  for (let i = 0; i < 8; i += 1) {
    corner.set(i & 1 ? half.x : -half.x, i & 2 ? half.y : -half.y, i & 4 ? half.z : -half.z);
    distance = Math.max(
      distance,
      corner.dot(back) +
        Math.max(Math.abs(corner.dot(right)) / aspect, Math.abs(corner.dot(above))) / tangent
    );
  }
  return distance;
}
