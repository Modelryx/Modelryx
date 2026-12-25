import * as THREE from 'three';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import { expect, it, vi } from 'vitest';
import { viewDirection } from './camera';
import { ClickWatch, orbitBy, OrbitDrag, uprightTop } from './freeOrbit';
import type { StandardView, UpAxis } from './types';

const HEIGHT = 720;
const lookingFrom = (view: StandardView, upAxis: UpAxis = 'z') => {
  const camera = new THREE.PerspectiveCamera(30, 1, 0.1, 100);
  const target = new THREE.Vector3(1, 2, 3);
  const direction = viewDirection(view, upAxis);
  camera.position.copy(direction).multiplyScalar(5).add(target);
  camera.up.copy(uprightTop(direction, upAxis));
  camera.lookAt(target);
  return { camera, target };
};
const top = (camera: THREE.Camera) => new THREE.Vector3(0, 1, 0).applyQuaternion(camera.quaternion);

it.each([
  { x: 0, y: 2 },
  { x: 0, y: -2 },
  { x: 2, y: 0 },
  { x: 1.2, y: -1.6 },
])('turns on and on without a stop or a jump, dragging by $x, $y', (pixels) => {
  const { camera, target } = lookingFrom('iso');
  // As in the viewer, where the controls still move and zoom, and place the camera on each frame.
  const controls = new OrbitControls(camera, document.createElement('div'));
  controls.enableRotate = false;
  controls.target.copy(target);
  controls.update();
  const start = camera.quaternion.clone();
  const before = camera.quaternion.clone();
  // Each step is one degree: two full turns, over both poles.
  for (let i = 0; i < 720; i += 1) {
    orbitBy(camera, target, pixels, HEIGHT);
    controls.update();
    expect(THREE.MathUtils.radToDeg(before.angleTo(camera.quaternion))).toBeCloseTo(1, 2);
    expect(camera.position.distanceTo(target)).toBeCloseTo(5, 6);
    before.copy(camera.quaternion);
  }
  expect(start.angleTo(camera.quaternion)).toBeLessThan(1e-3);
  controls.dispose();
});

it('puts the model on its head after half a turn', () => {
  const { camera, target } = lookingFrom('front');
  orbitBy(camera, target, { x: 0, y: HEIGHT / 2 }, HEIGHT);
  expect(top(camera).z).toBeCloseTo(-1);
  const direction = camera.position.clone().sub(target).normalize();
  expect(direction.dot(viewDirection('back', 'z'))).toBeCloseTo(1);
});

it('moves the side that faces the user along with the pointer', () => {
  const nearSide = (pixels: { x: number; y: number }) => {
    const { camera, target } = lookingFrom('front');
    const point = camera.position.clone().sub(target).multiplyScalar(0.1).add(target);
    orbitBy(camera, target, pixels, HEIGHT);
    camera.updateMatrixWorld();
    return point.project(camera);
  };
  expect(nearSide({ x: 20, y: 0 }).x).toBeGreaterThan(0);
  expect(nearSide({ x: 0, y: 20 }).y).toBeLessThan(0);
});

it.each(['z', 'y', '-x'] as UpAxis[])('knows the upright picture from every side, %s up', (up) => {
  const sides: Array<[StandardView, StandardView, StandardView]> = [
    ['front', 'top', 'right'],
    ['back', 'top', 'left'],
    ['left', 'top', 'front'],
    ['right', 'top', 'back'],
    ['top', 'back', 'right'],
    ['bottom', 'front', 'right'],
  ];
  sides.forEach(([view, above, right]) => {
    const back = viewDirection(view, up);
    const upper = uprightTop(back, up);
    expect(upper.distanceTo(viewDirection(above, up))).toBeLessThan(1e-9);
    const beside = new THREE.Vector3().crossVectors(upper, back);
    expect(beside.distanceTo(viewDirection(right, up))).toBeLessThan(1e-9);
  });
  const iso = viewDirection('iso', up);
  expect(uprightTop(iso, up).dot(iso)).toBeCloseTo(0);
  expect(uprightTop(iso, up).dot(viewDirection('top', up))).toBeGreaterThan(0.5);
});

it('turns with the left and the middle button, and one finger', () => {
  const element = document.createElement('div');
  const turn = vi.fn();
  const drag = new OrbitDrag(element, turn);
  const send = (type: string, init: PointerEventInit) =>
    element.dispatchEvent(
      Object.defineProperties(new MouseEvent(type, init), {
        pointerId: { value: init.pointerId ?? 1 },
        pointerType: { value: init.pointerType ?? 'mouse' },
      })
    );
  const turnsOf = (init: PointerEventInit) => {
    turn.mockClear();
    send('pointerdown', { ...init, clientX: 10, clientY: 10 });
    // Still a click, then a drag that starts without a jump.
    send('pointermove', { ...init, clientX: 13, clientY: 14 });
    send('pointermove', { ...init, clientX: 20, clientY: 10 });
    send('pointermove', { ...init, clientX: 24, clientY: 7 });
    send('pointerup', init);
    send('pointermove', { ...init, clientX: 50, clientY: 50 });
    return turn.mock.calls;
  };
  expect(turnsOf({ button: 0 })).toEqual([[{ x: 4, y: -3 }]]);
  expect(turnsOf({ button: 1 })).toEqual([[{ x: 4, y: -3 }]]);
  expect(turnsOf({ button: 2 })).toEqual([]);
  expect(turnsOf({ button: 0, shiftKey: true })).toEqual([]);
  expect(turnsOf({ button: 2, ctrlKey: true })).toHaveLength(1);

  turn.mockClear();
  send('pointerdown', { pointerType: 'touch', pointerId: 1 });
  send('pointerdown', { pointerType: 'touch', pointerId: 2 });
  send('pointermove', { pointerType: 'touch', pointerId: 1, clientX: 9 });
  expect(turn).not.toHaveBeenCalled();
  send('pointerup', { pointerType: 'touch', pointerId: 2 });
  send('pointermove', { pointerType: 'touch', pointerId: 1, clientX: 12 });
  expect(turn.mock.calls).toEqual([[{ x: 3, y: 0 }]]);
  drag.dispose();
});

it('tells a click from a drag', () => {
  const at = (x: number, y = 0, more: Partial<PointerEvent> = {}) =>
    ({ button: 0, isPrimary: true, clientX: x, clientY: y, ...more }) as PointerEvent;
  const watch = new ClickWatch();
  const clicked = (press: PointerEvent, moves: PointerEvent[], release: PointerEvent) => {
    watch.press(press);
    moves.forEach((move) => watch.move(move));
    return watch.release(release);
  };
  expect(clicked(at(10), [], at(10))).toBe(true);
  expect(clicked(at(10), [at(13, 2)], at(12))).toBe(true);
  expect(clicked(at(10), [at(30)], at(30))).toBe(false);
  // There and back again.
  expect(clicked(at(10), [at(30)], at(10))).toBe(false);
  expect(clicked(at(10, 0, { button: 2 }), [], at(10, 0, { button: 2 }))).toBe(false);
  // Two fingers.
  watch.press(at(10));
  watch.press(at(50, 0, { isPrimary: false }));
  expect(watch.release(at(50, 0, { isPrimary: false }))).toBe(false);
  expect(watch.release(at(10))).toBe(false);
  watch.press(at(10));
  watch.cancel();
  expect(watch.release(at(10))).toBe(false);
});
