import * as THREE from 'three';
import type { ModelryxBom, ModelryxMetadata } from './types';

/**
 * A converter can write a single part as one shape without an occurrence ID, while the structure
 * names that part. The shape then belongs to the only part there is. Binds it, so that it can be
 * selected, hidden and fitted, and tells whether anything changed.
 */
export function bindSinglePart(root: THREE.Object3D, bom: ModelryxBom): boolean {
  const ids = new Set(bom.items.map((item) => item.occurrenceId));
  const tops = bom.items.filter(
    (item) =>
      item.nodeType !== 'joint' && !(item.parentOccurrenceId && ids.has(item.parentOccurrenceId))
  );
  const [part] = tops;
  if (tops.length !== 1 || part.nodeType === 'assembly') return false;
  if (part.renderOccurrenceId || part.renderOccurrenceIds?.length) return false;

  const described: THREE.Object3D[] = [];
  const plain: THREE.Mesh[] = [];
  let identified = false;
  const visit = (object: THREE.Object3D, inherited: boolean): void => {
    const metadata = object.userData?.modelryx as Partial<ModelryxMetadata> | undefined;
    const own = typeof metadata?.partId === 'string';
    if (metadata?.occurrenceId) identified = true;
    if (own) described.push(object);
    else if (!inherited && object instanceof THREE.Mesh) plain.push(object);
    object.children.forEach((child) => visit(child, inherited || own));
  };
  visit(root, false);
  if (identified || (!described.length && !plain.length)) return false;

  const { occurrenceId, partId } = part;
  // The part ID of the shape stays, because saved notes can name it.
  described.forEach((object) => {
    object.userData.modelryx = { ...object.userData.modelryx, occurrenceId };
  });
  plain.forEach((mesh) => {
    mesh.userData.modelryx = { partId, occurrenceId };
  });
  return true;
}
