import * as THREE from 'three';

/** Cut faces are filled only for closed outlines; gaps up to this share of the outline are joined. */
const GAP_SHARE = 2e-3;
const GRID = 1 << 20;
/** Joining open outlines compares every end with every other, so very broken meshes are left open. */
const OPEN_CHAIN_LIMIT = 400;

type Loop = { points: THREE.Vector2[]; box: THREE.Box2 };

/** Appends the world-space line pairs where the mesh crosses the plane. */
export function sectionSegments(mesh: THREE.Mesh, plane: THREE.Plane, out: number[]): void {
  const geometry = mesh.geometry as THREE.BufferGeometry;
  const position = geometry.getAttribute('position');
  if (!position) return;
  const local = plane.clone().applyMatrix4(mesh.matrixWorld.clone().invert());
  if (!geometry.boundingBox) geometry.computeBoundingBox();
  if (!local.intersectsBox(geometry.boundingBox!)) return;
  const heights = new Float64Array(position.count);
  const point = new THREE.Vector3();
  for (let i = 0; i < position.count; i += 1)
    heights[i] = local.distanceToPoint(point.fromBufferAttribute(position, i));

  const a = new THREE.Vector3();
  const b = new THREE.Vector3();
  const cross = (from: number, to: number): void => {
    a.fromBufferAttribute(position, from);
    b.fromBufferAttribute(position, to);
    // Neighbouring triangles store a shared edge in opposite directions. Always start from
    // the same end, so that both get exactly the same point.
    const swap = a.x - b.x || a.y - b.y || a.z - b.z;
    const share = heights[from] / (heights[from] - heights[to]);
    if (swap > 0) point.lerpVectors(b, a, 1 - share);
    else point.lerpVectors(a, b, share);
    point.applyMatrix4(mesh.matrixWorld);
    out.push(point.x, point.y, point.z);
  };
  const { index } = geometry;
  const count = index?.count ?? position.count;
  for (let i = 0; i + 2 < count; i += 3) {
    const v0 = index ? index.getX(i) : i;
    const v1 = index ? index.getX(i + 1) : i + 1;
    const v2 = index ? index.getX(i + 2) : i + 2;
    const s0 = heights[v0] >= 0;
    const s1 = heights[v1] >= 0;
    const s2 = heights[v2] >= 0;
    if (s0 === s1 && s1 === s2) continue;
    if (s0 !== s1) cross(v0, v1);
    if (s1 !== s2) cross(v1, v2);
    if (s2 !== s0) cross(v2, v0);
  }
}

/** Joins line pairs into closed outlines. Outlines that cannot be closed are left out. */
function closedLoops(points: THREE.Vector2[], box: THREE.Box2): Loop[] {
  const size = Math.max(box.max.x - box.min.x, box.max.y - box.min.y);
  if (!(size > 0)) return [];
  const key = (p: THREE.Vector2): number =>
    Math.round(((p.x - box.min.x) / size) * GRID) * (GRID * 2) +
    Math.round(((p.y - box.min.y) / size) * GRID);
  const at = new Map<number, number[]>();
  const keys = points.map(key);
  const segments = points.length / 2;
  const used = new Uint8Array(segments);
  for (let s = 0; s < segments; s += 1) {
    if (keys[s * 2] === keys[s * 2 + 1]) {
      used[s] = 1;
      continue;
    }
    [s * 2, s * 2 + 1].forEach((end) => {
      const list = at.get(keys[end]);
      if (list) list.push(s);
      else at.set(keys[end], [s]);
    });
  }
  const walk = (start: number): { points: THREE.Vector2[]; closed: boolean } => {
    const chain: THREE.Vector2[] = [];
    let current = start;
    for (;;) {
      const next = at.get(current)?.find((s) => !used[s]);
      if (next === undefined) return { points: chain, closed: false };
      used[next] = 1;
      const from = keys[next * 2] === current ? next * 2 : next * 2 + 1;
      if (!chain.length) chain.push(points[from]);
      current = keys[from ^ 1];
      if (current === start) return { points: chain, closed: true };
      chain.push(points[from ^ 1]);
    }
  };

  const loops: THREE.Vector2[][] = [];
  const open: THREE.Vector2[][] = [];
  const collect = (start: number): void => {
    const chain = walk(start);
    if (chain.closed) loops.push(chain.points);
    else if (chain.points.length > 1) open.push(chain.points);
  };
  // Start at loose ends, so an open outline is found as one piece.
  at.forEach((list, start) => {
    if (list.length % 2) collect(start);
  });
  for (let s = 0; s < segments; s += 1) if (!used[s]) collect(keys[s * 2]);

  if (open.length <= OPEN_CHAIN_LIMIT) {
    const gap = size * GAP_SHARE;
    while (open.length) {
      const chain = open.pop()!;
      for (;;) {
        const end = chain[chain.length - 1];
        let best = -1;
        let nearest = chain.length > 2 ? end.distanceTo(chain[0]) : Infinity;
        let reversed = false;
        open.forEach((other, i) => {
          const head = end.distanceTo(other[0]);
          const tail = end.distanceTo(other[other.length - 1]);
          if (Math.min(head, tail) >= nearest) return;
          nearest = Math.min(head, tail);
          best = i;
          reversed = tail < head;
        });
        if (nearest > gap) break;
        if (best < 0) {
          loops.push(chain);
          break;
        }
        const [other] = open.splice(best, 1);
        chain.push(...(reversed ? other.reverse() : other));
      }
    }
  }
  return loops
    .filter((loop) => loop.length > 2)
    .map((loop) => ({ points: loop, box: new THREE.Box2().setFromPoints(loop) }));
}

