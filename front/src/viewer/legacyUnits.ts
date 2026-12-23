import * as THREE from 'three';

/**
 * Previews that the STEP worker made before December 2026 hold millimeters where the format uses
 * meters. Older content versions keep such a preview for good, so bring it to the right size here.
 * Newer ones have a node that scales the scene.
 */
export function correctStepUnits(scene: THREE.Object3D): boolean {
  let fromStep = false;
  let scaled = false;
  scene.traverse((object) => {
    const metadata = object.userData?.modelryx;
    fromStep ||= metadata?.partId === 'step-model' || metadata?.occurrenceId === 'step-root';
    scaled ||= object.scale.toArray().every((value) => Math.abs(value - 0.001) < 1e-9);
  });
  if (!fromStep || scaled) return false;
  scene.scale.multiplyScalar(0.001);
  scene.updateMatrixWorld(true);
  return true;
}
