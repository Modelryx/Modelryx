import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { hasAnotherSize, PartFrame } from './pins';

/** A bracket of two boxes, 80 x 40 x 10 mm in all, drawn in millimeters. */
function bracket() {
  const scene = new THREE.Group();
  scene.scale.setScalar(0.001);
  const node = new THREE.Group();
  const box = (x: number) => {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(40, 40, 10));
    mesh.position.x = x;
    node.add(mesh);
    return mesh;
  };
  const meshes = [box(-20), box(20)];
  scene.add(node);
  scene.updateMatrixWorld(true);
  return { scene, node, meshes };
}
const near = (point: THREE.Vector3, expected: number[]) =>
  point.toArray().forEach((value, i) => expect(value).toBeCloseTo(expected[i], 7));

describe('PartFrame', () => {
  it('finds a place again', () => {
    const { node, meshes } = bracket();
    const frame = new PartFrame(meshes, node);
    const point = new THREE.Vector3(0.02, -0.02, 0.005);
    const place = frame.placeOf(point);
    expect(place).toEqual({ position: [0.75, 0, 1], size: [0.08, 0.04, 0.01] });
    near(frame.pointOf(place), point.toArray());
  });

  it('follows a part that is moved and turned', () => {
    const { scene, node, meshes } = bracket();
    const place = new PartFrame(meshes, node).placeOf(new THREE.Vector3(0.04, 0, 0));
    node.position.set(100, 0, 0);
    node.rotation.z = Math.PI / 2;
    // An exploded view moves the bodies, not their node.
    meshes.forEach((mesh) => (mesh.position.z += 50));
    scene.updateMatrixWorld(true);
    near(new PartFrame(meshes, node).pointOf(place), [0.1, 0.04, 0.05]);
  });

  it('fits a preview in another unit', () => {
    const { scene, node, meshes } = bracket();
    const place = new PartFrame(meshes, node).placeOf(new THREE.Vector3(0.04, 0.02, 0));
    scene.scale.setScalar(1);
    scene.updateMatrixWorld(true);
    near(new PartFrame(meshes, node).pointOf(place), [40, 20, 0]);
  });

  it('keeps places inside the part and copes with flat parts', () => {
    const node = new THREE.Group();
    const flat = new THREE.Mesh(new THREE.PlaneGeometry(2, 2));
    node.add(flat);
    node.updateMatrixWorld(true);
    const frame = new PartFrame([flat], node);
    const place = frame.placeOf(new THREE.Vector3(5, 0, 0));
    expect(place).toEqual({ position: [1, 0.5, 0], size: [2, 2, 0] });
    near(frame.pointOf(place), [1, 0, 0]);
  });
});

describe('hasAnotherSize', () => {
  it('ignores what comes from the detail of a preview', () => {
    expect(hasAnotherSize([0.08, 0.04, 0.01], [0.0804, 0.04, 0.0105])).toBe(false);
    expect(hasAnotherSize([0.08, 0.04, 0.01], [0.085, 0.04, 0.01])).toBe(true);
  });
});
