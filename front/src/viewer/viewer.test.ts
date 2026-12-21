import * as THREE from 'three';
import { beforeEach, expect, it } from 'vitest';
import { framingDistance, viewDirection } from './camera';
import { withCreasedNormals } from './normals';
import { defaultUpAxis, readUpAxis, saveUpAxis } from './upAxisPreference';

const positionsOnly = (source: THREE.BufferGeometry) => {
  const geometry = source.index ? source.toNonIndexed() : source;
  geometry.deleteAttribute('normal');
  geometry.deleteAttribute('uv');
  return geometry;
};

beforeEach(() => localStorage.clear());

it('smooths a curved wall across separate patches and keeps its rim sharp', () => {
  const geometry = withCreasedNormals(positionsOnly(new THREE.CylinderGeometry(1, 1, 2, 24)));
  const position = geometry.getAttribute('position');
  const normal = geometry.getAttribute('normal');
  let wall = 0;
  let cap = 0;
  for (let i = 0; i < position.count; i += 1) {
    const n = new THREE.Vector3().fromBufferAttribute(normal, i);
    expect(n.length()).toBeCloseTo(1, 4);
    if (Math.abs(n.y) > 0.5) {
      expect(Math.abs(n.y)).toBeCloseTo(1, 4);
      cap += 1;
    } else {
      const outward = new THREE.Vector3(position.getX(i), 0, position.getZ(i)).normalize();
      expect(n.dot(outward)).toBeGreaterThan(0.999);
      wall += 1;
    }
  }
  expect(wall).toBeGreaterThan(0);
  expect(cap).toBeGreaterThan(0);
});

it('splits only the shared vertices that need more than one normal', () => {
  const box = new THREE.BufferGeometry();
  const corners = [0, 1, 2, 3, 4, 5, 6, 7].flatMap((i) => [i & 1, (i >> 1) & 1, (i >> 2) & 1]);
  box.setAttribute('position', new THREE.Float32BufferAttribute(corners, 3));
  box.setAttribute(
    'color',
    new THREE.Uint8BufferAttribute(
      corners.map((value) => value * 255),
      3,
      true
    )
  );
  box.setIndex([
    0, 2, 1, 1, 2, 3, 4, 5, 6, 5, 7, 6, 0, 1, 4, 1, 5, 4, 2, 6, 3, 3, 6, 7, 0, 4, 2, 2, 4, 6, 1, 3,
    5, 3, 7, 5,
  ]);
  const result = withCreasedNormals(box);
  expect(result.getAttribute('position').count).toBe(24);
  expect(result.index!.count).toBe(36);
  const color = result.getAttribute('color');
  const position = result.getAttribute('position');
  for (let i = 0; i < color.count; i += 1) expect(color.getX(i)).toBe(position.getX(i));
});

it('ignores triangles with no area', () => {
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute(
    'position',
    new THREE.Float32BufferAttribute([0, 0, 0, 1, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 1, 0, 0], 3)
  );
  const normal = withCreasedNormals(geometry).getAttribute('normal');
  expect([normal.getX(0), normal.getY(0), normal.getZ(0)]).toEqual([0, 0, 1]);
  expect(Array.from(normal.array).every(Number.isFinite)).toBe(true);
});

it.each([
  [30, 1.6],
  [30, 0.5],
  [1.5, 1.6],
])('frames the whole box with a %s degree lens at aspect %s', (fov, aspect) => {
  const box = new THREE.Box3(new THREE.Vector3(-4, -1, -0.5), new THREE.Vector3(4, 1, 0.5));
  const up = new THREE.Vector3(0, 0, 1);
  const direction = viewDirection('iso', 'z');
  const camera = new THREE.PerspectiveCamera(fov, aspect, 0.01, 1e5);
  camera.up.copy(up);
  camera.position.copy(direction).multiplyScalar(framingDistance(box, direction, up, fov, aspect));
  camera.lookAt(0, 0, 0);
  camera.updateMatrixWorld();
  let reach = 0;
  for (let i = 0; i < 8; i += 1) {
    const p = new THREE.Vector3(i & 1 ? 4 : -4, i & 2 ? 1 : -1, i & 4 ? 0.5 : -0.5).project(camera);
    reach = Math.max(reach, Math.abs(p.x), Math.abs(p.y));
  }
  expect(reach).toBeLessThan(1);
  expect(reach).toBeGreaterThan(0.7);
});

it('looks at the top and front of a model for either up axis', () => {
  expect(viewDirection('top', 'z').z).toBe(1);
  expect(viewDirection('front', 'z').y).toBe(-1);
  expect(viewDirection('top', 'y').toArray()).toEqual([0, 1, 0]);
  expect(viewDirection('front', 'y').z).toBe(1);
});

it('chooses the up axis by CAD system and remembers a change', () => {
  expect(defaultUpAxis('Inventor')).toBe('y');
  expect(defaultUpAxis('SOLIDWORKS')).toBe('y');
  expect(defaultUpAxis('FreeCAD')).toBe('z');
  expect(defaultUpAxis(undefined)).toBe('z');
  saveUpAxis('Inventor', 'z');
  expect(readUpAxis('inventor')).toBe('z');
  expect(readUpAxis('FreeCAD')).toBe('z');
});
