import * as THREE from 'three';

type Vector = [number, number, number];

/** A place on a part that also fits a moved, rescaled or somewhat changed part. */
export interface PartPlace {
  /** Share of the part's box along the part's own axes, from 0 to 1. */
  position: Vector;
  /** Size of that box in meters, to notice that the part has another size now. */
  size: Vector;
}

/** Something to mark on a part. */
export interface ModelPin {
  id: string;
  occurrenceId: string;
  place: PartPlace;
}

/**
 * `covered`: behind something else. `hidden`: the part is hidden or cut away here, or outside the
 * picture. `missing`: this model does not have the part.
 */
export type PinState = 'shown' | 'covered' | 'hidden' | 'missing';

export interface PinPosition {
  id: string;
  /** Pixels from the top left of the picture. */
  x: number;
  y: number;
  state: PinState;
}

/** For models without part IDs: the place is on the model as a whole. */
export const WHOLE_MODEL = '*';

const round = (value: number, digits: number) => Number(value.toFixed(digits));

/** The box around a part along its own axes. The part can be turned or moved in the scene. */
export class PartFrame {
  private readonly toScene: THREE.Matrix4;
  private readonly toPart: THREE.Matrix4;
  private readonly box = new THREE.Box3();

  /** `node` has the part's axes. The matrices in the scene must be up to date. */
  constructor(meshes: THREE.Mesh[], node: THREE.Object3D) {
    this.toScene = node.matrixWorld.clone();
    this.toPart = this.toScene.clone().invert();
    meshes.forEach((mesh) => {
      if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox();
      this.box.union(
        mesh.geometry
          .boundingBox!.clone()
          .applyMatrix4(new THREE.Matrix4().multiplyMatrices(this.toPart, mesh.matrixWorld))
      );
    });
  }

  /** Size in the scene, in meters. */
  get size(): Vector {
    const size = this.box.getSize(new THREE.Vector3());
    const scale = new THREE.Vector3().setFromMatrixScale(this.toScene);
    return size
      .multiply(scale)
      .toArray()
      .map((length) => round(Math.abs(length), 7)) as Vector;
  }

  placeOf(point: THREE.Vector3): PartPlace {
    const inPart = point.clone().applyMatrix4(this.toPart);
    const size = this.box.getSize(new THREE.Vector3());
    const share = inPart
      .sub(this.box.min)
      .toArray()
      .map((offset, i) => {
        const length = size.getComponent(i);
        return length > 0 ? round(THREE.MathUtils.clamp(offset / length, 0, 1), 6) : 0;
      });
    return { position: share as Vector, size: this.size };
  }

  pointOf({ position }: PartPlace): THREE.Vector3 {
    return this.box
      .getSize(new THREE.Vector3())
      .multiply(new THREE.Vector3(...position))
      .add(this.box.min)
      .applyMatrix4(this.toScene);
  }
}

/**
 * Whether a part has another size than when a place on it was chosen. Previews of the same part
 * that were made with different detail differ a little, so small differences do not count.
 */
export function hasAnotherSize(before: Vector, now: Vector): boolean {
  const limit = Math.max(0.0006, 0.01 * Math.max(...before, ...now));
  return before.some((length, i) => Math.abs(length - now[i]) > limit);
}
