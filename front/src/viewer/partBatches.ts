import * as THREE from 'three';

/** Below this many meshes, drawing each one is fast enough. */
const MIN_MESHES = 150;
/** Large meshes gain nothing from being merged, and keep the benefit of being skipped off screen. */
const MAX_MESH_VERTICES = 40_000;
/** Limits the memory for the merged copies. The smallest meshes are merged first. */
const MAX_VERTICES = 4_000_000;
/** Meshes on this layer are not drawn, but can still be picked. */
const PICK_ONLY_LAYER = 1;

const TABLE_WIDTH = 1024;
/** Three rows of the part's matrix, then its color and visibility. */
const TEXELS = 4;

type StandardMesh = THREE.Mesh<THREE.BufferGeometry, THREE.MeshStandardMaterial>;
type Look = Pick<
  THREE.MeshStandardMaterial,
  'metalness' | 'roughness' | 'opacity' | 'transparent' | 'depthWrite' | 'side'
>;

/**
 * Draws many small parts in a few steps.
 *
 * The parts stay in the scene for picking, measuring and everything else, but on a layer that is
 * not drawn. Merged copies are drawn instead, and a table on the graphics card holds the place,
 * color and visibility of each part. Moving or hiding a part changes only the table.
 */
export class PartBatches {
  readonly root = new THREE.Group();
  private readonly table: { value: THREE.DataTexture | null } = { value: null };
  private readonly parts: StandardMesh[] = [];
  private readonly surfaces: Array<{ mesh: StandardMesh; sample: StandardMesh }> = [];
  private lines: THREE.LineSegments | undefined;

  constructor(
    private readonly edgeMaterial: THREE.LineBasicMaterial,
    private readonly edgesOf: (mesh: THREE.Mesh) => THREE.LineSegments | undefined
  ) {
    this.root.matrixAutoUpdate = false;
    this.support(edgeMaterial);
  }

  get active(): boolean {
    return this.root.visible && this.parts.length > 0;
  }

  /** Lets a material that is used for the whole scene also draw merged parts. */
  support(material: THREE.Material): void {
    const before = material.onBeforeCompile;
    const key = material.customProgramCacheKey();
    material.onBeforeCompile = (shader, renderer) => {
      before.call(material, shader, renderer);
      shader.uniforms.partTable = this.table;
      shader.vertexShader = shader.vertexShader
        .replace(
          '#include <common>',
          /* glsl */ `#include <common>
          uniform highp sampler2D partTable;
          attribute float partNumber;
          varying vec3 vPartColor;
          // Geometry that is not merged has no part number, which reads as 0.
          vec4 partRow( int row ) {
            int at = ( int( partNumber + 0.5 ) - 1 ) * ${TEXELS} + row;
            return texelFetch( partTable, ivec2( at % ${TABLE_WIDTH}, at / ${TABLE_WIDTH} ), 0 );
          }`
        )
        .replace(
          '#include <beginnormal_vertex>',
          /* glsl */ `#include <beginnormal_vertex>
          if ( partNumber > 0.5 ) {
            vec3 r0 = partRow( 0 ).xyz; vec3 r1 = partRow( 1 ).xyz; vec3 r2 = partRow( 2 ).xyz;
            mat3 turn = mat3( r0.x, r1.x, r2.x, r0.y, r1.y, r2.y, r0.z, r1.z, r2.z );
            objectNormal /= vec3( dot( turn[ 0 ], turn[ 0 ] ), dot( turn[ 1 ], turn[ 1 ] ), dot( turn[ 2 ], turn[ 2 ] ) );
            objectNormal = normalize( turn * objectNormal );
          }`
        )
        .replace(
          '#include <begin_vertex>',
          /* glsl */ `#include <begin_vertex>
          vPartColor = vec3( 1.0 );
          bool partHidden = false;
          if ( partNumber > 0.5 ) {
            vec4 place = vec4( transformed, 1.0 );
            transformed = vec3( dot( partRow( 0 ), place ), dot( partRow( 1 ), place ), dot( partRow( 2 ), place ) );
            vec4 look = partRow( 3 );
            vPartColor = look.rgb;
            partHidden = look.a < 0.5;
          }`
        )
        .replace(
          '#include <project_vertex>',
          /* glsl */ `#include <project_vertex>
          // One point outside the picture for the whole part, so nothing of it is drawn.
          if ( partHidden ) gl_Position = vec4( 0.0, 0.0, 2.0, 1.0 );`
        );
    };
    material.customProgramCacheKey = () => `${key}|parts`;
    material.needsUpdate = true;
  }

