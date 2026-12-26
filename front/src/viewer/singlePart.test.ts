import * as THREE from 'three';
import { expect, it } from 'vitest';
import type { ModelryxBom, ModelryxBomItem } from './types';
import { bindSinglePart } from './singlePart';

const item = (occurrenceId: string, extra: Partial<ModelryxBomItem> = {}): ModelryxBomItem => ({
  occurrenceId,
  partId: occurrenceId,
  name: occurrenceId,
  nodeType: 'part',
  ...extra,
});
const structure = (...items: ModelryxBomItem[]): ModelryxBom => ({
  schemaVersion: 1,
  rootOccurrenceId: items[0].occurrenceId,
  items,
});
const model = (...metadata: Array<object | undefined>) => {
  const root = new THREE.Group();
  metadata.forEach((modelryx) => {
    const mesh = new THREE.Mesh();
    if (modelryx) mesh.userData.modelryx = modelryx;
    root.add(mesh);
  });
  return root;
};
const bound = (root: THREE.Object3D) => root.children.map((child) => child.userData.modelryx);

it('binds the shape of an Inventor part to its structure item', () => {
  const root = model({ partId: 'step-model', edgeSegments: [1, 2] });
  expect(bindSinglePart(root, structure(item('inventor-root')))).toBe(true);
  expect(bound(root)).toEqual([
    { partId: 'step-model', edgeSegments: [1, 2], occurrenceId: 'inventor-root' },
  ]);
  expect(bindSinglePart(root, structure(item('inventor-root')))).toBe(false);
});

it('binds a STEP part whose parent is not in the structure', () => {
  const root = model({ partId: 'step-model' });
  const part = item('step-model', { parentOccurrenceId: 'step-root' });
  expect(bindSinglePart(root, structure(part))).toBe(true);
  expect(bound(root)[0].occurrenceId).toBe('step-model');
});

it('binds a shape without any description', () => {
  const root = model(undefined);
  expect(bindSinglePart(root, structure(item('part')))).toBe(true);
  expect(bound(root)).toEqual([{ partId: 'part', occurrenceId: 'part' }]);
});

it.each([
  ['shapes that already name their occurrence', [item('a')], { partId: 'a', occurrenceId: 'b' }],
  ['an assembly', [item('a', { nodeType: 'assembly' })], { partId: 'a' }],
  ['several parts at the top', [item('a'), item('b')], { partId: 'a' }],
  ['a part that names its shape', [item('a', { renderOccurrenceId: 'c' })], { partId: 'a' }],
])('leaves %s alone', (_name, items, metadata) => {
  const root = model(metadata);
  expect(bindSinglePart(root, structure(...items))).toBe(false);
  expect(bound(root)).toEqual([metadata]);
});
