import * as THREE from 'three';
import { describe, expect, it } from 'vitest';
import { EdgeShapes } from './edgeShapes';

describe('EdgeShapes', () => {
  it('shares the edges of parts with the same triangles', () => {
    const shapes = new EdgeShapes();
    const first = shapes.find(new THREE.BoxGeometry(1, 2, 3), 20);
    expect(first.getAttribute('position').count).toBe(24);
    expect(shapes.find(new THREE.BoxGeometry(1, 2, 3), 20)).toBe(first);
    expect(shapes.find(new THREE.BoxGeometry(1, 2, 3.00001), 20)).not.toBe(first);
  });

  it('keeps parts apart that differ only in their triangles', () => {
    const shapes = new EdgeShapes();
    const box = new THREE.BoxGeometry(1, 1, 1);
    const open = box.clone();
    open.setIndex([...box.index!.array].slice(6));
    expect(shapes.find(open, 20)).not.toBe(shapes.find(box, 20));
  });

  it('finds edges again after clearing', () => {
    const shapes = new EdgeShapes();
    const first = shapes.find(new THREE.BoxGeometry(), 20);
    shapes.clear();
    expect(shapes.find(new THREE.BoxGeometry(), 20)).not.toBe(first);
  });
});