function insideLoop(p: THREE.Vector2, { points }: Loop): boolean {
  let inside = false;
  for (let i = 0, j = points.length - 1; i < points.length; j = i, i += 1) {
    const a = points[i];
    const b = points[j];
    if (a.y > p.y !== b.y > p.y && p.x < ((b.x - a.x) * (p.y - a.y)) / (b.y - a.y) + a.x)
      inside = !inside;
  }
  return inside;
}

/** Most of a few sample points decide, because outlines of touching solids share points. */
function contains(outer: Loop, inner: Loop): boolean {
  if (outer === inner || !outer.box.containsBox(inner.box)) return false;
  const samples = Math.min(9, inner.points.length);
  let inside = 0;
  for (let i = 0; i < samples; i += 1)
    if (insideLoop(inner.points[Math.floor((i * inner.points.length) / samples)], outer))
      inside += 1;
  return inside * 2 > samples;
}

/** Triangles that fill the outlines in the plane, leaving holes open. */
export function sectionCap(
  segments: number[],
  plane: THREE.Plane
): THREE.BufferGeometry | undefined {
  if (segments.length < 18) return undefined;
  const normal = plane.normal;
  const u = new THREE.Vector3(
    Math.abs(normal.x) < 0.9 ? 1 : 0,
    Math.abs(normal.x) < 0.9 ? 0 : 1,
    0
  );
  u.addScaledVector(normal, -u.dot(normal)).normalize();
  const v = new THREE.Vector3().crossVectors(normal, u);
  const origin = plane.coplanarPoint(new THREE.Vector3());
  const point = new THREE.Vector3();
  const flat: THREE.Vector2[] = [];
  const box = new THREE.Box2();
  for (let i = 0; i < segments.length; i += 3) {
    point.fromArray(segments, i).sub(origin);
    const p = new THREE.Vector2(point.dot(u), point.dot(v));
    flat.push(p);
    box.expandByPoint(p);
  }
  const loops = closedLoops(flat, box);
  const outside = loops.map((loop) => loops.filter((other) => contains(other, loop)));
  const positions: number[] = [];
  const indices: number[] = [];
  loops.forEach((loop, i) => {
    // An outline inside an even number of others is solid; the next ones in are its holes.
    if (outside[i].length % 2) return;
    const holes = loops.filter(
      (_, j) => outside[j].length === outside[i].length + 1 && outside[j].includes(loop)
    );
    const contour = [...loop.points];
    const inner = holes.map((hole) => [...hole.points]);
    if (THREE.ShapeUtils.isClockWise(contour)) contour.reverse();
    inner.forEach((hole) => {
      if (!THREE.ShapeUtils.isClockWise(hole)) hole.reverse();
    });
    const faces = THREE.ShapeUtils.triangulateShape(contour, inner);
    const start = positions.length / 3;
    contour.concat(...inner).forEach((p) => {
      point.copy(origin).addScaledVector(u, p.x).addScaledVector(v, p.y);
      positions.push(point.x, point.y, point.z);
    });
    // The plane normal points into the kept side; the cut face looks the other way.
    faces.forEach(([a, b, c]) => indices.push(start + a, start + c, start + b));
  });
  if (!indices.length) return undefined;
  const geometry = new THREE.BufferGeometry();
  geometry.setAttribute('position', new THREE.Float32BufferAttribute(positions, 3));
  const normals = new Float32Array(positions.length);
  for (let i = 0; i < normals.length; i += 3) {
    normals[i] = -normal.x;
    normals[i + 1] = -normal.y;
    normals[i + 2] = -normal.z;
  }
  geometry.setAttribute('normal', new THREE.BufferAttribute(normals, 3));
  geometry.setIndex(indices);
  return geometry;
}

/** The part's own color with diagonal hatching, as on a drawing. */
export function sectionMaterial(source: THREE.MeshStandardMaterial): THREE.MeshStandardMaterial {
  const material = new THREE.MeshStandardMaterial({
    color: source.color,
    metalness: 0,
    roughness: 0.9,
    envMapIntensity: source.envMapIntensity,
    side: THREE.DoubleSide,
    transparent: source.transparent,
    opacity: source.opacity,
    depthWrite: source.depthWrite,
    polygonOffset: true,
    polygonOffsetFactor: 1,
    polygonOffsetUnits: 1,
  });
  material.onBeforeCompile = (shader) => {
    shader.fragmentShader = shader.fragmentShader.replace(
      '#include <color_fragment>',
      `#include <color_fragment>
      float hatch = abs( fract( ( gl_FragCoord.x - gl_FragCoord.y ) / 11.0 ) - 0.5 );
      diffuseColor.rgb *= mix( 0.62, 1.0, smoothstep( 0.05, 0.14, hatch ) );`
    );
  };
  material.customProgramCacheKey = () => 'modelryx-section';
  return material;
}
