import * as THREE from 'three';

/** A picture can be read if the angle to its plane is larger than about 11 degrees. */
const READABLE = 0.2;
/** Lifts a picture off the face that it lies on, as a share of the size of all pictures. */
const LIFT = 0.0008;

interface Picture {
  group: THREE.Group;
  box: THREE.Box3;
  center: THREE.Vector3;
  /** Towards the reader, and the direction of the text. Missing if the file does not say it. */
  normal?: THREE.Vector3;
  right?: THREE.Vector3;
  lines: THREE.BufferGeometry[];
  fills: THREE.BufferGeometry[];
}

/** One look for what is in front, and a faint one for what the model covers. */
class Look {
  readonly front: THREE.Material[];
  readonly covered: THREE.Material[];
  private readonly colors: THREE.Color[];

  constructor(faces: boolean) {
    const line = new THREE.LineBasicMaterial({ toneMapped: false });
    const fill = new THREE.MeshBasicMaterial({ toneMapped: false, side: THREE.DoubleSide });
    if (faces)
      Object.assign(fill, {
        transparent: true,
        opacity: 0.6,
        depthWrite: false,
        polygonOffset: true,
        polygonOffsetFactor: -2,
        polygonOffsetUnits: -2,
      });
    this.front = [line, fill];
    this.covered = this.front.map((material) => {
      const faint = material.clone();
      Object.assign(faint, {
        transparent: true,
        opacity: faces ? 0.16 : 0.25,
        depthFunc: THREE.GreaterDepth,
        depthWrite: false,
      });
      return faint;
    });
    this.colors = [...this.front, ...this.covered].map(
      (material) => (material as THREE.LineBasicMaterial | THREE.MeshBasicMaterial).color
    );
  }
  set color(value: number) {
    this.colors.forEach((color) => color.set(value));
  }
  set clipping(planes: THREE.Plane[] | null) {
    [...this.front, ...this.covered].forEach((material) => (material.clippingPlanes = planes));
  }
  dispose(): void {
    [...this.front, ...this.covered].forEach((material) => material.dispose());
  }
}

/**
 * Dimensions, tolerances and notes on the model, as the CAD system drew them. They come from
 * `pmi.glb` of the STEP worker, see docs/architecture/model-pmi.md.
 */
export class AnnotationLayer {
  readonly root = new THREE.Group();
  private readonly pictures = new Map<string, Picture>();
  private readonly faces = new Map<string, THREE.Mesh>();
  private readonly highlight = new THREE.Group();
  private shown: ReadonlySet<string> = new Set();
  private selected: string | undefined;
  private assembled = true;
  private readonly normalLook = new Look(false);
  private readonly selectedLook = new Look(false);
  private readonly faceLook = new Look(true);

  constructor() {
    this.root.add(this.highlight);
    this.refresh();
    this.setColors(false);
  }

  /** Takes over the content of a loaded `pmi.glb`. */
  load(scene: THREE.Object3D): void {
    this.clear();
    scene.updateMatrixWorld(true);
    const nodes: Array<[THREE.Object3D, Record<string, unknown>]> = [];
    scene.traverse((object) => {
      const about = object.userData?.modelryx;
      if (about) nodes.push([object, about]);
    });
    nodes.forEach(([object, about]) => {
      if (typeof about.picture === 'string') this.addPicture(about.picture, object, about);
      else if (typeof about.faces === 'string' && object instanceof THREE.Mesh)
        this.faces.set(about.faces, object);
    });
    const all = new THREE.Box3();
    this.pictures.forEach(({ box }) => all.union(box));
    const lift = all.isEmpty() ? 0 : all.getSize(new THREE.Vector3()).length() * LIFT;
    this.pictures.forEach(({ group, normal }) => {
      if (normal) group.position.copy(normal).multiplyScalar(lift);
    });
  }