  /** Merges the parts of a model. `lookOf` gives the finish before display modes change it. */
  build(model: THREE.Object3D, lookOf: (material: THREE.Material) => Look): void {
    this.clear();
    const meshes: StandardMesh[] = [];
    model.traverse((object) => {
      if (object instanceof THREE.Mesh) meshes.push(object as StandardMesh);
    });
    if (meshes.length < MIN_MESHES) return;
    const size = (mesh: THREE.Mesh) => mesh.geometry.getAttribute('position')?.count ?? 0;
    const groups = new Map<string, StandardMesh[]>();
    let vertices = 0;
    meshes
      .filter((mesh) => size(mesh) > 0 && size(mesh) <= MAX_MESH_VERTICES)
      .sort((a, b) => size(a) - size(b))
      .forEach((mesh) => {
        const key = this.groupKey(mesh, lookOf);
        if (!key || vertices + size(mesh) > MAX_VERTICES) return;
        vertices += size(mesh);
        const group = groups.get(key);
        if (group) group.push(mesh);
        else groups.set(key, [mesh]);
      });
    groups.forEach((group) => {
      const first = this.parts.length + 1;
      this.parts.push(...group);
      const merged = new THREE.Mesh(
        merge(
          group.map((mesh) => mesh.geometry),
          first,
          group.map((mesh) => mesh.matrixWorld.determinant() < 0)
        ),
        this.surfaceMaterial(group[0].material)
      );
      merged.frustumCulled = false;
      this.root.add(merged);
      this.surfaces.push({ mesh: merged, sample: group[0] });
    });
    if (!this.parts.length) return;
    const rows = Math.ceil((this.parts.length * TEXELS) / TABLE_WIDTH);
    this.table.value = new THREE.DataTexture(
      new Float32Array(TABLE_WIDTH * rows * 4),
      TABLE_WIDTH,
      rows,
      THREE.RGBAFormat,
      THREE.FloatType
    );
  }

  /** Switches between merged and separate drawing. */
  setActive(active: boolean): void {
    const use = active && this.parts.length > 0;
    this.root.visible = use;
    this.parts.forEach((mesh) => {
      mesh.layers.set(use ? PICK_ONLY_LAYER : 0);
      this.edgesOf(mesh)?.layers.set(use ? PICK_ONLY_LAYER : 0);
    });
  }

  /** Takes over the current display mode, and the edges once they are known. */
  matchDisplay(showEdges: boolean): void {
    if (!this.parts.length) return;
    this.surfaces.forEach(({ mesh, sample }) => {
      const { material } = sample;
      const target = mesh.material;
      target.metalness = material.metalness;
      target.roughness = material.roughness;
      target.opacity = material.opacity;
      target.transparent = material.transparent;
      target.depthWrite = material.depthWrite;
      target.envMapIntensity = material.envMapIntensity;
      target.side = material.side;
      target.clippingPlanes = material.clippingPlanes;
      target.needsUpdate = true;
    });
    if (showEdges && !this.lines) {
      const edges = this.parts.map((mesh) => this.edgesOf(mesh)?.geometry);
      this.lines = new THREE.LineSegments(merge(edges, 1), this.edgeMaterial);
      this.lines.frustumCulled = false;
      this.lines.renderOrder = 1;
      this.root.add(this.lines);
    }
    if (this.lines) this.lines.visible = showEdges;
  }

  /** Writes the place, color and visibility of every part to the table. */
  update(isVisible: (mesh: THREE.Mesh) => boolean): void {
    const texture = this.table.value;
    if (!texture) return;
    const data = texture.image.data as unknown as Float32Array;
    this.parts.forEach((mesh, i) => {
      const at = i * TEXELS * 4;
      const m = mesh.matrixWorld.elements;
      for (let row = 0; row < 3; row += 1)
        for (let column = 0; column < 4; column += 1)
          data[at + row * 4 + column] = m[column * 4 + row];
      mesh.material.color.toArray(data, at + 12);
      data[at + 15] = isVisible(mesh) ? 1 : 0;
    });
    texture.needsUpdate = true;
  }

  clear(): void {
    this.setActive(false);
    this.parts.length = 0;
    this.surfaces.forEach(({ mesh }) => {
      mesh.geometry.dispose();
      mesh.material.dispose();
    });
    this.surfaces.length = 0;
    this.lines?.geometry.dispose();
    this.lines = undefined;
    this.root.clear();
    this.table.value?.dispose();
    this.table.value = null;
  }

