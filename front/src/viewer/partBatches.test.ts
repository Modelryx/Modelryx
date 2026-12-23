import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { merge, PartBatches } from './partBatches';

const model = (count: number, change?: (mesh: THREE.Mesh, i: number) => void) => {
  const root = new THREE.Group();
  for (let i = 0; i < count; i += 1) {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshStandardMaterial());
    mesh.position.x = i;
    change?.(mesh, i);
    root.add(mesh);
  }
  root.updateMatrixWorld(true);
  return root;
};
const batches = () =>
  new PartBatches(new THREE.LineBasicMaterial(), (mesh) => mesh.children[0] as THREE.LineSegments);
const build = (root: THREE.Object3D) => {
  const result = batches();
  result.build(root, (material) => material as THREE.MeshStandardMaterial);
  result.setActive(true);
  return result;
};
const separate = (root: THREE.Object3D) =>
  root.children.filter((mesh) => mesh.layers.test(new THREE.Layers()));

describe('merge', () => {
  it('numbers the vertices of each part and keeps its triangles', () => {
    const box = new THREE.BoxGeometry();
    const loose = new THREE.BoxGeometry().toNonIndexed();
    const result = merge([box, undefined, loose], 1);
    const numbers = result.getAttribute('partNumber');
    expect(result.getAttribute('position').count).toBe(24 + 36);
    expect([numbers.getX(0), numbers.getX(23), numbers.getX(24)]).toEqual([1, 1, 3]);
    expect(result.index!.count).toBe(72);
    expect(result.index!.getX(36)).toBe(24);
  });

  it('turns the triangles of a mirrored part back', () => {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute(
      'position',
      new THREE.Float32BufferAttribute([0, 0, 0, 1, 0, 0, 0, 1, 0], 3)
    );
    expect([...merge([geometry], 1, [true]).index!.array]).toEqual([0, 2, 1]);
  });

  it('keeps byte colors as they are', () => {
    const geometry = new THREE.BoxGeometry();
    const colors = new Uint8Array(24 * 4).fill(200);
    geometry.setAttribute('color', new THREE.BufferAttribute(colors, 4, true));
    const color = merge([geometry, geometry], 1).getAttribute('color');
    expect([color.count, color.normalized]).toEqual([48, true]);
    expect(color.array[100]).toBe(200);
  });
});

describe('part batches', () => {
  it('leaves small models alone', () => {
    const root = model(20);
    expect(build(root).active).toBe(false);
    expect(separate(root)).toHaveLength(20);
  });

  it('merges by finish and still finds every part when picking', () => {
    const root = model(200, (mesh, i) => {
      (mesh.material as THREE.MeshStandardMaterial).color.set(i);
      if (i % 2) (mesh.material as THREE.MeshStandardMaterial).roughness = 0.2;
    });
    const result = build(root);
    expect(result.root.children).toHaveLength(2);
    expect(separate(root)).toHaveLength(0);
    const ray = new THREE.Raycaster(new THREE.Vector3(7, 0, 5), new THREE.Vector3(0, 0, -1));
    ray.layers.enableAll();
    expect(ray.intersectObject(root)[0].object).toBe(root.children[7]);
    result.setActive(false);
    expect(separate(root)).toHaveLength(200);
  });

  it('keeps see-through, textured and very large parts separate', () => {
    const root = model(200, (mesh, i) => {
      const material = mesh.material as THREE.MeshStandardMaterial;
      if (i === 1) material.transparent = true;
      if (i === 2) material.map = new THREE.Texture();
      if (i === 3) mesh.geometry = new THREE.SphereGeometry(1, 300, 200);
    });
    build(root);
    expect(separate(root)).toEqual([1, 2, 3].map((i) => root.children[i]));
  });

  it('draws nothing after it is cleared', () => {
    const root = model(200);
    const result = build(root);
    result.clear();
    expect([result.active, result.root.children.length]).toEqual([false, 0]);
    expect(separate(root)).toHaveLength(200);
  });
});