  private addPicture(id: string, node: THREE.Object3D, about: Record<string, unknown>): void {
    const lines: THREE.BufferGeometry[] = [];
    const fills: THREE.BufferGeometry[] = [];
    const box = new THREE.Box3();
    node.children.forEach((child) => {
      if (!(child instanceof THREE.LineSegments) && !(child instanceof THREE.Mesh)) return;
      const geometry = child.geometry as THREE.BufferGeometry;
      // Into the coordinates of the scene, to have simple distances later.
      geometry.applyMatrix4(child.matrixWorld);
      geometry.computeBoundingBox();
      box.union(geometry.boundingBox!);
      (child instanceof THREE.Mesh ? fills : lines).push(geometry);
    });
    if (box.isEmpty()) return;
    const vector = (value: unknown) =>
      Array.isArray(value) && value.length === 3
        ? new THREE.Vector3(...(value as [number, number, number]))
            .transformDirection(node.matrixWorld)
            .normalize()
        : undefined;
    const group = new THREE.Group();
    const picture: Picture = {
      group,
      box,
      center: box.getCenter(new THREE.Vector3()),
      normal: vector(about.normal),
      right: vector(about.right),
      lines,
      fills,
    };
    this.pictures.set(id, picture);
    this.draw(group, picture, this.normalLook);
    group.visible = false;
    this.root.add(group);
  }

  private draw(
    group: THREE.Group,
    { lines, fills }: Pick<Picture, 'lines' | 'fills'>,
    look: Look
  ): void {
    group.clear();
    // What the model covers comes first, so that it does not dim what is in front.
    [look.covered, look.front].forEach(([line, fill], order) => {
      lines.forEach((geometry) => group.add(new THREE.LineSegments(geometry, line)));
      fills.forEach((geometry) => group.add(new THREE.Mesh(geometry, fill)));
      group.children.slice(-lines.length - fills.length).forEach((child) => {
        child.renderOrder = 10 + order;
      });
    });
  }

  /** Shows these pictures; none hides the layer. */
  show(pictures: Iterable<string>): void {
    this.shown = new Set(pictures);
    this.refresh();
  }
  /** They are drawn for the assembled model, so they are hidden while it is exploded. */
  setAssembled(assembled: boolean): void {
    this.assembled = assembled;
    this.refresh();
  }
  private refresh(): void {
    this.root.visible =
      this.assembled && (this.shown.size > 0 || this.highlight.children.length > 0);
  }
  /** Marks an annotation: its picture, and the faces that it applies to. */
  select(selection?: { id: string; picture?: string }): void {
    const before = this.selected !== undefined && this.pictures.get(this.selected);
    if (before) this.draw(before.group, before, this.normalLook);
    this.selected = selection?.picture;
    const now = this.selected !== undefined && this.pictures.get(this.selected);
    if (now) this.draw(now.group, now, this.selectedLook);
    this.highlight.clear();
    const mesh = selection && this.faces.get(selection.id);
    if (mesh) {
      this.draw(this.highlight, { lines: [], fills: [mesh.geometry] }, this.faceLook);
      this.highlight.children.forEach((child) => {
        child.matrixAutoUpdate = false;
        child.matrix.copy(mesh.matrixWorld);
      });
    }
    this.refresh();
  }

  /** Hides what is seen from behind or from the side, where nobody can read it. */
  update(camera: THREE.Camera): void {
    if (!this.root.visible) return;
    const toCamera = new THREE.Vector3();
    this.pictures.forEach(({ group, center, normal }, id) => {
      group.visible =
        (this.shown.has(id) || id === this.selected) &&
        (!normal || toCamera.copy(camera.position).sub(center).normalize().dot(normal) > READABLE);
    });
  }

  /** The space of all pictures that are switched on. */
  bounds(): THREE.Box3 {
    const box = new THREE.Box3();
    if (!this.root.visible) return box;
    this.shown.forEach((id) => {
      const picture = this.pictures.get(id);
      if (picture) box.union(picture.box);
    });
    const picture = this.selected !== undefined && this.pictures.get(this.selected);
    return picture ? box.union(picture.box) : box;
  }

  /** From where an annotation can be read, and the space of its picture and faces. */
  target(selection: {
    id: string;
    picture?: string;
  }): { direction?: THREE.Vector3; textUp?: THREE.Vector3; box: THREE.Box3 } | undefined {
    const picture = selection.picture && this.pictures.get(selection.picture);
    const box = this.facesBox(selection.id) ?? new THREE.Box3();
    if (picture) box.union(picture.box);
    if (box.isEmpty()) return undefined;
    if (!picture || !picture.normal) return { box };
    const { normal, right } = picture;
    return {
      box,
      direction: normal.clone(),
      ...(right && { textUp: new THREE.Vector3().crossVectors(normal, right) }),
    };
  }
  facesBox(id: string): THREE.Box3 | undefined {
    const mesh = this.faces.get(id);
    return mesh && new THREE.Box3().setFromObject(mesh);
  }

