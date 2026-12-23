import * as THREE from 'three';
import type { ModelryxBomItem } from './types';

/** At 100% a component is this many times further from its assembly's center than normal. */
const SPREAD = 1.5;

export interface ExplodePart {
  /** Structure from the top down to the component that moves as one piece. */
  path: string[];
  box: THREE.Box3;
}

type Node = { box: THREE.Box3; children: Map<string, Node>; parts: number[] };

const newNode = (): Node => ({ box: new THREE.Box3(), children: new Map(), parts: [] });

/** Structure items from the top down to a rendered occurrence. Empty when it has none. */
export function structureChains(
  items: ModelryxBomItem[]
): (occurrenceId: string) => ModelryxBomItem[] {
  const byId = new Map(items.map((item) => [item.occurrenceId, item]));
  const byRender = new Map<string, ModelryxBomItem>();
  items.forEach((item) =>
    (item.renderOccurrenceIds?.length
      ? item.renderOccurrenceIds
      : [item.renderOccurrenceId ?? item.occurrenceId]
    ).forEach((id) => {
      if (!byRender.has(id)) byRender.set(id, item);
    })
  );
  return (occurrenceId) => {
    let item = byId.get(occurrenceId) ?? byRender.get(occurrenceId);
    // Solids can be indexed below their component, as in `model/335/328/2F4`.
    for (
      let end = occurrenceId.lastIndexOf('/');
      !item && end > 0;
      end = occurrenceId.lastIndexOf('/', end - 1)
    )
      item = byId.get(occurrenceId.slice(0, end));
    const chain: ModelryxBomItem[] = [];
    while (item && !chain.includes(item)) {
      chain.unshift(item);
      item = item.parentOccurrenceId ? byId.get(item.parentOccurrenceId) : undefined;
    }
    return chain;
  };
}

/**
 * Structure path of a rendered occurrence, ending at the component that moves as one piece.
 * Bodies and features stay together with their part.
 */
export function explodePaths(items: ModelryxBomItem[]): (occurrenceId: string) => string[] {
  const chainOf = structureChains(items);
  // Some files have no assembly nodes. Then every level of the structure can come apart.
  const typed = items.some((item) => item.nodeType === 'assembly');
  return (occurrenceId) => {
    const chain = chainOf(occurrenceId);
    if (!chain.length) return [occurrenceId];
    const last = typed ? chain.findIndex((entry) => entry.nodeType !== 'assembly') : -1;
    return (last < 0 ? chain : chain.slice(0, last + 1)).map((entry) => entry.occurrenceId);
  };
}

/** How far each part moves at 100%. Subassemblies move as a group and also come apart. */
export function explodeOffsets(parts: ExplodePart[]): THREE.Vector3[] {
  const offsets = parts.map(() => new THREE.Vector3());
  const root = newNode();
  parts.forEach((part, index) => {
    if (part.box.isEmpty()) return;
    let node = root;
    node.box.union(part.box);
    part.path.forEach((id) => {
      let child = node.children.get(id);
      if (!child) node.children.set(id, (child = newNode()));
      child.box.union(part.box);
      node = child;
    });
    node.parts.push(index);
  });

  const move = (node: Node, base: THREE.Vector3): void => {
    node.parts.forEach((index) => offsets[index].copy(base));
    const children = [...node.children.values()];
    const center = node.box.getCenter(new THREE.Vector3());
    const size = node.box.getSize(new THREE.Vector3());
    const diagonal = size.length();
    const nested: Node[] = [];
    children.forEach((child) => {
      const offset = child.box.getCenter(new THREE.Vector3()).sub(center);
      if (offset.length() < diagonal * 0.02) nested.push(child);
      else move(child, offset.multiplyScalar(SPREAD).add(base));
    });
    // Parts around one center, such as a shaft in a bushing, have no direction to move in.
    // Keep the largest in place and slide the others out along the longest side.
    const along = new THREE.Vector3(1, 0, 0);
    if (size.y > size.x && size.y >= size.z) along.set(0, 1, 0);
    else if (size.z > size.x) along.set(0, 0, 1);
    const length = (child: Node) => child.box.getSize(new THREE.Vector3()).length();
    nested
      .sort((a, b) => length(b) - length(a))
      .forEach((child, i) => {
        const step = Math.ceil(i / 2) * (i % 2 ? 1 : -1) * diagonal;
        move(child, along.clone().multiplyScalar(step).add(base));
      });
  };
  move(root, new THREE.Vector3());
  return offsets;
}
