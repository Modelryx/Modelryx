import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { correctStepUnits } from './legacyUnits';

/** A box of 80 x 40 x 10, as the STEP worker writes it. */
function preview(metadata: object, scale = 1) {
  const scene = new THREE.Group();
  const node = new THREE.Group();
  node.scale.setScalar(scale);
  const mesh = new THREE.Mesh(new THREE.BoxGeometry(80, 40, 10));
  mesh.userData.modelryx = metadata;
  scene.add(node.add(mesh));
  return scene;
}
const width = (scene: THREE.Object3D) =>
  new THREE.Box3().setFromObject(scene).getSize(new THREE.Vector3()).x;

describe('correctStepUnits', () => {
  it.each([{ partId: 'step-model' }, { occurrenceId: 'step-root', partId: 'Plate' }])(
    'brings an old STEP preview to meters (%o)',
    (metadata) => {
      const scene = preview(metadata);
      expect(correctStepUnits(scene)).toBe(true);
      expect(width(scene)).toBeCloseTo(0.08);
    }
  );

  it('leaves a new STEP preview alone', () => {
    const scene = preview({ partId: 'step-model' }, 0.001);
    expect(correctStepUnits(scene)).toBe(false);
    expect(width(scene)).toBeCloseTo(0.08);
  });

  it('leaves previews from other systems alone, however large', () => {
    const scene = preview({ partId: 'Building', occurrenceId: 'model/1' });
    expect(correctStepUnits(scene)).toBe(false);
    expect(width(scene)).toBeCloseTo(80);
  });
});