  /**
   * The picture closest to a place on the screen, at most `limit` pixels away. Letters and lines are
   * thin, so a click next to one has to count as well.
   */
  nearest(
    pointer: THREE.Vector2,
    camera: THREE.Camera,
    size: THREE.Vector2,
    limit: number
  ): { picture: string; point: THREE.Vector3 } | undefined {
    if (!this.root.visible) return undefined;
    let best = limit;
    let result: { picture: string; point: THREE.Vector3 } | undefined;
    const toScreen = (point: THREE.Vector3) => {
      point.project(camera);
      return point.set(
        (point.x * 0.5 + 0.5) * size.x,
        (0.5 - point.y * 0.5) * size.y,
        Math.abs(point.z) > 1 ? Infinity : 0
      );
    };
    const [a, b, corner] = [new THREE.Vector3(), new THREE.Vector3(), new THREE.Vector3()];
    this.pictures.forEach(({ group, box, lines, fills }, id) => {
      if (!group.visible) return;
      const area = new THREE.Box2();
      for (let i = 0; i < 8; i += 1) {
        corner.set(
          i & 1 ? box.max.x : box.min.x,
          i & 2 ? box.max.y : box.min.y,
          i & 4 ? box.max.z : box.min.z
        );
        toScreen(corner);
        area.expandByPoint(new THREE.Vector2(corner.x, corner.y));
      }
      if (!area.expandByScalar(limit).containsPoint(pointer)) return;
      [...lines, ...fills].forEach((geometry) => {
        const position = geometry.getAttribute('position');
        const index = geometry.index!;
        const corners = lines.includes(geometry) ? 2 : 3;
        for (let i = 0; i < index.count; i += corners)
          for (let side = 0; side < (corners === 2 ? 1 : 3); side += 1) {
            const from = index.getX(i + side);
            const to = index.getX(i + ((side + 1) % corners));
            toScreen(a.fromBufferAttribute(position, from));
            toScreen(b.fromBufferAttribute(position, to));
            if (a.z || b.z) continue;
            const [dx, dy] = [b.x - a.x, b.y - a.y];
            const length = dx * dx + dy * dy;
            const share = length
              ? THREE.MathUtils.clamp(
                  ((pointer.x - a.x) * dx + (pointer.y - a.y) * dy) / length,
                  0,
                  1
                )
              : 0;
            const distance = Math.hypot(a.x + share * dx - pointer.x, a.y + share * dy - pointer.y);
            if (distance >= best) continue;
            best = distance;
            result = {
              picture: id,
              point: new THREE.Vector3()
                .fromBufferAttribute(position, from)
                .lerp(new THREE.Vector3().fromBufferAttribute(position, to), share),
            };
          }
      });
    });
    return result;
  }

  setColors(dark: boolean): void {
    this.normalLook.color = dark ? 0x9fc8ff : 0x123f8c;
    this.selectedLook.color = dark ? 0xffb454 : 0xc2410c;
    this.faceLook.color = 0xff9d2e;
  }
  /** The pictures stay whole when the model is cut open, but not the marked faces. */
  setClipping(planes: THREE.Plane[] | null): void {
    this.faceLook.clipping = planes;
  }

  clear(): void {
    this.shown = new Set();
    this.selected = undefined;
    this.highlight.clear();
    this.pictures.forEach(({ group, lines, fills }) => {
      this.root.remove(group);
      [...lines, ...fills].forEach((geometry) => geometry.dispose());
    });
    this.pictures.clear();
    this.faces.forEach((mesh) => mesh.geometry.dispose());
    this.faces.clear();
    this.assembled = true;
    this.refresh();
  }
  dispose(): void {
    this.clear();
    [this.normalLook, this.selectedLook, this.faceLook].forEach((look) => look.dispose());
  }
}