  /** Parts with the same key can share one material; color comes from the table. */
  private groupKey(
    mesh: StandardMesh,
    lookOf: (material: THREE.Material) => Look
  ): string | undefined {
    const { material, geometry } = mesh;
    if (Array.isArray(material) || material.type !== 'MeshStandardMaterial') return undefined;
    // Textures need more than the merged copies carry, and see-through parts must be sorted.
    if (Object.values(material).some((value) => value instanceof THREE.Texture)) return undefined;
    const look = lookOf(material);
    if (look.transparent || look.opacity < 1 || material.alphaTest > 0) return undefined;
    if (Object.keys(geometry.morphAttributes).length || 'isSkinnedMesh' in mesh) return undefined;
    const color = material.vertexColors && geometry.getAttribute('color');
    return [
      look.metalness,
      look.roughness,
      look.depthWrite,
      look.side,
      material.flatShading,
      material.emissive.getHex() && material.emissiveIntensity,
      material.emissive.getHex(),
      Boolean(geometry.getAttribute('normal')),
      color && [color.itemSize, color.normalized, color.array.constructor.name],
    ].join();
  }

  private surfaceMaterial(source: THREE.MeshStandardMaterial): THREE.MeshStandardMaterial {
    const material = source.clone();
    material.color.set(0xffffff);
    material.onBeforeCompile = (shader) => {
      shader.fragmentShader = shader.fragmentShader
        .replace('#include <common>', '#include <common>\nvarying vec3 vPartColor;')
        .replace(
          '#include <color_fragment>',
          '#include <color_fragment>\ndiffuseColor.rgb *= vPartColor;'
        );
    };
    material.customProgramCacheKey = () => 'surface';
    this.support(material);
    return material;
  }
}

/** Joins geometries and notes the part number of every vertex, counting up from `first`. */
export function merge(
  geometries: Array<THREE.BufferGeometry | undefined>,
  first: number,
  mirrored: boolean[] = []
): THREE.BufferGeometry {
  const result = new THREE.BufferGeometry();
  const count = (geometry?: THREE.BufferGeometry) => geometry?.getAttribute('position').count ?? 0;
  const vertices = geometries.reduce((sum, geometry) => sum + count(geometry), 0);
  const sample = geometries.find((geometry) => geometry);
  if (!sample) return result.setAttribute('position', new THREE.Float32BufferAttribute([], 3));
  ['position', 'normal', 'color'].forEach((name) => {
    const like = sample.getAttribute(name);
    if (!like || !geometries.every((geometry) => !geometry || geometry.getAttribute(name))) return;
    const { itemSize } = like;
    const plain = name !== 'color';
    const array = plain
      ? new Float32Array(vertices * itemSize)
      : new (like.array.constructor as Float32ArrayConstructor)(vertices * itemSize);
    let at = 0;
    geometries.forEach((geometry) => {
      if (!geometry) return;
      const source = geometry.getAttribute(name);
      if (
        source instanceof THREE.BufferAttribute &&
        source.itemSize === itemSize &&
        (!plain || !source.normalized)
      )
        array.set(source.array, at);
      else
        for (let i = 0; i < source.count; i += 1)
          for (let j = 0; j < itemSize; j += 1)
            array[at + i * itemSize + j] = component(source, i, j, plain);
      at += source.count * itemSize;
    });
    result.setAttribute(
      name,
      new THREE.BufferAttribute(array, itemSize, !plain && like.normalized)
    );
  });

  const numbers =
    first + geometries.length > 65_535 ? new Float32Array(vertices) : new Uint16Array(vertices);
  let at = 0;
  geometries.forEach((geometry, i) => {
    numbers.fill(first + i, at, at + count(geometry));
    at += count(geometry);
  });
  result.setAttribute('partNumber', new THREE.BufferAttribute(numbers, 1));

  if (geometries.some((geometry) => geometry?.index) || mirrored.includes(true)) {
    const length = (geometry?: THREE.BufferGeometry) => geometry?.index?.count ?? count(geometry);
    const indices = new Uint32Array(
      geometries.reduce((sum, geometry) => sum + length(geometry), 0)
    );
    let start = 0;
    let next = 0;
    geometries.forEach((geometry, part) => {
      const { index } = geometry ?? {};
      const total = length(geometry);
      for (let i = 0; i < total; i += 1) {
        // A mirrored part turns its triangles inside out; swapping two corners turns them back.
        const from = mirrored[part] && i % 3 ? i + (i % 3 === 1 ? 1 : -1) : i;
        indices[next + i] = start + (index ? index.getX(from) : from);
      }
      next += total;
      start += count(geometry);
    });
    result.setIndex(new THREE.BufferAttribute(indices, 1));
  }
  return result;
}

function component(
  source: THREE.BufferAttribute | THREE.InterleavedBufferAttribute,
  i: number,
  j: number,
  plain: boolean
): number {
  const value = [source.getX, source.getY, source.getZ, source.getW][j].call(source, i);
  // The getters give 0 to 1 for a normalized attribute, but its array holds whole numbers.
  return plain || !source.normalized
    ? value
    : THREE.MathUtils.normalize(value, source.array as unknown as Float32Array);
}
