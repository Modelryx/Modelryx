import * as THREE from 'three';
import { beforeEach, describe, expect, it } from 'vitest';
import { AnnotationLayer } from './annotations';

const geometry = (points: number[], index: number[]) => {
  const result = new THREE.BufferGeometry();
  result.setAttribute('position', new THREE.Float32BufferAttribute(points, 3));
  return result.setIndex(index);
};

/** Like a loaded `pmi.glb`: a scene in millimeters below a node that scales to meters. */
function scene() {
  const root = new THREE.Group();
  root.scale.setScalar(0.001);
  const add = (id: string, normal: number[] | undefined, at: number) => {
    const node = new THREE.Group();
    node.userData = {
      modelryx: { picture: id, ...(normal && { normal, right: [1, 0, 0] }) },
    };
    node.add(
      new THREE.LineSegments(geometry([0, 0, at, 100, 0, at], [0, 1])),
      new THREE.Mesh(geometry([100, 0, at, 110, 0, at, 100, 10, at], [0, 1, 2]))
    );
    root.add(node);
  };
  add('top', [0, 0, 1], 20);
  add('bottom', [0, 0, -1], 0);
  add('any', undefined, 40);
  const face = new THREE.Mesh(geometry([0, 0, 0, 30, 0, 0, 0, 30, 0], [0, 1, 2]));
  face.userData = { modelryx: { faces: 'pmi-1' } };
  root.add(face);
  return new THREE.Group().add(root);
}

const camera = (x: number, y: number, z: number) => {
  const result = new THREE.PerspectiveCamera(30, 1, 0.001, 10);
  if (!x && !y) result.up.set(0, 1, 0);
  result.position.set(x, y, z);
  result.lookAt(0, 0, 0);
  result.updateMatrixWorld();
  return result;
};

describe('annotations on the model', () => {
  let layer: AnnotationLayer;
  const visible = () =>
    layer.root.visible ? layer.root.children.filter((c) => c.visible && c.children.length) : [];
  beforeEach(() => {
    layer = new AnnotationLayer();
    layer.load(scene());
  });

  it('shows only what can be read from here', () => {
    expect(visible()).toHaveLength(0);
    layer.show(['top', 'bottom', 'any']);
    layer.update(camera(0, 0, 1));
    expect(visible()).toHaveLength(2);
    // From the side, only the one that does not say how it is read.
    layer.update(camera(1, 0, 0.02));
    expect(visible()).toHaveLength(1);
    layer.show(['bottom']);
    layer.update(camera(0, 0, 1));
    expect(visible()).toHaveLength(0);
    layer.update(camera(0, 0, -1));
    expect(visible()).toHaveLength(1);
    layer.show([]);
    expect(layer.root.visible).toBe(false);
  });

  it('knows its size in meters, and where to look from', () => {
    layer.show(['top']);
    const { min, max } = layer.bounds();
    expect([...min.toArray(), ...max.toArray()].map((n) => Number(n.toFixed(6)))).toEqual([
      0, 0, 0.02, 0.11, 0.01, 0.02,
    ]);
    const target = layer.target({ id: 'pmi-1', picture: 'top' })!;
    expect(target.direction!.toArray()).toEqual([0, 0, 1]);
    expect(target.textUp!.toArray()).toEqual([0, 1, 0]);
    // The faces belong to it as well.
    expect(target.box.min.z).toBeCloseTo(0, 6);
    expect(target.box.max.z).toBeCloseTo(0.02, 6);
    // Without a picture there are only the faces, and without both nothing.
    expect(layer.target({ id: 'pmi-1' })!.direction).toBeUndefined();
    expect(layer.target({ id: 'pmi-2' })).toBeUndefined();
  });

  it('marks an annotation, also one that is not shown', () => {
    layer.select({ id: 'pmi-1', picture: 'bottom' });
    layer.update(camera(0, 0, -1));
    // Its picture and its face.
    expect(visible()).toHaveLength(2);
    layer.select(undefined);
    layer.update(camera(0, 0, -1));
    expect(visible()).toHaveLength(0);
  });

  it('is hidden while the model is exploded, and comes back', () => {
    layer.show(['any']);
    layer.setAssembled(false);
    expect(layer.root.visible).toBe(false);
    expect(layer.bounds().isEmpty()).toBe(true);
    layer.show(['any', 'top']);
    expect(layer.root.visible).toBe(false);
    layer.setAssembled(true);
    expect(layer.root.visible).toBe(true);
  });

  it('finds the picture near a click', () => {
    layer.show(['top', 'bottom']);
    const from = camera(0, 0, 1);
    layer.update(from);
    const size = new THREE.Vector2(500, 500);
    const at = (x: number, y: number, z = 0.02) => {
      const place = new THREE.Vector3(x, y, z).project(from);
      return new THREE.Vector2((place.x * 0.5 + 0.5) * 500, (0.5 - place.y * 0.5) * 500);
    };
    const find = (pointer: THREE.Vector2) => layer.nearest(pointer, from, size, 6);
    const hit = find(at(0.05, 0).add(new THREE.Vector2(0, 4)))!;
    expect(hit.picture).toBe('top');
    expect(hit.point.x).toBeCloseTo(0.05, 3);
    expect(hit.point.z).toBeCloseTo(0.02, 5);
    expect(find(at(0.05, 0).add(new THREE.Vector2(0, 9)))).toBeUndefined();
    expect(find(at(-0.1, -0.1))).toBeUndefined();
  });

  it('forgets everything with the model', () => {
    layer.show(['top']);
    layer.clear();
    layer.show(['top']);
    expect(layer.bounds().isEmpty()).toBe(true);
    expect(layer.target({ id: 'pmi-1', picture: 'top' })).toBeUndefined();
  });
});
