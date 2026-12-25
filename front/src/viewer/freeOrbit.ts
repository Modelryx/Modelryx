import * as THREE from 'three';
import { toUpAxis } from './camera';
import type { UpAxis } from './types';

/** Dragging across the height of the picture is one full turn. */
const FULL_TURN = 2 * Math.PI;
/** A hand is not quite still during a click. Farther than this, it is a drag. */
const CLICK_PIXELS = 5;

const isDrag = (
  from: { x: number; y: number },
  { clientX, clientY }: Pick<PointerEvent, 'clientX' | 'clientY'>
): boolean => Math.hypot(clientX - from.x, clientY - from.y) > CLICK_PIXELS;

/**
 * Turns the camera around the target by a drag on the screen: sideways around the vertical of the
 * screen, up and down around its horizontal. There is no end stop, so the model can be turned
 * over and on. `camera.up` follows, and stays the upper side of the screen.
 */
export function orbitBy(
  camera: THREE.Camera,
  target: THREE.Vector3,
  pixels: { x: number; y: number },
  height: number
): void {
  const distance = Math.hypot(pixels.x, pixels.y);
  if (!distance || !(height > 0)) return;
  const axis = new THREE.Vector3(-pixels.y, -pixels.x, 0)
    .divideScalar(distance)
    .applyQuaternion(camera.quaternion);
  const turn = new THREE.Quaternion().setFromAxisAngle(axis, (FULL_TURN * distance) / height);
  camera.position.sub(target).applyQuaternion(turn).add(target);
  camera.quaternion.premultiply(turn).normalize();
  camera.up.set(0, 1, 0).applyQuaternion(camera.quaternion);
}

/** The upper side of the screen if the model stands upright, seen from this direction. */
export function uprightTop(direction: THREE.Vector3, upAxis: UpAxis): THREE.Vector3 {
  const back = direction.clone().normalize();
  const up = toUpAxis(new THREE.Vector3(0, 1, 0), upAxis);
  const top = up.clone().addScaledVector(back, -up.dot(back));
  // Straight from above, the front of the model is at the bottom, and from below at the top. The
  // controls keep the camera 1e-6 beside the axis, and in an older saved view this tells the turn.
  if (top.lengthSq() < 1e-14)
    toUpAxis(top.set(0, 0, 1), upAxis).multiplyScalar(-Math.sign(up.dot(back)));
  return top.normalize();
}

/** Tells a click of the left button, or a tap, from a drag. */
export class ClickWatch {
  private pressedAt: { x: number; y: number } | undefined;

  press({ button, isPrimary, clientX, clientY }: PointerEvent): void {
    // A second finger means moving or zooming.
    this.pressedAt = button === 0 && isPrimary ? { x: clientX, y: clientY } : undefined;
  }
  /** A drag that comes back to where it began is no click either. */
  move(event: PointerEvent): void {
    if (this.pressedAt && isDrag(this.pressedAt, event)) this.pressedAt = undefined;
  }
  /** Whether this ends a click. */
  release(event: PointerEvent): boolean {
    this.move(event);
    const clicked = !!this.pressedAt && event.button === 0;
    this.pressedAt = undefined;
    return clicked;
  }
  cancel(): void {
    this.pressedAt = undefined;
  }
}

/** Listens for drags that turn the model, and hands on the way in pixels. */
export class OrbitDrag {
  private readonly pressed = new Map<number, { x: number; y: number; turning: boolean }>();

  constructor(
    private readonly element: HTMLElement,
    private readonly turn: (pixels: { x: number; y: number }) => void
  ) {
    element.addEventListener('pointerdown', this.press);
    element.addEventListener('pointermove', this.move);
    element.addEventListener('pointerup', this.release);
    element.addEventListener('pointercancel', this.release);
    element.addEventListener('mousedown', this.keepPageStill);
  }

  dispose(): void {
    this.element.removeEventListener('pointerdown', this.press);
    this.element.removeEventListener('pointermove', this.move);
    this.element.removeEventListener('pointerup', this.release);
    this.element.removeEventListener('pointercancel', this.release);
    this.element.removeEventListener('mousedown', this.keepPageStill);
    this.pressed.clear();
  }

  private press = (event: PointerEvent): void => {
    if (event.pointerType !== 'touch') {
      // With a key held, the buttons change places: the left one moves and the right one turns.
      const swapped = event.ctrlKey || event.metaKey || event.shiftKey;
      if (swapped ? event.button !== 2 : event.button !== 0 && event.button !== 1) return;
    }
    this.pressed.set(event.pointerId, { x: event.clientX, y: event.clientY, turning: false });
  };

  private move = (event: PointerEvent): void => {
    const last = this.pressed.get(event.pointerId);
    if (!last) return;
    // A click must not turn the model a little. The turn starts from here, without a jump.
    const starts = !last.turning && isDrag(last, event);
    if (!last.turning && !starts) return;
    last.turning = true;
    const pixels = starts
      ? { x: 0, y: 0 }
      : { x: event.clientX - last.x, y: event.clientY - last.y };
    last.x = event.clientX;
    last.y = event.clientY;
    // Two fingers move and zoom.
    if (this.pressed.size === 1 && (pixels.x || pixels.y)) this.turn(pixels);
  };

  private release = (event: PointerEvent): void => {
    this.pressed.delete(event.pointerId);
  };

  /** The middle button would start the browser's own scrolling. */
  private keepPageStill = (event: MouseEvent): void => {
    if (event.button === 1) event.preventDefault();
  };
}
