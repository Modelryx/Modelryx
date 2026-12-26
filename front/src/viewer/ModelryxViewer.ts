import * as THREE from 'three';
import { unzipSync } from 'fflate';
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js';
import type { GLTF } from 'three/examples/jsm/loaders/GLTFLoader.js';
import type { ClashInput, ClashPlace } from '../clash/clashFinder';
import { clashComponents } from '../clash/clashParts';
import { AnnotationLayer } from './annotations';
import { axisOf } from './upAxis';
import { displayProfiles } from './profiles';
import { CadEdges, edgeLength, type CadEdge } from './cadEdges';
import { EdgeShapes } from './edgeShapes';
import { createGltfLoader } from './createGltfLoader';
import { FIELD_OF_VIEW, framingDistance, toUpAxis, viewDirection } from './camera';
import { ContactShading } from './contactShading';
import { SMOOTH_TRIANGLE_LIMIT, withCreasedNormals } from './normals';
import { explodeOffsets, explodePaths, structureChains } from './explode';
import { ClickWatch, orbitBy, OrbitDrag, uprightTop } from './freeOrbit';
import { sectionCap, sectionMaterial, sectionSegments } from './section';
import { bindSinglePart } from './singlePart';
import { correctStepUnits } from './legacyUnits';
import { PartBatches } from './partBatches';
import {
  hasAnotherSize,
  PartFrame,
  WHOLE_MODEL,
  type ModelPin,
  type PinPosition,
  type PinState,
} from './pins';
import {
  compareParts,
  withMarkedTriangles,
  type ComparedPart,
  type PartDifference,
  type PartStatus,
} from './partComparison';
import { createStudioEnvironment, GroundShadow, STUDIO_TONE_MAPPING } from './studio';
import {
  describeParts,
  fromPoint,
  matchParts,
  restoreEdge,
  sameViewState,
  storeEdge,
  toPoint,
  type ModelViewState,
  type ViewMeasurement,
  type ViewStateResult,
} from './viewState';
import type {
  AnnotationMode,
  AnnotationTarget,
  AnnotationView,
  ColorShape,
  ComparisonLoadOptions,
  ComparisonMode,
  DisplayProfileName,
  LoadOptions,
  MeasurementType,
  MeasurementUnit,
  ModelryxBom,
  ModelryxBomItem,
  ModelryxMetadata,
  ModelryxViewerOptions,
  PartChange,
  PlacePickedEvent,
  Projection,
  RenderMode,
  ScreenDirection,
  SectionAxis,
  SectionView,
  StandardView,
  UpAxis,
  ViewerEventName,
  ViewerEvents,
} from './types';

type Listener<T> = (event: T) => void;

const SELECTABLE = 'modelryxSelectable';
export const PART_STATUSES: PartStatus[] = [
  'added',
  'removed',
  'changed',
  'moved',
  'similar',
  'unchanged',
];
/** Colors of the comparison, also used by the legend on the page. */
const COMPARISON_LOOKS: Record<string, { color: number; opacity: number }> = {
  before: { color: 0xd65a5a, opacity: 0.48 },
  after: { color: 0x36a269, opacity: 0.48 },
  added: { color: 0x36a269, opacity: 1 },
  removed: { color: 0xd65a5a, opacity: 0.6 },
  changed: { color: 0xf0a020, opacity: 1 },
  'changed-away': { color: 0xd65a5a, opacity: 0.45 },
  moved: { color: 0x4a86e8, opacity: 1 },
  'moved-away': { color: 0x4a86e8, opacity: 0.2 },
  rest: { color: 0xc3cad4, opacity: 1 },
  ghost: { color: 0x9aa5b3, opacity: 0.16 },
  nothing: { color: 0, opacity: 0 },
};
const EDGE_OBJECT = 'modelryxEdges';
/** Set on a cut face and on an overlay: the mesh that it belongs to. */
const SOURCE_MESH = 'modelryxSourceMesh';
/** Set on a cut face: the line pairs around it. */
const CUT_OUTLINE = 'modelryxCutOutline';
/** Finding edges in a mesh is slow, so above this size it waits until edges are chosen. */
const EDGE_SEARCH_TRIANGLE_LIMIT = 400_000;
/** In a larger selection, parts whose edges are not known yet are only colored. */
const OUTLINE_SEARCH_LIMIT = 200;
/** Listeners hear about new pictures no more often than this. */
const REDRAWN_MS = 300;
/** How often to look which pins are behind something, and for how long at a time. */
const PIN_CHECK_MS = 180;
const PIN_CHECK_BUDGET_MS = 10;
/** A click this close to a line or letter of an annotation means the annotation. */
const ANNOTATION_PIXELS = 6;
/** Around an overlap, how see-through the two parts are, and how much of them is in the picture. */
const CLASH_TRANSPARENCY = 65;
const CLASH_SURROUNDINGS = 0.2;
/** Wait for the view to settle before computing contact shading. */
const SHADING_DELAY_MS = 120;

export class ModelryxViewer {
  private readonly scene = new THREE.Scene();
  private readonly camera = new THREE.PerspectiveCamera(FIELD_OF_VIEW.perspective, 1, 0.01, 10_000);
  private readonly renderer: THREE.WebGLRenderer;
  /** Moves and zooms. Turning has no end stop and is done by `orbitDrag`. */
  private controls: OrbitControls;
  private readonly orbitDrag: OrbitDrag;
  private readonly raycaster = new THREE.Raycaster();
  private readonly pointer = new THREE.Vector2();
  private readonly modelRoot = new THREE.Group();
  private comparisonFromRoot: THREE.Group | undefined;
  private comparisonToRoot: THREE.Group | undefined;
  private comparisonMode: ComparisonMode = 'changes';
  private differences: PartDifference[] = [];
  private shownStatuses: ReadonlySet<PartStatus> = new Set(PART_STATUSES);
  private readonly comparisonLooks = new Map<string, THREE.Material>();
  /** Geometry of a mesh as loaded, and the one with its changed triangles in a group. */
  private readonly comparisonShapes = new Map<
    THREE.Mesh,
    { plain: THREE.BufferGeometry; marked?: THREE.BufferGeometry }
  >();
  private readonly comparisonWithoutEdges = new Set<THREE.Mesh>();
  private colorBy: string | undefined;
  private shapesById: Map<string, THREE.Mesh[]> | undefined;
  /** What the parts look like without the colors from `colorParts`. */
  private readonly cadMaterials = new Map<THREE.Mesh, THREE.Mesh['material']>();
  private readonly partLooks = new Map<string, THREE.Material>();
  private readonly jointMarkers = new THREE.Group();
  private readonly partIndex = new Map<string, THREE.Object3D[]>();
  private readonly occurrenceIndex = new Map<string, THREE.Object3D[]>();
  private readonly listeners = new Map<ViewerEventName, Set<Listener<never>>>();
  private readonly resizeObserver: ResizeObserver;
  private readonly pmrem: THREE.PMREMGenerator;
  private readonly keyLight = new THREE.DirectionalLight(0xffffff);
  private readonly fillLight = new THREE.DirectionalLight(0xeef3ff);
  private readonly rimLight = new THREE.DirectionalLight(0xffffff);
  private readonly groundShadow = new GroundShadow();
  private readonly contactShading: ContactShading;
  private environment: THREE.WebGLRenderTarget | undefined;
  private readonly modelSphere = new THREE.Sphere();
  private shadowOutdated = true;
  private shadingTimer: number | undefined;
  private redrawnTimer: number | undefined;
  private projection: Projection;
  private readonly reportedView = new THREE.Quaternion();
  private upAxis: UpAxis;
  private readonly edgeMaterial = new THREE.LineBasicMaterial({
    color: 0x1f2730,
    transparent: true,
    opacity: 0.8,
  });
  private readonly batches = new PartBatches(
    this.edgeMaterial,
    (mesh) => mesh.children.find((child) => child.name === EDGE_OBJECT) as THREE.LineSegments
  );
  private batchesOutdated = false;
  private batchTableOutdated = false;
  private loading = false;
  private readonly selectionMaterial = new THREE.MeshBasicMaterial({
    color: 0xffa000,
    transparent: true,
    opacity: 0.48,
    depthWrite: false,
    polygonOffset: true,
    polygonOffsetFactor: -1,
    polygonOffsetUnits: -1,
  });
  private readonly selectionEdgeMaterial = new THREE.LineBasicMaterial({
    color: 0xffd54f,
    depthTest: false,
    transparent: true,
    opacity: 0.95,
  });
  /** Painted parts can have any color, so they are outlined in white, over their own edges. */
  private readonly paintedSelectionEdges = new THREE.LineBasicMaterial({
    color: 0xffffff,
    depthTest: false,
    transparent: true,
  });
  private readonly hoverMaterial = new THREE.MeshBasicMaterial({
    color: 0x42a5f5,
    transparent: true,
    opacity: 0.24,
    depthWrite: false,
    polygonOffset: true,
    polygonOffsetFactor: -1,
    polygonOffsetUnits: -1,
  });
  private readonly hoverEdgeMaterial = new THREE.LineBasicMaterial({
    color: 0x90caf9,
    depthTest: false,
    transparent: true,
    opacity: 0.9,
  });
  private readonly selected = new Set<string>();
  private readonly selectedOccurrenceIds = new Set<string>();
  private selectedObjects: THREE.Object3D[] = [];
  private readonly sourceMaterialState = new WeakMap<
    THREE.Material,
    {
      opacity: number;
      transparent: boolean;
      depthWrite: boolean;
      metalness: number;
      roughness: number;
      side: THREE.Side;
    }
  >();
  private section: SectionView | undefined;
  private readonly sectionPlane = new THREE.Plane();
  /** Just past the cut, so that contact shading does not lose pixels of the cut faces. */
  private readonly sectionShadingPlane = new THREE.Plane();
  private readonly sectionFaces = new THREE.Group();
  private readonly sectionEdgeMaterial = new THREE.LineBasicMaterial({ color: 0x1f2730 });
  private sectionOutdated = false;
  private explosion = 0;
  private explodeMoves:
    Array<{ mesh: THREE.Mesh; home: THREE.Vector3; offset: THREE.Vector3 }> | undefined;
  private readonly resolvedAppearanceMeshes = new WeakSet<THREE.Mesh>();
  private readonly selectionOverlays = new THREE.Group();
  private readonly hoverOverlays = new THREE.Group();
  /** Space that two parts share. */
  private readonly clashRoot = new THREE.Group();
  private readonly clashMaterial = new THREE.MeshLambertMaterial({
    color: 0xe0242c,
    emissive: 0x7a0d12,
    side: THREE.DoubleSide,
    flatShading: true,
  });
  private readonly annotations = new AnnotationLayer();
  private annotationMode: AnnotationMode | undefined;
  /** Name of the view of the CAD file whose annotations are shown. */
  private annotationView: string | undefined;
  /** For an annotation without a picture. */
  private annotationLabel: { position: THREE.Vector3; element: HTMLElement } | undefined;
  private overAnnotation = false;
  private readonly measurementRoot = new THREE.Group();
  private readonly measurementPointGeometry = new THREE.SphereGeometry(1, 16, 12);
  private readonly measurementPointMaterial = new THREE.MeshBasicMaterial({
    color: 0xffc107,
    depthTest: false,
  });
  private readonly measurementLineMaterial = new THREE.LineBasicMaterial({
    color: 0xffc107,
    depthTest: false,
  });
  private readonly measurementLabels: Array<{
    position: THREE.Vector3;
    kind: MeasurementType;
    value: number | THREE.Vector3;
    prefix: string;
    element: HTMLSpanElement;
    record: ViewMeasurement;
  }> = [];
  private measurementDraft: THREE.Group | undefined;
  private readonly measurementPoints: THREE.Vector3[] = [];
  private measurementActive = false;
  private restoringMeasurements = false;
  private measurementType: MeasurementType = 'distance';
  private measurementUnit: MeasurementUnit = 'mm';
  private measurementMarkerSize = 0.01;
  private readonly edgeShapes = new EdgeShapes();
  private readonly outlines = new WeakMap<THREE.Mesh, THREE.BufferGeometry>();
  private readonly edgeIndex = new WeakMap<THREE.Mesh, CadEdges>();
  private readonly snapPreview = new THREE.Group();
  /** Center of the last round edge under the pointer, which can be picked as well. */
  private snapCenter: THREE.Vector3 | undefined;
  private placing = false;
  private readonly click = new ClickWatch();
  private pins: Array<{ pin: ModelPin; point?: THREE.Vector3; state: PinState }> = [];
  private pinsOutdated = false;
  private pinTimer: number | undefined;
  private pinsToCheck: Array<(typeof this.pins)[number]> = [];
  private pinCheckOutdated = false;
  private hoveredObject: THREE.Mesh | undefined;
  private hoveredOccurrenceId: string | undefined;
  private readonly gltfLoaders = createGltfLoader();
  private readonly loader = this.gltfLoaders.loader;
  private bom: ModelryxBom | undefined;
  private structure?: {
    bom: ModelryxBom;
    items: Map<string, ModelryxBomItem>;
    children: Map<string, ModelryxBomItem[]>;
  };
  private profile: DisplayProfileName;
  private renderMode: RenderMode;
  private edgeThresholdAngle: number;
  private transparency: number;
  private frameRequested = false;
  private loadRenderGeneration = 0;
  private readonly delayedRenderTimers = new Set<number>();
  private disposed = false;

  constructor(
    private readonly container: HTMLElement,
    options: ModelryxViewerOptions = {}
  ) {
    this.profile = options.displayProfile ?? 'cad';
    this.renderMode = options.renderMode ?? 'shaded-edges';
    this.edgeThresholdAngle = options.edgeThresholdAngle ?? 20;
    this.transparency = this.normalizeTransparency(options.transparency ?? 0);
    this.projection = options.projection ?? 'perspective';
    this.upAxis = options.upAxis ?? 'z';
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: false });
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;
    this.renderer.toneMapping = STUDIO_TONE_MAPPING;
    this.renderer.toneMappingExposure = 1;
    this.renderer.localClippingEnabled = true;
    this.renderer.setPixelRatio(Math.min(window.devicePixelRatio, options.maxPixelRatio ?? 2));
    this.renderer.domElement.className = 'modelryx-viewer-canvas';
    // The host may keep loading, tooltip, and empty-state overlays in the
    // viewer container. Replace only an older renderer canvas, not host UI.
    this.container
      .querySelectorAll(':scope > .modelryx-viewer-canvas')
      .forEach((canvas) => canvas.remove());
    this.container.prepend(this.renderer.domElement);

    this.camera.fov = FIELD_OF_VIEW[this.projection];
    this.camera.position.copy(viewDirection('iso', this.upAxis)).multiplyScalar(5);
    this.controls = this.createControls();
    this.orbitDrag = new OrbitDrag(this.renderer.domElement, (pixels) => {
      const { clientHeight } = this.renderer.domElement;
      orbitBy(this.camera, this.controls.target, pixels, clientHeight);
      this.invalidate();
    });
    this.scene.add(
      this.groundShadow.object,
      this.modelRoot,
      this.batches.root,
      this.sectionFaces,
      this.jointMarkers,
      this.clashRoot,
      this.annotations.root,
      this.measurementRoot,
      this.snapPreview,
      this.hoverOverlays,
      this.selectionOverlays
    );
    this.setupLighting();
    this.pmrem = new THREE.PMREMGenerator(this.renderer);
    this.updateEnvironment();
    this.contactShading = new ContactShading(this.scene, this.camera);
    this.batches.support(this.groundShadow.depth);
    this.batches.support(this.contactShading.material);
    this.raycaster.layers.enableAll();
    this.setDisplayProfile(this.profile);
    this.setRenderMode(this.renderMode);
    this.renderer.domElement.addEventListener('pointerdown', this.handlePointerDown);
    this.renderer.domElement.addEventListener('pointerup', this.handlePointerUp);
    this.renderer.domElement.addEventListener('pointercancel', this.handlePointerCancel);
    this.renderer.domElement.addEventListener('pointermove', this.handlePointerMove);
    this.renderer.domElement.addEventListener('pointerleave', this.handlePointerLeave);
    this.renderer.domElement.addEventListener('contextmenu', this.handleCanvasContextMenu);
    this.renderer.domElement.addEventListener('webglcontextrestored', this.handleContextRestored);
    this.resizeObserver = new ResizeObserver(() => this.resize());
    this.resizeObserver.observe(this.container);
    this.resize();
  }

  async load(source: string | Blob | ArrayBuffer, options: LoadOptions = {}): Promise<void> {
    this.assertActive();
    this.clear();
    this.loading = true;
    this.emit('loadingChanged', { loading: true });
    try {
      if (options.signal?.aborted)
        throw new DOMException('Model loading was aborted.', 'AbortError');
      await this.waitForLayout();
      const pfg = await this.loadPfg(source, options);
      const gltf = pfg ? await this.parseGltf(pfg.glb) : await this.loadGltf(source, options);
      if (options.signal?.aborted)
        throw new DOMException('Model loading was aborted.', 'AbortError');
      this.modelRoot.add(gltf.scene);
      gltf.scene.updateMatrixWorld(true);
      this.prepareSurfaces(gltf.scene);
      this.indexParts(gltf.scene);
      this.measurementMarkerSize = Math.max(
        new THREE.Box3().setFromObject(this.modelRoot).getSize(new THREE.Vector3()).length() *
          0.006,
        0.0005
      );
      this.fitAll();
      this.applyRenderMode();
      this.emit('loaded', { partCount: this.partIndex.size });
      if (pfg) this.setBom(this.parseBom(pfg.bom));
      else {
        await this.loadMatchingBom(source);
        if (!this.bom) this.loadEmbeddedHierarchy(gltf.scene);
      }
      this.resize();
      this.renderNow();
      this.renderAfterLayoutSettles();
      this.warmUpAfterLoad();
      await this.commitInitialPresentation();
    } catch (error) {
      const viewerError =
        error instanceof Error ? error : new Error('Unable to load the GLB model.');
      this.emit('loadError', viewerError);
      throw viewerError;
    } finally {
      this.loading = false;
      this.invalidate();
      this.emit('loadingChanged', { loading: false });
    }
  }

  async loadComparison(
    fromSource: string | Blob | ArrayBuffer,
    toSource: string | Blob | ArrayBuffer,
    options: ComparisonLoadOptions = {}
  ): Promise<void> {
    this.assertActive();
    this.clear();
    this.loading = true;
    this.emit('loadingChanged', { loading: true });
    try {
      if (options.signal?.aborted)
        throw new DOMException('Model loading was aborted.', 'AbortError');
      await this.waitForLayout();
      const [fromPfg, toPfg] = await Promise.all([
        this.loadPfg(fromSource, options),
        this.loadPfg(toSource, options),
      ]);
      const [fromGltf, toGltf] = await Promise.all([
        fromPfg ? this.parseGltf(fromPfg.glb) : this.loadGltf(fromSource, options),
        toPfg ? this.parseGltf(toPfg.glb) : this.loadGltf(toSource, options),
      ]);
      if (options.signal?.aborted)
        throw new DOMException('Model loading was aborted.', 'AbortError');
      this.comparisonFromRoot = new THREE.Group();
      this.comparisonToRoot = new THREE.Group();
      this.comparisonFromRoot.name = 'modelryx-comparison-from';
      this.comparisonToRoot.name = 'modelryx-comparison-to';
      this.comparisonFromRoot.add(fromGltf.scene);
      this.comparisonToRoot.add(toGltf.scene);
      this.modelRoot.add(this.comparisonFromRoot, this.comparisonToRoot);
      this.prepareSurfaces(this.modelRoot);
      this.indexParts(this.comparisonFromRoot);
      this.indexParts(this.comparisonToRoot);
      this.modelRoot.updateMatrixWorld(true);
      this.modelRoot.traverse((object) => {
        if (object instanceof THREE.Mesh)
          this.comparisonShapes.set(object, { plain: object.geometry });
      });
      this.differences = compareParts(
        this.comparedParts(this.comparisonFromRoot, fromPfg?.bom ?? options.structures?.[0]),
        this.comparedParts(this.comparisonToRoot, toPfg?.bom ?? options.structures?.[1])
      );
      this.setComparisonMode('changes');
      this.measurementMarkerSize = Math.max(
        new THREE.Box3().setFromObject(this.modelRoot).getSize(new THREE.Vector3()).length() *
          0.006,
        0.0005
      );
      this.fitAll();
      this.applyRenderMode();
      this.emit('comparisonLoaded', {
        fromPartCount: this.countParts(this.comparisonFromRoot),
        toPartCount: this.countParts(this.comparisonToRoot),
        mode: this.comparisonMode,
      });
      this.resize();
      this.renderNow();
      this.renderAfterLayoutSettles();
      this.warmUpAfterLoad();
      await this.commitInitialPresentation();
    } catch (error) {
      const viewerError =
        error instanceof Error ? error : new Error('Unable to load comparison models.');
      this.emit('loadError', viewerError);
      throw viewerError;
    } finally {
      this.loading = false;
      this.invalidate();
      this.emit('loadingChanged', { loading: false });
    }
  }

  setComparisonMode(mode: ComparisonMode): void {
    this.assertActive();
    if (!this.comparisonFromRoot || !this.comparisonToRoot) {
      throw new Error('No revision comparison is loaded.');
    }
    this.comparisonMode = mode;
    this.comparisonFromRoot.visible = mode !== 'to';
    this.comparisonToRoot.visible = mode !== 'from';
    this.showComparison();
  }

  /** What happened to each part, in the order in which it was found. */
  getPartChanges(): PartChange[] {
    return this.differences.map(({ status, before, after, within }) => ({
      status,
      name: (after ?? before)!.name,
      occurrenceIds: [...new Set([before?.id, after?.id])].filter((id): id is string => !!id),
      within,
    }));
  }
  /** Shows only parts to which one of these things happened. For the `changes` mode. */
  setShownStatuses(statuses: Iterable<PartStatus>): void {
    this.shownStatuses = new Set(statuses);
    if (this.comparisonFromRoot) this.showComparison();
  }
  /** Highlights one entry of `getPartChanges` and brings it into the picture. */
  showPartChange(index: number): void {
    const difference = this.differences[index];
    if (!difference) return;
    const part = (difference.after ?? difference.before)!;
    this.setSelectionObjects(part.meshes, [part.partId], 'api', [part.id]);
    this.fitObject([...(difference.before?.meshes ?? []), ...(difference.after?.meshes ?? [])]);
  }

  private comparedParts(root: THREE.Object3D, structure: string | undefined): ComparedPart[] {
    const names = new Map<string, string>();
    if (structure)
      try {
        this.parseBom(structure).items.forEach((item) =>
          [item.occurrenceId, ...(item.renderOccurrenceIds ?? [item.renderOccurrenceId])].forEach(
            (id) => id && !names.has(id) && names.set(id, item.name)
          )
        );
      } catch {
        /* Without names the parts are listed by their IDs. */
      }
    const parts = new Map<string, ComparedPart>();
    root.traverse((object) => {
      if (!(object instanceof THREE.Mesh) || !object.visible) return;
      if (!object.geometry.getAttribute('position')?.count) return;
      const metadata = this.findMetadata(object);
      const id = metadata?.occurrenceId ?? metadata?.partId ?? (object.name || 'model');
      const part = parts.get(id);
      if (part) part.meshes.push(object);
      else
        parts.set(id, {
          id,
          // A plain STEP part has no name of its own.
          name:
            names.get(id) ??
            (metadata?.partId === 'step-model' ? 'Part' : (metadata?.partId ?? id)),
          partId: metadata?.partId ?? id,
          meshes: [object],
        });
    });
    return [...parts.values()];
  }

  private comparisonLook(name: string, mesh: THREE.Mesh): THREE.Material {
    const flat = !mesh.geometry.getAttribute('normal');
    const key = `${name}${flat ? ' flat' : ''}`;
    let look = this.comparisonLooks.get(key);
    if (!look) {
      const { color, opacity } = COMPARISON_LOOKS[name];
      look = new THREE.MeshStandardMaterial({
        color,
        opacity,
        transparent: opacity < 1,
        depthWrite: opacity === 1,
        visible: opacity > 0,
        metalness: 0.1,
        roughness: 0.5,
        side: THREE.DoubleSide,
        flatShading: flat,
        polygonOffset: true,
        polygonOffsetFactor: 1,
        polygonOffsetUnits: 1,
      });
      this.comparisonLooks.set(key, look);
    }
    return look;
  }

  private showComparison(): void {
    this.comparisonWithoutEdges.clear();
    const plain = (mesh: THREE.Mesh, look: string, visible = true) => {
      mesh.geometry = this.comparisonShapes.get(mesh)!.plain;
      mesh.material = this.comparisonLook(look, mesh);
      mesh.visible = visible;
    };
    const marked = (mesh: THREE.Mesh, areas: boolean[], look: string, rest: string) => {
      const shape = this.comparisonShapes.get(mesh)!;
      shape.marked ??= withMarkedTriangles(shape.plain, areas);
      mesh.geometry = shape.marked;
      mesh.material = [this.comparisonLook(rest, mesh), this.comparisonLook(look, mesh)];
      mesh.visible = areas.includes(true) || rest !== 'nothing';
    };
    if (this.comparisonMode !== 'changes') {
      this.differences.forEach(({ before, after }) => {
        before?.meshes.forEach((mesh) => plain(mesh, 'before'));
        after?.meshes.forEach((mesh) => plain(mesh, 'after'));
      });
    } else {
      // With nothing to point out, or only one part, the model is easier to read when solid.
      const same = (status: PartStatus) => status === 'unchanged' || status === 'similar';
      const quiet = this.differences.every(({ status }) => same(status)) ? 'rest' : 'ghost';
      this.differences.forEach(({ status, before, after, areas }) => {
        const shown = this.shownStatuses.has(status);
        after?.meshes.forEach((mesh, i) => {
          if (areas && shown) marked(mesh, areas.after[i], 'changed', 'rest');
          else plain(mesh, same(status) ? quiet : status, shown);
          if (same(status) && quiet === 'ghost') this.comparisonWithoutEdges.add(mesh);
        });
        before?.meshes.forEach((mesh, i) => {
          if (areas && shown) marked(mesh, areas.before[i], 'changed-away', 'nothing');
          else if (status === 'removed') plain(mesh, 'removed', shown);
          else plain(mesh, 'moved-away', shown && status === 'moved');
          if (status !== 'removed') this.comparisonWithoutEdges.add(mesh);
        });
      });
    }
    this.applyRenderMode();
    this.rebuildSelectionOverlays();
  }

  getComparisonMode(): ComparisonMode {
    return this.comparisonMode;
  }

  clear(): void {
    this.clearMeasurements();
    this.stopPlacing();
    this.setPins([]);
    this.clearClash();
    this.showAnnotations(undefined);
    this.annotations.clear();
    this.colorParts(undefined);
    this.shapesById = undefined;
    this.setSection(undefined);
    this.disposeObject(this.sectionFaces);
    this.sectionFaces.clear();
    this.explosion = 0;
    this.explodeMoves = undefined;
    this.jointMarkers.visible = true;
    this.selected.clear();
    this.selectedOccurrenceIds.clear();
    this.selectedObjects = [];
    this.clearHover();
    this.partIndex.clear();
    this.occurrenceIndex.clear();
    this.comparisonFromRoot = undefined;
    this.comparisonToRoot = undefined;
    this.differences = [];
    this.edgeShapes.clear();
    this.comparisonShapes.forEach(({ plain, marked }) => {
      plain.dispose();
      marked?.dispose();
    });
    this.comparisonShapes.clear();
    this.comparisonWithoutEdges.clear();
    this.comparisonLooks.forEach((look) => look.dispose());
    this.comparisonLooks.clear();
    this.shownStatuses = new Set(PART_STATUSES);
    this.jointMarkers.clear();
    if (this.bom) {
      this.bom = undefined;
      this.emit('bomCleared', undefined);
    }
    this.selectionOverlays.clear();
    this.batches.clear();
    this.batchesOutdated = true;
    while (this.modelRoot.children.length)
      this.disposeObject(this.modelRoot.remove(this.modelRoot.children[0]));
    this.invalidate();
  }

  async loadBom(source: string | Blob | ArrayBuffer): Promise<ModelryxBom> {
    this.assertActive();
    const text =
      typeof source === 'string'
        ? await (await fetch(source)).text()
        : new TextDecoder().decode(source instanceof Blob ? await source.arrayBuffer() : source);
    return this.setBom(this.parseBom(text));
  }

  getBom(): ModelryxBom | undefined {
    return this.bom;
  }
  getBomItem(occurrenceId: string): ModelryxBomItem | undefined {
    return this.bom && this.structureOf(this.bom).items.get(occurrenceId);
  }
  getSelectedOccurrences(): ModelryxBomItem[] {
    return [...this.selectedOccurrenceIds]
      .map((id) => this.getBomItem(id))
      .filter((item): item is ModelryxBomItem => Boolean(item));
  }
  selectOccurrence(occurrenceId: string): void {
    this.selectOccurrences([occurrenceId]);
  }
  toggleOccurrence(occurrenceId: string, source: 'viewer' | 'api' = 'api'): void {
    const occurrenceIds = new Set(this.selectedOccurrenceIds);
    if (occurrenceIds.has(occurrenceId)) occurrenceIds.delete(occurrenceId);
    else occurrenceIds.add(occurrenceId);
    this.selectOccurrences([...occurrenceIds], source);
  }
  hideOccurrence(occurrenceId: string): void {
    this.setOccurrencesVisible([occurrenceId], false);
  }
  showOccurrence(occurrenceId: string): void {
    this.setOccurrencesVisible([occurrenceId], true);
  }
  hideOccurrences(occurrenceIds: string[]): void {
    this.setOccurrencesVisible(occurrenceIds, false);
  }
  showOccurrences(occurrenceIds: string[]): void {
    this.setOccurrencesVisible(occurrenceIds, true);
  }
  isOccurrenceVisible(occurrenceId: string): boolean | undefined {
    const objects = this.objectsForOccurrence(occurrenceId);
    return objects.length ? objects.some((object) => object.visible) : undefined;
  }
  /** Structure items that have a shape in the model, their own or through an item below them. */
  occurrencesWithShape(): Set<string> {
    const result = new Set<string>();
    const parents = new Map(
      this.bom?.items.map((item) => [item.occurrenceId, item.parentOccurrenceId])
    );
    const add = (occurrenceId: string) => {
      let id: string | undefined = occurrenceId;
      while (id && !result.has(id)) {
        result.add(id);
        id = parents.get(id);
      }
    };
    this.bom?.items.forEach((item) => {
      const renderIds = item.renderOccurrenceIds?.length
        ? item.renderOccurrenceIds
        : [item.renderOccurrenceId ?? item.occurrenceId];
      if (renderIds.some((id) => this.occurrenceIndex.has(id))) add(item.occurrenceId);
    });
    // Solids can be indexed below their component, as in `model/335/328/2F4`.
    this.occurrenceIndex.forEach((_objects, indexedId) => {
      for (
        let end = indexedId.lastIndexOf('/');
        end > 0;
        end = indexedId.lastIndexOf('/', end - 1)
      ) {
        const id = indexedId.slice(0, end);
        if (parents.has(id)) add(id);
      }
    });
    return result;
  }
  isolateOccurrence(occurrenceId: string): void {
    this.isolateOccurrences([occurrenceId]);
  }
  isolateOccurrences(occurrenceIds: string[]): void {
    const keep = new Set(occurrenceIds.flatMap((id) => this.objectsForOccurrence(id)));
    this.partIndex.forEach((objects) =>
      objects.forEach((object) => {
        object.visible = keep.has(object);
      })
    );
    this.rebuildSelectionOverlays();
    this.modelChanged();
  }

  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    this.clear();
    this.resizeObserver.disconnect();
    window.clearTimeout(this.shadingTimer);
    window.clearTimeout(this.redrawnTimer);
    window.clearTimeout(this.pinTimer);
    this.controls.removeEventListener('change', this.invalidate);
    this.controls.dispose();
    this.orbitDrag.dispose();
    this.groundShadow.dispose();
    this.contactShading.dispose();
    this.edgeMaterial.dispose();
    this.sectionEdgeMaterial.dispose();
    this.gltfLoaders.dracoLoader.dispose();
    this.renderer.domElement.removeEventListener('pointerdown', this.handlePointerDown);
    this.renderer.domElement.removeEventListener('pointerup', this.handlePointerUp);
    this.renderer.domElement.removeEventListener('pointercancel', this.handlePointerCancel);
    this.renderer.domElement.removeEventListener('pointermove', this.handlePointerMove);
    this.renderer.domElement.removeEventListener('pointerleave', this.handlePointerLeave);
    this.renderer.domElement.removeEventListener('contextmenu', this.handleCanvasContextMenu);
    this.renderer.domElement.removeEventListener(
      'webglcontextrestored',
      this.handleContextRestored
    );
    this.delayedRenderTimers.forEach((timer) => window.clearTimeout(timer));
    this.delayedRenderTimers.clear();
    this.selectionMaterial.dispose();
    this.selectionEdgeMaterial.dispose();
    this.paintedSelectionEdges.dispose();
    this.hoverMaterial.dispose();
    this.hoverEdgeMaterial.dispose();
    this.clashMaterial.dispose();
    this.annotations.dispose();
    this.measurementPointGeometry.dispose();
    this.measurementPointMaterial.dispose();
    this.measurementLineMaterial.dispose();
    this.environment?.dispose();
    this.pmrem.dispose();
    this.renderer.dispose();
    this.renderer.domElement.remove();
    this.listeners.clear();
  }

  /** `covered` is the share of the picture that a panel covers from the left. */
  /** With `visible`, only what is not hidden. */
  fitAll(covered = 0, visible = false): void {
    const model = visible ? this.visibleBox() : undefined;
    this.fitBox(
      (model ?? new THREE.Box3().setFromObject(this.modelRoot)).union(this.annotations.bounds()),
      covered
    );
  }
  private visibleBox(): THREE.Box3 | undefined {
    const box = new THREE.Box3();
    new Set([...this.partIndex.values()].flat()).forEach((object) => {
      if (this.isVisibleInScene(object)) box.expandByObject(object);
    });
    return box.isEmpty() ? undefined : box;
  }
  /** Frames the currently visible model objects without changing the view direction. */
  fitVisible(): void {
    const visibleObjects = [...new Set([...this.partIndex.values()].flat())].filter((object) =>
      this.isVisibleInScene(object)
    );
    if (visibleObjects.length) this.fitObject(visibleObjects);
  }
  fitSelection(): void {
    const visibleSelection = this.selectedObjects.filter((object) => this.isVisibleInScene(object));
    if (visibleSelection.length) this.fitObject(visibleSelection);
  }

  /** Cuts the model open and fills the cut faces. Pass undefined to show it whole again. */
  setSection(section: SectionView | undefined): void {
    const toggled = Boolean(section) !== Boolean(this.section);
    this.section = section && {
      ...section,
      position: THREE.MathUtils.clamp(section.position, 0, 1),
    };
    this.placeSectionPlane();
    if (toggled) {
      const planes = section ? [this.sectionPlane] : null;
      [
        this.edgeMaterial,
        this.selectionMaterial,
        this.selectionEdgeMaterial,
        this.paintedSelectionEdges,
        this.hoverMaterial,
        this.hoverEdgeMaterial,
      ].forEach((material) => (material.clippingPlanes = planes));
      this.annotations.setClipping(planes);
      this.groundShadow.setClipping(planes);
      this.contactShading.setClipping(section ? [this.sectionShadingPlane] : null);
      this.applyRenderMode();
    }
    this.clearHover();
    this.modelChanged();
  }
  /**
   * Cuts through the middle of these parts, or of the whole model, and opens the side that faces
   * the user. Of several parts, the cut goes through as many as it can. With a position, the cut
   * is there instead.
   */
  cutThrough(occurrenceIds?: string[], axis?: SectionAxis, position?: number): void {
    const facing = this.camera.position.clone().sub(this.controls.target).normalize();
    // In a view from a corner the axes face the user alike, and the cut stands upright.
    const upright = axisOf(this.upAxis);
    const sides = (['x', 'y', 'z'] as SectionAxis[]).filter((side) => side !== upright);
    sides.push(upright);
    const across =
      axis ??
      sides.reduce((best, side) =>
        Math.abs(facing[side]) > Math.abs(facing[best]) + 0.1 ? side : best
      );
    const flipped = this.sectionFacesAway(across);
    const model = this.meshBounds(this.modelRoot);
    const spans = (occurrenceIds ?? [])
      .map((id) => {
        const box = new THREE.Box3();
        this.objectsForOccurrence(id).forEach((object) => box.union(this.meshBounds(object)));
        return box;
      })
      .filter((box) => !box.isEmpty())
      .map(({ min, max }) => ({ from: min[across], to: max[across] }));
    const depth = model.max[across] - model.min[across];
    if (position !== undefined || !spans.length || !(depth > 0)) {
      this.setSection({ axis: across, position: position ?? 0.5, flipped });
      return;
    }
    const met = (at: number) => spans.filter(({ from, to }) => from <= at && at <= to).length;
    const [place] = spans
      .map(({ from, to }) => (from + to) / 2)
      .map((at) => ({ at, count: met(at) }))
      .sort((a, b) => b.count - a.count);
    this.setSection({ axis: across, position: (place.at - model.min[across]) / depth, flipped });
  }
  /**
   * Moves the cut as the user sees it, by a share of the size of the model. False if there is no
   * cut, or if it only moves in other directions on the screen.
   */
  moveSection(toward: ScreenDirection, by: number): boolean {
    if (!this.section) return false;
    this.camera.updateMatrixWorld();
    const column = { left: 0, right: 0, up: 1, down: 1, nearer: 2, farther: 2 }[toward];
    const way = new THREE.Vector3().setFromMatrixColumn(this.camera.matrixWorld, column);
    if (toward === 'left' || toward === 'down' || toward === 'farther') way.negate();
    const along = way[this.section.axis];
    if (Math.abs(along) < 0.15) return false;
    this.setSection({
      ...this.section,
      position: this.section.position + Math.sign(along) * by,
    });
    return true;
  }
  getSection(): SectionView | undefined {
    return this.section && { ...this.section };
  }
  /** Coordinate of the cut on its axis, in millimetres. */
  getSectionCoordinate(): number | undefined {
    return (
      this.section &&
      -this.sectionPlane.constant * this.sectionPlane.normal[this.section.axis] * 1000
    );
  }
  /** Whether a cut on this axis must be flipped to open the side that faces the user. */
  sectionFacesAway(axis: SectionAxis): boolean {
    return this.camera.position[axis] < this.controls.target[axis];
  }

  /** True when the model has at least two components that can come apart. */
  canExplode(): boolean {
    return this.getExplodeMoves().some(({ offset }) => offset.lengthSq() > 0);
  }
  getExplosion(): number {
    return this.explosion;
  }
  /** Moves components away from the center of their assembly. 0 is assembled, 1 the furthest. */
  setExplosion(amount: number): void {
    const next = THREE.MathUtils.clamp(amount, 0, 1);
    if (next === this.explosion) return;
    const moves = this.getExplodeMoves();
    const before = this.visibleBounds().getBoundingSphere(new THREE.Sphere()).radius;
    this.explosion = next;
    // Points picked earlier would stay behind when the components move.
    this.clearMeasurements();
    this.clearHover();
    const moved = new Map<THREE.Object3D, THREE.Vector3>();
    const parentTurn = new THREE.Matrix3();
    moves.forEach(({ mesh, home, offset }) => {
      moved.set(mesh, offset);
      const shift = offset.clone();
      // A mesh inside another one already moves with it.
      for (let above = mesh.parent; above; above = above.parent) {
        const carried = moved.get(above);
        if (!carried) continue;
        shift.sub(carried);
        break;
      }
      if (mesh.parent)
        shift.applyMatrix3(parentTurn.setFromMatrix4(mesh.parent.matrixWorld).invert());
      mesh.position.copy(home).addScaledVector(shift, next);
      mesh.updateMatrix();
    });
    this.modelRoot.updateMatrixWorld(true);
    // Joints are placed for the assembled model, and so are annotations.
    this.jointMarkers.visible = next === 0;
    this.annotations.setAssembled(next === 0);
    this.selectionOverlays.children.forEach((overlay) =>
      overlay.matrix.copy((overlay.userData[SOURCE_MESH] as THREE.Mesh).matrixWorld)
    );
    const after = this.visibleBounds().getBoundingSphere(new THREE.Sphere()).radius;
    if (before > 0 && after > 0) {
      const { target } = this.controls;
      this.camera.position
        .sub(target)
        .multiplyScalar(after / before)
        .add(target);
    }
    this.placeSectionPlane();
    this.modelChanged();
  }

  /**
   * The visible shapes with the parts that they belong to, placed as in the assembled model.
   * `selected` are structure items; then only their parts are compared with the others, or with
   * those of `against`.
   */
  getClashInput(
    selected?: string[],
    against?: string[]
  ): {
    input: ClashInput;
    parts: number;
    hidden: number;
    chosen: number;
    others: number;
  } {
    this.modelRoot.updateMatrixWorld(true);
    const componentOf = clashComponents(this.bom?.items ?? []);
    const input: ClashInput = { geometries: [], shapes: [] };
    const known = new Map<THREE.BufferGeometry, number>();
    const visible = new Set<string>();
    const all = new Set<string>();
    // An item below a joint only repeats a part, so the shapes count and not the items.
    const wanted = new Set(this.meshesOf(selected ?? []));
    const only = new Set<string>();
    const wantedOthers = new Set(this.meshesOf(against ?? []));
    const others = new Set<string>();
    this.getExplodeMoves().forEach(({ mesh, offset }) => {
      const metadata = this.findMetadata(mesh);
      const component = componentOf(metadata?.occurrenceId ?? metadata?.partId ?? WHOLE_MODEL);
      const position = mesh.geometry.getAttribute('position');
      if (component === undefined || !position) return;
      all.add(component);
      if (!this.isVisibleInScene(mesh)) return;
      visible.add(component);
      if (wanted.has(mesh)) only.add(component);
      if (wantedOthers.has(mesh)) others.add(component);
      let geometry = known.get(mesh.geometry);
      if (geometry === undefined) {
        geometry = input.geometries.length;
        known.set(mesh.geometry, geometry);
        const { index } = mesh.geometry;
        const positions = new Float32Array(position.count * 3);
        for (let v = 0; v < position.count; v += 1)
          positions.set([position.getX(v), position.getY(v), position.getZ(v)], v * 3);
        input.geometries.push({
          positions,
          ...(index && { indices: Uint32Array.from(index.array) }),
        });
      }
      const matrix = mesh.matrixWorld.toArray();
      offset.toArray().forEach((value, i) => (matrix[12 + i] -= value * this.explosion));
      input.shapes.push({ component, geometry, matrix });
    });
    if (selected) input.only = [...only];
    if (against) input.against = [...others];
    return {
      input,
      parts: visible.size,
      hidden: all.size - visible.size,
      chosen: only.size,
      others: others.size,
    };
  }
  /** Whether the model has at least two parts to compare. */
  canClash(): boolean {
    const componentOf = clashComponents(this.bom?.items ?? []);
    const parts = new Set([...this.shapes().keys()].map(componentOf));
    parts.delete(undefined);
    return parts.size > 1;
  }
  /** Shows only these two parts, see-through and assembled, with the space that both take up. */
  showClash(components: string[], overlap: ClashPlace['overlap']): void {
    this.assertActive();
    this.clearClash();
    this.setExplosion(0);
    this.setSection(undefined);
    this.selectOccurrences([]);
    this.isolateOccurrences(components);
    this.setTransparency(CLASH_TRANSPARENCY);
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.BufferAttribute(overlap.positions, 3));
    geometry.setIndex(new THREE.BufferAttribute(overlap.indices, 1));
    this.clashRoot.add(new THREE.Mesh(geometry, this.clashMaterial));
    const box = new THREE.Box3().setFromObject(this.clashRoot);
    // A small overlap needs some of the parts around it, to be recognized.
    const around = this.visibleBounds().getSize(new THREE.Vector3()).length() * CLASH_SURROUNDINGS;
    const size = box.getSize(new THREE.Vector3()).length();
    this.fitBox(box.expandByScalar(Math.max(size, around) / 2));
    this.modelChanged();
  }
  /** The middle of an overlap as a place on the smaller of the two parts, for a note. */
  getClashPlace(
    components: string[],
    { positions, indices }: ClashPlace['overlap']
  ): PlacePickedEvent['target'] {
    const center = new THREE.Box3().setFromArray(positions).getCenter(new THREE.Vector3());
    // A place on the overlap itself, which can be a ring around nothing.
    const point = new THREE.Vector3();
    let nearest = Infinity;
    const middle = new THREE.Vector3();
    const corner = new THREE.Vector3();
    for (let i = 0; i < indices.length; i += 3) {
      middle.set(0, 0, 0);
      for (let k = 0; k < 3; k += 1)
        middle.add(corner.fromArray(positions, indices[i + k] * 3).divideScalar(3));
      const distance = middle.distanceToSquared(center);
      if (distance >= nearest) continue;
      nearest = distance;
      point.copy(middle);
    }
    this.modelRoot.updateMatrixWorld(true);
    const smallest = this.meshesOf(components)
      .map((mesh) => ({ mesh, box: this.ownBounds(mesh) }))
      .filter(({ box }) => box.distanceToPoint(point) < 1e-5)
      .map(({ mesh, box }) => ({ mesh, size: box.getSize(corner).length() }))
      .sort((a, b) => a.size - b.size)[0];
    return smallest && this.placeOn(smallest.mesh, point);
  }
  /** The shapes of structure items, which can be groups of several. */
  private meshesOf(occurrenceIds: string[]): THREE.Mesh[] {
    const meshes = new Set<THREE.Mesh>();
    occurrenceIds.forEach((id) =>
      this.objectsForOccurrence(id).forEach((object) =>
        object.traverse((child) => child instanceof THREE.Mesh && meshes.add(child))
      )
    );
    return [...meshes];
  }
  private clearClash(): void {
    this.clashRoot.children.forEach((child) => (child as THREE.Mesh).geometry.dispose());
    this.clashRoot.clear();
    this.invalidate();
  }

  /** Reads the pictures of dimensions, tolerances and notes that belong to the open model. */
  async loadAnnotations(source: Blob | ArrayBuffer): Promise<void> {
    this.assertActive();
    const model = this.modelRoot.children[0];
    const { scene } = await this.parseGltf(
      source instanceof Blob ? await source.arrayBuffer() : source
    );
    // Another model can have been opened in the meantime.
    if (this.disposed || model !== this.modelRoot.children[0]) return this.disposeObject(scene);
    this.annotations.load(scene);
    this.invalidate();
  }
  /**
   * Shows these pictures of `loadAnnotations`. Without a mode, annotations are switched off. If they
   * are those of a view of the CAD file, its name is kept in the view state.
   */
  showAnnotations(mode: AnnotationMode | undefined, pictures: string[] = [], view?: string): void {
    this.annotationMode = mode;
    this.annotationView = mode && view;
    if (!mode) this.selectAnnotation(undefined);
    this.annotations.show(mode ? pictures : []);
    this.invalidate();
  }
  /**
   * Looks at the model as a view of the CAD system does. Its size is up to `fitAll`, once the
   * pictures of its annotations are shown.
   */
  showAnnotationView({ direction, up, section, hidden_parts = [] }: AnnotationView): void {
    this.setUpAxis(up);
    // Also what the view before this one, or the user, has hidden.
    this.showAll();
    if (hidden_parts.length) this.hideOccurrences(hidden_parts.map(({ id }) => id));
    this.setExplosion(0);
    if (section) {
      const { min, max } = this.meshBounds(this.modelRoot);
      const depth = max[section.axis] - min[section.axis];
      this.setSection({
        axis: section.axis,
        position: depth > 0 ? (section.position_mm / 1000 - min[section.axis]) / depth : 0.5,
        flipped: section.removed === 'below',
      });
    } else this.setSection(undefined);
    this.stopTurning();
    this.setViewDirection(direction);
  }
  /** Marks an annotation and the faces that it applies to. */
  selectAnnotation(target: AnnotationTarget | undefined): void {
    this.annotationLabel?.element.remove();
    this.annotationLabel = undefined;
    this.annotations.select(target);
    const faces = target && !target.picture && this.annotations.facesBox(target.id);
    if (target?.label && faces) {
      const element = document.createElement('span');
      element.className = 'measurement-label';
      element.textContent = target.label;
      this.container.append(element);
      this.annotationLabel = { position: faces.getCenter(new THREE.Vector3()), element };
    }
    this.invalidate();
  }
  /** Turns the model so that an annotation can be read, beside a panel at the left. */
  lookAtAnnotation(target: AnnotationTarget, covered = 0): void {
    const place = this.annotations.target(target);
    if (!place) return;
    const { direction, textUp, box } = place;
    if (direction) {
      const up = viewDirection('top', this.upAxis).dot(direction);
      // Straight from above or below, any turn is possible. Take the one with upright text.
      if (Math.abs(up) > 0.999 && textUp)
        direction.addScaledVector(textUp, -1e-3 * Math.sign(up)).normalize();
      this.lookFrom(direction);
    }
    // Something of the model around it shows where it is.
    const around = this.visibleBounds().getSize(new THREE.Vector3()).length() * 0.4;
    const size = box.getSize(new THREE.Vector3()).length();
    this.fitBox(box.expandByScalar(Math.max(0, around - size) / 4), covered);
  }
  private pickAnnotation({ clientX, clientY }: PointerEvent): string | undefined {
    const rect = this.renderer.domElement.getBoundingClientRect();
    const found = this.annotations.nearest(
      new THREE.Vector2(clientX - rect.left, clientY - rect.top),
      this.camera,
      new THREE.Vector2(rect.width, rect.height),
      ANNOTATION_PIXELS
    );
    if (!found) return undefined;
    const hit = this.pick(clientX, clientY);
    const distance = this.camera.position.distanceTo(found.point);
    return hit && hit.distance < distance - this.pinTolerance() ? undefined : found.picture;
  }

  /** What can have a color of its own, with what the CAD file knows about it. */
  getColorShapes(): ColorShape[] {
    const chainOf = structureChains(this.bom?.items ?? []);
    return [...this.shapes()].map(([id, meshes]) => {
      const chain = chainOf(id);
      let material = this.findMetadata(meshes[0])?.material;
      for (let i = chain.length - 1; !material && i >= 0; i -= 1) {
        if (chain[i].nodeType === 'assembly') break;
        const value = chain[i].material ?? chain[i].properties?.material;
        if (typeof value === 'string') material = value;
      }
      const path = chain.length ? chain.map((item) => item.occurrenceId) : [id];
      return { id, path, ...(material && { material }) };
    });
  }
  private shapes(): Map<string, THREE.Mesh[]> {
    if (this.shapesById) return this.shapesById;
    const shapes = new Map<string, THREE.Mesh[]>();
    this.modelRoot.traverse((object) => {
      if (!(object instanceof THREE.Mesh)) return;
      const metadata = this.findMetadata(object);
      const id = metadata?.occurrenceId ?? metadata?.partId ?? WHOLE_MODEL;
      const known = shapes.get(id);
      if (known) known.push(object);
      else shapes.set(id, [object]);
    });
    this.shapesById = shapes;
    return shapes;
  }
  /**
   * Paints shapes instead of showing their CAD colors; without colors, the CAD colors return.
   * `colorBy` names the choice in the view state. Glass and other see-through parts stay so.
   */
  colorParts(colorBy: string | undefined, colors?: ReadonlyMap<string, string>): void {
    this.colorBy = colorBy;
    if (!colors && !this.cadMaterials.size) return;
    // Parts that are painted already can be painted again without merging them anew.
    if (!colors || !this.cadMaterials.size) this.batchesOutdated = true;
    this.cadMaterials.forEach((material, mesh) => (mesh.material = material));
    this.cadMaterials.clear();
    if (colors)
      this.shapes().forEach((meshes, id) => {
        const color = colors.get(id);
        if (!color) return;
        meshes.forEach((mesh) => {
          this.cadMaterials.set(mesh, mesh.material);
          mesh.material = this.partLook(color, mesh);
        });
      });
    else {
      this.partLooks.forEach((look) => look.dispose());
      this.partLooks.clear();
    }
    this.applyRenderMode();
    this.rebuildSelectionOverlays();
  }
  private partLook(color: string, mesh: THREE.Mesh): THREE.Material {
    const cad = Array.isArray(mesh.material) ? mesh.material[0] : mesh.material;
    const opacity = this.sourceMaterialState.get(cad)?.opacity ?? cad.opacity;
    const flat = !mesh.geometry.getAttribute('normal');
    const key = `${color} ${opacity} ${flat}`;
    let look = this.partLooks.get(key);
    if (!look) {
      look = new THREE.MeshStandardMaterial({
        color,
        opacity,
        transparent: opacity < 1,
        depthWrite: opacity === 1,
        metalness: 0.1,
        roughness: 0.5,
        side: THREE.DoubleSide,
        flatShading: flat,
        polygonOffset: true,
        polygonOffsetFactor: 1,
        polygonOffsetUnits: 1,
      });
      this.partLooks.set(key, look);
    }
    return look;
  }
  selectShapes(ids: string[]): void {
    const objects = ids.flatMap((id) => this.shapes().get(id) ?? []);
    const partIds = objects.map((object) => this.findMetadata(object)?.partId);
    this.setSelectionObjects(
      objects,
      [...new Set(partIds)].filter((id): id is string => !!id),
      'api',
      ids.filter((id) => id !== WHOLE_MODEL)
    );
  }
  showShapes(ids: string[], visible: boolean): void {
    ids.forEach((id) =>
      this.shapes()
        .get(id)
        ?.forEach((mesh) => (mesh.visible = visible))
    );
    this.rebuildSelectionOverlays();
    this.modelChanged();
  }
  isAnyShapeVisible(ids: string[]): boolean {
    return ids.some((id) =>
      this.shapes()
        .get(id)
        ?.some((mesh) => mesh.visible)
    );
  }

  /** What is on the screen now, to be shown again later. Undefined without a model. */
  getViewState(): ModelViewState | undefined {
    const frame = this.modelFrame();
    if (!frame) return undefined;
    const { target } = this.controls;
    const direction = this.camera.position.clone().sub(target);
    const distance = direction.length();
    direction.normalize();
    const top = new THREE.Vector3(0, 1, 0).applyQuaternion(this.camera.quaternion);
    const tilted = top.angleTo(uprightTop(direction, this.upAxis)) > 1e-3;
    const offset = target.clone().sub(frame.center).divideScalar(frame.diagonal);
    return {
      version: 1,
      camera: {
        direction: [direction.x, direction.y, direction.z],
        target: [offset.x, offset.y, offset.z],
        size: (2 * distance * this.reach(this.camera.aspect)) / frame.diagonal,
        projection: this.projection,
        up: this.upAxis,
        ...(tilted && { top: [top.x, top.y, top.z] }),
      },
      ...(this.section && { section: { ...this.section } }),
      explosion: this.explosion,
      parts: describeParts(
        this.namedShapes().map(({ object, path }) => ({ path, hidden: !object.visible }))
      ),
      display: { mode: this.renderMode, transparency: this.transparency },
      ...(this.colorBy && { colorBy: this.colorBy }),
      ...(this.annotationMode && { pmi: this.annotationMode }),
      ...(this.annotationView !== undefined && { cadView: this.annotationView }),
      selected: [...this.selectedOccurrenceIds],
      measurements: this.measurementLabels.map(({ record }) => structuredClone(record)),
    };
  }

  /**
   * Shows a saved view. Leave out its measurements when this is not exactly the model that they
   * were made on, because their points may no longer lie on it.
   */
  applyViewState(state: ModelViewState, { measurements = true } = {}): ViewStateResult {
    this.assertActive();
    if (state.version !== 1) throw new Error('This view was saved by a newer version.');
    this.clearMeasurements();
    this.clearClash();
    // The page knows the data, and paints the parts after this.
    if (state.colorBy) this.colorBy = state.colorBy;
    else this.colorParts(undefined);
    if (state.pmi) {
      // The page knows which these are, and shows them after this.
      this.annotationMode = state.pmi;
      this.annotationView = state.cadView;
    } else this.showAnnotations(undefined);
    this.setUpAxis(state.camera.up);
    this.setProjection(state.camera.projection);
    this.setRenderMode(state.display.mode);
    this.setTransparency(state.display.transparency);
    this.setExplosion(state.explosion);
    this.setSection(state.section);

    const shapes = this.namedShapes();
    const { hidden, missing } = matchParts(
      shapes.map(({ path }) => path),
      state.parts
    );
    shapes.forEach(({ object }, i) => (object.visible = !hidden[i]));
    const missingIds = new Set(missing);
    state.selected.forEach((id) => {
      if (!this.getBomItem(id) && !this.occurrenceIndex.has(id)) missingIds.add(id);
    });
    this.selectOccurrences(state.selected);
    this.modelChanged();

    const frame = this.modelFrame();
    if (frame) {
      this.stopTurning();
      const { direction, target, size, top } = state.camera;
      const distance = (size * frame.diagonal) / 2 / this.reach(this.camera.aspect);
      this.controls.target
        .set(...target)
        .multiplyScalar(frame.diagonal)
        .add(frame.center);
      this.camera.position
        .set(...direction)
        .normalize()
        .multiplyScalar(distance)
        .add(this.controls.target);
      if (top) this.camera.up.set(...top).normalize();
      else
        this.camera.up.copy(
          uprightTop(this.camera.position.clone().sub(this.controls.target), this.upAxis)
        );
      this.controls.update();
    }
    if (measurements) this.restoreMeasurements(state.measurements);
    this.invalidate();
    return {
      missingParts: missingIds.size,
      measurementsLeftOut: measurements ? 0 : state.measurements.length,
    };
  }

  /** Whether the picture is still that of a state from `getViewState`. */
  isShowing(state: ModelViewState): boolean {
    const now = this.getViewState();
    return !!now && sameViewState(now, state);
  }

  private restoreMeasurements(records: ViewMeasurement[]): void {
    const type = this.measurementType;
    this.restoringMeasurements = true;
    try {
      records.forEach((record) => {
        this.measurementType = record.type;
        if (record.type === 'edge' || record.type === 'diameter')
          this.addEdgeMeasurement(restoreEdge(record));
        else record.points.forEach((point) => this.addMeasurementPoint(fromPoint(point)));
      });
    } finally {
      this.restoringMeasurements = false;
      this.measurementType = type;
    }
  }

  /** Middle and size of the assembled model, which do not change while it is exploded. */
  private modelFrame(): { center: THREE.Vector3; diagonal: number } | undefined {
    this.modelRoot.updateMatrixWorld(true);
    const box = new THREE.Box3();
    this.getExplodeMoves().forEach(({ mesh, offset }) =>
      box.union(this.ownBounds(mesh).translate(offset.clone().multiplyScalar(-this.explosion)))
    );
    const diagonal = box.getSize(new THREE.Vector3()).length();
    return diagonal > 0 ? { center: box.getCenter(new THREE.Vector3()), diagonal } : undefined;
  }

  /** Every shape that can be hidden, with its place in the structure. */
  private namedShapes(): Array<{ object: THREE.Object3D; path: string[] }> {
    const chainOf = structureChains(this.bom?.items ?? []);
    const paths = new Map<THREE.Object3D, string[]>();
    this.partIndex.forEach((objects) => objects.forEach((object) => paths.set(object, [])));
    this.occurrenceIndex.forEach((objects, id) => {
      const path = chainOf(id).map((item) => item.occurrenceId);
      // One item can have several solids that are hidden one by one.
      if (!path.includes(id)) path.push(id);
      objects.forEach((object) => paths.set(object, path));
    });
    return [...paths].map(([object, path]) => ({ object, path }));
  }

  /** The next click on the model chooses a place on a part. Dragging still turns the model. */
  startPlacing(): void {
    this.cancelMeasurement();
    this.placing = true;
    this.click.cancel();
    this.renderer.domElement.style.cursor = 'crosshair';
  }
  stopPlacing(): void {
    if (!this.placing) return;
    this.placing = false;
    this.click.cancel();
    this.renderer.domElement.style.cursor = '';
  }

  /** Marks places on the model. Their positions in the picture are reported by `pinsMoved`. */
  setPins(pins: ModelPin[]): void {
    const states = new Map(this.pins.map(({ pin, state }) => [pin.id, state]));
    const had = this.pins.length > 0;
    this.pins = pins.map((pin) => ({ pin, state: states.get(pin.id) ?? 'shown' }));
    this.pinsOutdated = true;
    if (pins.length) this.invalidate();
    else if (had) this.emit('pinsMoved', []);
  }
  /** What this model has at a place: the part as it was, one of another size, or nothing. */
  comparePlace({ occurrenceId, place }: Omit<ModelPin, 'id'>): 'same' | 'resized' | 'missing' {
    const frame = this.partFrame(occurrenceId);
    if (!frame) return 'missing';
    return hasAnotherSize(place.size, frame.size) ? 'resized' : 'same';
  }

  /**
   * Shifts the picture when a place lies under something on the page, given in pixels from the
   * top left of the picture. The direction and the size of the picture stay.
   */
  uncoverPlace(
    { occurrenceId, place }: Omit<ModelPin, 'id'>,
    covered: { right: number; bottom: number },
    margin = 36
  ): void {
    const point = this.partFrame(occurrenceId)?.pointOf(place);
    if (!point) return;
    const { clientWidth, clientHeight } = this.renderer.domElement;
    this.camera.updateMatrixWorld();
    const projected = point.clone().project(this.camera);
    const x = (projected.x * 0.5 + 0.5) * clientWidth;
    const y = (-projected.y * 0.5 + 0.5) * clientHeight;
    const right = covered.right + margin - x;
    const down = covered.bottom + margin - y;
    if (right <= 0 || down <= 0) return;
    // To the side of the panel or below it, where more of the picture is free.
    const freeWidth = clientWidth - covered.right;
    const freeHeight = clientHeight - covered.bottom;
    if (Math.max(freeWidth, freeHeight) < 2 * margin) return;
    const beside = freeWidth / clientWidth >= freeHeight / clientHeight;
    const depth = -point.clone().applyMatrix4(this.camera.matrixWorldInverse).z;
    const perPixel =
      (2 * depth * Math.tan(THREE.MathUtils.degToRad(this.camera.fov) / 2)) / clientHeight;
    const shift = new THREE.Vector3(beside ? -right : 0, beside ? 0 : down, 0)
      .multiplyScalar(perPixel)
      .applyQuaternion(this.camera.quaternion);
    this.camera.position.add(shift);
    this.controls.target.add(shift);
    this.controls.update();
    this.invalidate();
  }
  /** Whether a place on this part can be shown. */
  hasPart(occurrenceId: string): boolean {
    return this.partMeshes(occurrenceId).length > 0;
  }

  private partMeshes(occurrenceId: string): THREE.Mesh[] {
    const objects = this.occurrenceIndex.get(occurrenceId) ?? this.partIndex.get(occurrenceId);
    const meshes = (objects ?? []).filter(
      (object): object is THREE.Mesh => object instanceof THREE.Mesh
    );
    if (!objects && occurrenceId === WHOLE_MODEL)
      this.modelRoot.traverse((object) => {
        if (object instanceof THREE.Mesh) meshes.push(object);
      });
    return meshes;
  }
  private partFrame(occurrenceId: string): PartFrame | undefined {
    const meshes = this.partMeshes(occurrenceId);
    if (!meshes.length) return undefined;
    this.modelRoot.updateMatrixWorld(true);
    let node: THREE.Object3D | null = occurrenceId === WHOLE_MODEL ? this.modelRoot : meshes[0];
    while (node && node !== this.modelRoot && !this.getMetadata(node)) node = node.parent;
    return new PartFrame(meshes, node ?? this.modelRoot);
  }

  private updatePins(): void {
    if (!this.pins.length) return;
    if (this.pinsOutdated) {
      this.pinsOutdated = false;
      const frames = new Map<string, PartFrame | undefined>();
      this.pins.forEach((entry) => {
        const { occurrenceId, place } = entry.pin;
        if (!frames.has(occurrenceId)) frames.set(occurrenceId, this.partFrame(occurrenceId));
        entry.point = frames.get(occurrenceId)?.pointOf(place);
        const seen = this.partMeshes(occurrenceId).some((mesh) => this.isVisibleInScene(mesh));
        const cut =
          this.section &&
          entry.point &&
          this.sectionPlane.distanceToPoint(entry.point) < -this.pinTolerance();
        if (!entry.point) entry.state = 'missing';
        else if (!seen || cut) entry.state = 'hidden';
        else if (entry.state !== 'covered') entry.state = 'shown';
      });
    }
    this.pinCheckOutdated = true;
    this.pinTimer ??= window.setTimeout(this.checkPins, PIN_CHECK_MS);
    this.reportPins();
  }
  /** Places lie on a surface, which must not count as being in front of them. */
  private pinTolerance(): number {
    return Math.max(this.modelSphere.radius, 1e-4) * 0.004;
  }
  /** Looks which pins are behind something. A large model takes a while, so in small steps. */
  private checkPins = (): void => {
    this.pinTimer = undefined;
    if (this.disposed) return;
    if (this.pinCheckOutdated && !this.pinsToCheck.length) {
      this.pinCheckOutdated = false;
      this.pinsToCheck = this.pins.filter(({ state }) => state === 'shown' || state === 'covered');
    }
    const start = performance.now();
    let changed = false;
    while (this.pinsToCheck.length && performance.now() - start < PIN_CHECK_BUDGET_MS) {
      const entry = this.pinsToCheck.pop()!;
      if (!entry.point || (entry.state !== 'shown' && entry.state !== 'covered')) continue;
      const state = this.isCovered(entry.point) ? 'covered' : 'shown';
      changed ||= state !== entry.state;
      entry.state = state;
    }
    if (changed) this.reportPins();
    if (this.pinsToCheck.length || this.pinCheckOutdated)
      this.pinTimer = window.setTimeout(
        this.checkPins,
        this.pinsToCheck.length ? 20 : PIN_CHECK_MS
      );
  };
  private isCovered(point: THREE.Vector3): boolean {
    if (this.renderMode === 'wireframe' || this.transparency > 0) return false;
    const { ray } = this.raycaster;
    ray.origin.copy(this.camera.position);
    ray.direction.copy(point).sub(ray.origin);
    this.raycaster.far = ray.direction.length() - this.pinTolerance();
    ray.direction.normalize();
    const hit = this.firstHit(true);
    this.raycaster.far = Infinity;
    return !!hit;
  }
  private reportPins(): void {
    const { clientWidth, clientHeight } = this.renderer.domElement;
    const projected = new THREE.Vector3();
    this.emit(
      'pinsMoved',
      this.pins.map(({ pin, point, state }): PinPosition => {
        if (!point) return { id: pin.id, x: 0, y: 0, state };
        projected.copy(point).project(this.camera);
        const outside = [projected.x, projected.y, projected.z].some((n) => Math.abs(n) > 1);
        return {
          id: pin.id,
          x: (projected.x * 0.5 + 0.5) * clientWidth,
          y: (-projected.y * 0.5 + 0.5) * clientHeight,
          state: outside ? 'hidden' : state,
        };
      })
    );
  }

  startDistanceMeasurement(): void {
    this.startMeasurement('distance');
  }

  startAngleMeasurement(): void {
    this.startMeasurement('angle');
  }

  startEdgeMeasurement(): void {
    this.startMeasurement('edge');
  }

  /** Diameter of a hole or shaft, or the radius of a rounding. */
  startDiameterMeasurement(): void {
    this.startMeasurement('diameter');
  }

  startPointMeasurement(): void {
    this.startMeasurement('point');
  }

  private startMeasurement(type: MeasurementType): void {
    this.cancelMeasurement(false);
    this.stopPlacing();
    this.measurementType = type;
    this.measurementActive = true;
    this.renderer.domElement.style.cursor = 'crosshair';
    this.clearHover();
    this.renderer.domElement.style.cursor = 'crosshair';
    this.emit('measurementChanged', {
      state: 'started',
      pointCount: 0,
      unit: this.measurementUnit,
      measurementType: type,
    });
  }

  cancelMeasurement(emitEvent = true): void {
    if (this.measurementDraft) {
      this.measurementRoot.remove(this.measurementDraft);
      this.measurementDraft = undefined;
    }
    this.measurementPoints.length = 0;
    this.clearSnap();
    const wasActive = this.measurementActive;
    this.measurementActive = false;
    this.renderer.domElement.style.cursor = '';
    if (emitEvent && wasActive)
      this.emit('measurementChanged', {
        state: 'cancelled',
        unit: this.measurementUnit,
        measurementType: this.measurementType,
      });
    this.invalidate();
  }

  clearMeasurements(): void {
    this.cancelMeasurement(false);
    this.measurementRoot.traverse((object) => {
      if (object instanceof THREE.Line) object.geometry.dispose();
    });
    this.measurementRoot.clear();
    this.measurementLabels.forEach(({ element }) => element.remove());
    this.measurementLabels.length = 0;
    this.emit('measurementChanged', { state: 'cleared', unit: this.measurementUnit });
    this.invalidate();
  }

  setMeasurementUnit(unit: MeasurementUnit): void {
    this.measurementUnit = unit;
    this.measurementLabels.forEach((measurement) => {
      measurement.element.textContent =
        measurement.prefix + this.formatMeasurement(measurement.kind, measurement.value);
    });
    this.invalidate();
  }

  setView(view: StandardView): void {
    this.lookFrom(viewDirection(view, this.upAxis));
  }
  /** Looks at the current target from any direction, given in model axes. */
  setViewDirection(direction: [number, number, number]): void {
    const from = new THREE.Vector3(...direction);
    if (from.lengthSq() > 0) this.lookFrom(from.normalize());
  }
  getViewRotation(): number[] {
    return new THREE.Matrix4()
      .makeRotationFromQuaternion(this.camera.quaternion.clone().invert())
      .toArray();
  }

  /** Ends a turn that is still running out, which would change the next picture a little. */
  private stopTurning(): void {
    this.controls.enableDamping = false;
    this.controls.update();
    this.controls.enableDamping = true;
  }

  /** Shows the model upright from this side. */
  private lookFrom(direction: THREE.Vector3): void {
    this.camera.up.copy(uprightTop(direction, this.upAxis));
    const distance = this.camera.position.distanceTo(this.controls.target) || 5;
    this.camera.position.copy(direction).multiplyScalar(distance).add(this.controls.target);
    this.camera.lookAt(this.controls.target);
    this.controls.update();
    this.invalidate();
  }

  getProjection(): Projection {
    return this.projection;
  }
  setProjection(projection: Projection): void {
    // Keep the model the same size on screen while the lens changes.
    const before = this.framingScale(this.camera.aspect);
    this.projection = projection;
    this.camera.fov = FIELD_OF_VIEW[projection];
    const target = this.controls.target;
    this.camera.position
      .sub(target)
      .multiplyScalar(this.framingScale(this.camera.aspect) / before)
      .add(target);
    this.camera.updateProjectionMatrix();
    this.controls.update();
    this.invalidate();
  }

  getUpAxis(): UpAxis {
    return this.upAxis;
  }
  setUpAxis(upAxis: UpAxis): void {
    if (upAxis === this.upAxis) return;
    this.upAxis = upAxis;
    // OrbitControls reads the up direction only when it is created.
    const target = this.controls.target.clone();
    this.controls.removeEventListener('change', this.invalidate);
    this.controls.dispose();
    this.controls = this.createControls();
    this.controls.target.copy(target);
    this.updateEnvironment();
    this.modelChanged();
    this.setView('iso');
    this.fitAll();
  }

  /** True when edges can be drawn without a noticeable wait. */
  canShowEdgesQuickly(): boolean {
    let search = 0;
    this.modelRoot.traverse((object) => {
      if (object instanceof THREE.Mesh && !this.findMetadata(object)?.edgeSegments?.length)
        search += this.triangleCount(object.geometry);
    });
    return search <= EDGE_SEARCH_TRIANGLE_LIMIT;
  }

  select(partIds: string[]): void {
    this.setSelection(partIds, 'api');
  }
  hide(partIds: string[]): void {
    this.setVisible(partIds, false);
  }
  show(partIds: string[]): void {
    this.setVisible(partIds, true);
  }
  showAll(): void {
    this.partIndex.forEach((objects) =>
      objects.forEach((object) => {
        object.visible = true;
      })
    );
    this.rebuildSelectionOverlays();
    this.modelChanged();
  }
  isolate(partIds: string[]): void {
    const keep = new Set(partIds);
    this.partIndex.forEach((objects, id) =>
      objects.forEach((object) => {
        object.visible = keep.has(id);
      })
    );
    this.rebuildSelectionOverlays();
    this.modelChanged();
  }

  setDisplayProfile(profile: DisplayProfileName): void {
    this.profile = profile;
    const value = displayProfiles[profile];
    this.scene.background = this.createGradientBackground(
      value.backgroundTop,
      value.backgroundBottom
    );
    this.keyLight.intensity = value.keyIntensity;
    this.fillLight.intensity = value.fillIntensity;
    this.rimLight.intensity = value.rimIntensity;
    this.applyEnvironmentIntensity();
    this.annotations.setColors(profile === 'studio');
    this.shadowOutdated = true;
    this.sectionOutdated = true;
    this.batchTableOutdated = true;
    this.invalidate();
  }

  setRenderMode(mode: RenderMode): void {
    this.renderMode = mode;
    this.applyRenderMode();
    this.invalidate();
  }
  setTransparency(percentage: number): void {
    this.transparency = this.normalizeTransparency(percentage);
    this.applyRenderMode();
    this.invalidate();
  }
  setSelectionColor(color: string): void {
    if (!/^#[0-9a-f]{6}$/i.test(color))
      throw new Error('Selection color must be a six-digit hex color.');
    this.selectionMaterial.color.set(color);
    this.selectionEdgeMaterial.color.set(color);
    this.rebuildSelectionOverlays();
    this.invalidate();
  }

  on<K extends ViewerEventName>(event: K, listener: Listener<ViewerEvents[K]>): () => void {
    const collection = this.listeners.get(event) ?? new Set<Listener<never>>();
    collection.add(listener as Listener<never>);
    this.listeners.set(event, collection);
    return () => collection.delete(listener as Listener<never>);
  }

  private createControls(): OrbitControls {
    toUpAxis(this.camera.up.set(0, 1, 0), this.upAxis);
    const controls = new OrbitControls(this.camera, this.renderer.domElement);
    controls.enableDamping = true;
    controls.zoomToCursor = true;
    controls.enableRotate = false;
    // The wheel zooms. As a button it turns the model, and moves it with Ctrl or Shift.
    controls.mouseButtons.MIDDLE = THREE.MOUSE.ROTATE;
    controls.addEventListener('change', this.invalidate);
    return controls;
  }

  private setupLighting(): void {
    // The lights travel with the camera, so the side being looked at is always well lit.
    this.keyLight.position.set(-1.1, 1, 0.9);
    this.fillLight.position.set(1, 0.1, 0.7);
    this.rimLight.position.set(0.4, 0.8, -1);
    [this.keyLight, this.fillLight, this.rimLight].forEach((light) =>
      this.camera.add(light, light.target)
    );
    this.scene.add(this.camera);
  }

  private updateEnvironment(): void {
    this.environment?.dispose();
    this.environment = createStudioEnvironment(this.pmrem, this.upAxis);
    this.scene.environment = this.environment.texture;
  }

  /** This three.js release has no scene-wide setting, so each material carries it. */
  private applyEnvironmentIntensity(): void {
    const intensity = displayProfiles[this.profile].environmentIntensity;
    this.modelRoot.traverse((object) => {
      if (!(object instanceof THREE.Mesh)) return;
      (Array.isArray(object.material) ? object.material : [object.material]).forEach((material) => {
        if (material instanceof THREE.MeshStandardMaterial) material.envMapIntensity = intensity;
      });
    });
  }

  private triangleCount(geometry: THREE.BufferGeometry): number {
    return (geometry.index?.count ?? geometry.getAttribute('position')?.count ?? 0) / 3;
  }

  /** Give worker output smooth curves and a neutral finish where the file defines none. */
  private prepareSurfaces(root: THREE.Object3D): void {
    const meshes: THREE.Mesh[] = [];
    const flat = new Set<THREE.BufferGeometry>();
    root.traverse((object) => {
      if (!(object instanceof THREE.Mesh)) return;
      meshes.push(object);
      if (!object.geometry.getAttribute('normal')) flat.add(object.geometry);
    });
    let triangles = 0;
    flat.forEach((geometry) => (triangles += this.triangleCount(geometry)));
    const smooth = new Map<THREE.BufferGeometry, THREE.BufferGeometry>();
    if (triangles <= SMOOTH_TRIANGLE_LIMIT)
      flat.forEach((geometry) => {
        if (geometry.getAttribute('position')) smooth.set(geometry, withCreasedNormals(geometry));
      });
    meshes.forEach((mesh) => {
      const geometry = smooth.get(mesh.geometry);
      if (geometry) mesh.geometry = geometry;
      (Array.isArray(mesh.material) ? mesh.material : [mesh.material]).forEach((material) => {
        if (!(material instanceof THREE.MeshStandardMaterial)) return;
        if (geometry) material.flatShading = false;
        // A glTF material that says nothing about its finish means rough bare metal,
        // which looks dull and chalky. Use a satin finish instead.
        if (material.metalness === 1 && material.roughness === 1 && !material.metalnessMap) {
          material.metalness = 0.1;
          material.roughness = 0.45;
        }
        // Push faces back slightly so that edge lines stay unbroken.
        material.polygonOffset = true;
        material.polygonOffsetFactor = 1;
        material.polygonOffsetUnits = 1;
        material.needsUpdate = true;
      });
    });
    smooth.forEach((_, geometry) => geometry.dispose());
    this.modelChanged();
  }

  /** Shadows and contact shading depend on which geometry is visible. */
  private modelChanged(): void {
    this.shadowOutdated = true;
    this.sectionOutdated = true;
    this.batchTableOutdated = true;
    this.pinsOutdated = true;
    this.contactShading.invalidate();
    this.invalidate();
  }

  /** Large models are drawn from merged copies of their parts. */
  private updateBatches(): void {
    // Loading changes the parts several times. Merge them once at the end.
    if (this.loading) return;
    // See-through parts are sorted one by one, and a comparison has two models.
    const usable =
      this.renderer.capabilities.isWebGL2 &&
      !this.comparisonFromRoot &&
      this.renderMode !== 'wireframe' &&
      this.transparency === 0;
    if (this.batchesOutdated && usable) {
      this.batchesOutdated = false;
      this.modelRoot.updateMatrixWorld(true);
      this.batches.build(
        this.modelRoot,
        (material) => this.sourceMaterialState.get(material) ?? (material as never)
      );
      this.batchTableOutdated = true;
    }
    if (!this.batchTableOutdated) return;
    this.batchTableOutdated = false;
    this.modelRoot.updateMatrixWorld(true);
    this.batches.setActive(usable);
    if (!usable) return;
    this.batches.matchDisplay(this.renderMode === 'shaded-edges');
    this.batches.update((mesh) => this.isVisibleInScene(mesh));
  }

  private placeSectionPlane(): void {
    if (!this.section) return;
    const { axis, position, flipped } = this.section;
    // Hidden parts count too, so that hiding one does not move the cut.
    const box = this.meshBounds(this.modelRoot);
    const at = box.isEmpty() ? 0 : THREE.MathUtils.lerp(box.min[axis], box.max[axis], position);
    this.sectionPlane.normal.set(0, 0, 0)[axis] = flipped ? 1 : -1;
    this.sectionPlane.constant = flipped ? -at : at;
    this.sectionShadingPlane.copy(this.sectionPlane);
    if (!box.isEmpty())
      this.sectionShadingPlane.constant += box.getSize(new THREE.Vector3()).length() * 1e-4;
  }

  private updateSectionFaces(): void {
    if (!this.sectionOutdated) return;
    this.sectionOutdated = false;
    this.disposeObject(this.sectionFaces);
    this.sectionFaces.clear();
    if (!this.section) return;
    this.modelRoot.updateMatrixWorld(true);
    // One part can be several meshes, one for each face or color. Its outline closes only when
    // they are cut together.
    const parts = new Map<unknown, THREE.Mesh[]>();
    const occurrences = [new Map<string, THREE.Mesh[]>(), new Map<string, THREE.Mesh[]>()];
    const visit = (object: THREE.Object3D, owner: THREE.Object3D, revision: number): void => {
      if (!object.visible) return;
      const inRevision = object === this.comparisonToRoot ? 1 : revision;
      const from = this.getMetadata(object) ? object : owner;
      if (object instanceof THREE.Mesh) {
        const id = this.getMetadata(from)?.occurrenceId;
        const groups: Map<unknown, THREE.Mesh[]> = id ? occurrences[inRevision] : parts;
        const key = id ?? (from === this.modelRoot ? object : from);
        const group = groups.get(key);
        if (group) group.push(object);
        else groups.set(key, [object]);
      }
      object.children.forEach((child) => visit(child, from, inRevision));
    };
    visit(this.modelRoot, this.modelRoot, 0);
    [parts, ...occurrences].forEach((groups) =>
      groups.forEach((meshes: THREE.Mesh[]) => {
        const segments: number[] = [];
        meshes.forEach((mesh) => sectionSegments(mesh, this.sectionPlane, segments));
        if (!segments.length) return;
        const outline = new THREE.LineSegments(
          new THREE.BufferGeometry().setAttribute(
            'position',
            new THREE.Float32BufferAttribute(segments, 3)
          ),
          this.sectionEdgeMaterial
        );
        outline.raycast = () => undefined;
        this.sectionFaces.add(outline);
        if (this.renderMode === 'wireframe') return;
        const cap = sectionCap(segments, this.sectionPlane);
        if (!cap) return;
        const [mesh] = meshes;
        const source = Array.isArray(mesh.material) ? mesh.material[0] : mesh.material;
        const face = new THREE.Mesh(cap, sectionMaterial(source as THREE.MeshStandardMaterial));
        face.userData = { modelryx: this.findMetadata(mesh) };
        face.userData[SELECTABLE] = Boolean(mesh.userData[SELECTABLE]);
        face.userData[SOURCE_MESH] = mesh;
        face.userData[CUT_OUTLINE] = segments;
        this.sectionFaces.add(face);
      })
    );
    this.markSelectedSectionFaces();
  }

  private markSelectedSectionFaces(): void {
    const selected = new Set(this.selectedObjects);
    this.sectionFaces.children.forEach((face) => {
      if (!(face instanceof THREE.Mesh)) return;
      const material = face.material as THREE.MeshStandardMaterial;
      material.emissive.copy(this.selectionMaterial.color);
      material.emissiveIntensity = selected.has(face.userData[SOURCE_MESH]) ? 0.45 : 0;
    });
  }

  private getExplodeMoves(): NonNullable<typeof this.explodeMoves> {
    if (this.explodeMoves) return this.explodeMoves;
    this.modelRoot.updateMatrixWorld(true);
    const pathOf = explodePaths(this.bom?.items ?? []);
    const meshes: THREE.Mesh[] = [];
    this.modelRoot.traverse((object) => {
      if (object instanceof THREE.Mesh) meshes.push(object);
    });
    const offsets = explodeOffsets(
      meshes.map((mesh) => ({
        path: pathOf(this.findMetadata(mesh)?.occurrenceId ?? mesh.uuid),
        box: this.ownBounds(mesh),
      }))
    );
    this.explodeMoves = meshes.map((mesh, i) => ({
      mesh,
      home: mesh.position.clone(),
      offset: offsets[i],
    }));
    return this.explodeMoves;
  }

  private ownBounds(mesh: THREE.Mesh): THREE.Box3 {
    if (!mesh.geometry.boundingBox) mesh.geometry.computeBoundingBox();
    return mesh.geometry.boundingBox!.clone().applyMatrix4(mesh.matrixWorld);
  }

  private meshBounds(root: THREE.Object3D): THREE.Box3 {
    const box = new THREE.Box3();
    root.updateMatrixWorld(true);
    root.traverse((object) => {
      if (object instanceof THREE.Mesh) box.union(this.ownBounds(object));
    });
    return box;
  }

  private visibleBounds(): THREE.Box3 {
    const box = new THREE.Box3();
    this.modelRoot.updateMatrixWorld(true);
    this.modelRoot.traverseVisible((object) => {
      if (!(object instanceof THREE.Mesh)) return;
      box.union(this.ownBounds(object));
    });
    return box;
  }

  private async loadGltf(source: string | Blob | ArrayBuffer, options: LoadOptions): Promise<GLTF> {
    const buffer =
      typeof source === 'string'
        ? await this.fetchArrayBuffer(source, options)
        : source instanceof Blob
          ? await source.arrayBuffer()
          : source;
    return this.parseGltf(buffer);
  }

  private async parseGltf(buffer: ArrayBuffer): Promise<GLTF> {
    const gltf = await new Promise<GLTF>((resolve, reject) => {
      this.loader.parse(buffer, '', resolve, reject);
    });
    correctStepUnits(gltf.scene);
    return gltf;
  }

  private async fetchArrayBuffer(url: string, options: LoadOptions): Promise<ArrayBuffer> {
    const response = await fetch(url, { signal: options.signal });
    if (!response.ok) throw new Error(`Unable to load model (${response.status}).`);
    const total = Number(response.headers.get('content-length')) || undefined;
    const reader = response.body?.getReader();
    if (!reader) return response.arrayBuffer();
    const chunks: Uint8Array[] = [];
    let loaded = 0;
    for (let chunk = await reader.read(); !chunk.done; chunk = await reader.read()) {
      const { value } = chunk;
      if (value) {
        chunks.push(value);
        loaded += value.byteLength;
        options.onProgress?.(loaded, total);
      }
    }
    const result = new Uint8Array(loaded);
    let offset = 0;
    chunks.forEach((chunk) => {
      result.set(chunk, offset);
      offset += chunk.byteLength;
    });
    return result.buffer;
  }

  private async loadMatchingBom(source: string | Blob | ArrayBuffer): Promise<void> {
    // Browser File/Blob inputs intentionally cannot read neighbouring local
    // files. Modelryx production assets are URL-backed, where the matching
    // sidecar can be requested safely and automatically.
    if (typeof source !== 'string') return;
    const url = new URL(source, window.location.href);
    if (!url.pathname.toLowerCase().endsWith('.glb')) return;
    url.pathname = `${url.pathname.slice(0, -4)}.model-preview.json`;
    try {
      await this.loadBom(url.toString());
    } catch {
      /* A BOM sidecar is optional. */
    }
  }

  private async loadPfg(
    source: string | Blob | ArrayBuffer,
    options: LoadOptions
  ): Promise<{ glb: ArrayBuffer; bom: string } | undefined> {
    if (!this.isPfgSource(source)) return undefined;
    const bytes = new Uint8Array(
      typeof source === 'string'
        ? await this.fetchArrayBuffer(source, options)
        : source instanceof Blob
          ? await source.arrayBuffer()
          : source
    );
    let files: Record<string, Uint8Array>;
    try {
      files = unzipSync(bytes);
    } catch {
      throw new Error('The .pfg package is not a valid ZIP archive.');
    }
    const manifestBytes = files['manifest.json'];
    if (!manifestBytes) throw new Error('The .pfg package is missing manifest.json.');
    let manifest: unknown;
    try {
      manifest = JSON.parse(new TextDecoder().decode(manifestBytes));
    } catch {
      throw new Error('The .pfg manifest is not valid JSON.');
    }
    if (!this.isPfgManifest(manifest))
      throw new Error('The .pfg manifest is invalid or uses an unsupported format version.');
    const glb = files[manifest.model];
    const bom = files[manifest.modelPreview];
    if (!glb || !bom)
      throw new Error('The .pfg package is missing its declared model or preview file.');
    return {
      glb: glb.buffer.slice(glb.byteOffset, glb.byteOffset + glb.byteLength) as ArrayBuffer,
      bom: new TextDecoder().decode(bom),
    };
  }

  private isPfgSource(source: string | Blob | ArrayBuffer): boolean {
    if (typeof source === 'string')
      return new URL(source, window.location.href).pathname.toLowerCase().endsWith('.pfg');
    if (source instanceof File && source.name.toLowerCase().endsWith('.pfg')) return true;
    if (source instanceof Blob) {
      const mediaType = source.type.split(';', 1)[0].trim().toLowerCase();
      return ['application/vnd.modelryx.graphics+zip', 'application/zip'].includes(mediaType);
    }
    return false;
  }

  private parseBom(text: string): ModelryxBom {
    let value: unknown;
    try {
      value = JSON.parse(text);
    } catch {
      throw new Error('The BOM sidecar is not valid JSON.');
    }
    if (!this.isBom(value))
      throw new Error(
        'The BOM sidecar is missing schemaVersion, rootOccurrenceId, or valid items.'
      );
    return value;
  }

  private setBom(bom: ModelryxBom): ModelryxBom {
    const navigationBom = {
      ...bom,
      items: bom.items.filter((item) => this.isNavigationItem(item)),
    };
    this.setExplosion(0);
    this.bom = navigationBom;
    if (!this.comparisonFromRoot && bindSinglePart(this.modelRoot, navigationBom)) {
      this.partIndex.clear();
      this.occurrenceIndex.clear();
      this.shapesById = undefined;
      this.indexParts(this.modelRoot);
    }
    this.explodeMoves = undefined;
    // The structure can bring its own colors.
    this.batchesOutdated = true;
    this.buildJointMarkers(navigationBom);
    this.applyBomDisplay(navigationBom);
    this.emit('bomLoaded', { itemCount: navigationBom.items.length });
    return navigationBom;
  }

  private loadEmbeddedHierarchy(scene: THREE.Object3D): void {
    const items = new Map<string, ModelryxBomItem>();
    scene.traverse((object) => {
      const metadata = this.getMetadata(object);
      const occurrenceId = metadata?.occurrenceId;
      if (metadata && occurrenceId && !items.has(occurrenceId)) {
        const { partId, parentOccurrenceId, nodeType } = metadata;
        items.set(occurrenceId, {
          occurrenceId,
          partId,
          parentOccurrenceId,
          nodeType,
          name: partId,
        });
      }
    });
    const root = [...items.values()].find((item) => !item.parentOccurrenceId);
    if (root)
      this.setBom({
        schemaVersion: 1,
        rootOccurrenceId: root.occurrenceId,
        items: [...items.values()],
      });
  }

  private isNavigationItem(item: ModelryxBomItem): boolean {
    // FreeCAD assigns names such as Origin, Origin001, and Origin002 to its
    // internal coordinate-system containers. They have no final geometry and
    // are implementation details rather than useful viewer navigation nodes.
    if (/^origin\d*$/i.test(item.name.trim())) return false;
    return item.nodeType !== 'reference';
  }

  private applyBomDisplay(bom: ModelryxBom): void {
    bom.items.forEach((item) => {
      if (item.renderOccurrenceIds?.length) {
        item.renderOccurrenceIds.forEach((renderOccurrenceId) => {
          (this.occurrenceIndex.get(renderOccurrenceId) ?? []).forEach((object) => {
            if (object instanceof THREE.Mesh) this.applyModelryxDisplay(object, item);
          });
        });
        return;
      }
      const renderOccurrenceId = item.renderOccurrenceId ?? item.occurrenceId;
      // FreeCAD Body history entries (Pad, Pocket, Pattern, ...) intentionally
      // point at the Body's final mesh for selection. Their own visibility is
      // usually false, however, and must not hide that final mesh.
      if (renderOccurrenceId !== item.occurrenceId) return;
      (this.occurrenceIndex.get(renderOccurrenceId) ?? []).forEach((object) => {
        if (object instanceof THREE.Mesh) this.applyModelryxDisplay(object, item);
      });
    });
    this.applyRenderMode();
    this.invalidate();
  }

  private buildJointMarkers(bom: ModelryxBom): void {
    this.jointMarkers.clear();
    const bounds = new THREE.Box3().setFromObject(this.modelRoot);
    const markerSize = Math.max(bounds.getSize(new THREE.Vector3()).length() * 0.025, 0.003);
    bom.items
      .filter((item) => item.nodeType === 'joint' && item.placement)
      .forEach((item) => {
        const marker = new THREE.Group();
        marker.name = `joint-${item.occurrenceId}`;
        marker.position.fromArray(item.placement!.position);
        if (item.placement!.rotation) marker.quaternion.fromArray(item.placement!.rotation);
        marker.visible = item.display?.visible ?? true;
        const axes = new THREE.AxesHelper(markerSize);
        const ring = new THREE.LineLoop(
          new THREE.BufferGeometry().setFromPoints(
            Array.from(
              { length: 25 },
              (_, index) =>
                new THREE.Vector3(
                  Math.cos((index / 24) * Math.PI * 2) * markerSize * 0.38,
                  Math.sin((index / 24) * Math.PI * 2) * markerSize * 0.38,
                  0
                )
            )
          ),
          new THREE.LineBasicMaterial({ color: 0xffc107 })
        );
        marker.add(axes, ring);
        this.jointMarkers.add(marker);
        this.occurrenceIndex.set(item.occurrenceId, [marker]);
        const parts = this.partIndex.get(item.partId) ?? [];
        parts.push(marker);
        this.partIndex.set(item.partId, parts);
      });
  }

  private indexParts(root: THREE.Object3D): void {
    const visit = (object: THREE.Object3D, inherited?: ModelryxMetadata): void => {
      const metadata = this.getMetadata(object) ?? inherited;
      if (object instanceof THREE.Mesh && metadata) {
        object.userData[SELECTABLE] = true;
        this.applyModelryxDisplay(object, metadata);
        const partObjects = this.partIndex.get(metadata.partId) ?? [];
        partObjects.push(object);
        this.partIndex.set(metadata.partId, partObjects);
        if (metadata.occurrenceId) {
          const occurrenceObjects = this.occurrenceIndex.get(metadata.occurrenceId) ?? [];
          occurrenceObjects.push(object);
          this.occurrenceIndex.set(metadata.occurrenceId, occurrenceObjects);
        }
      }
      object.children.forEach((child) => visit(child, metadata));
    };
    visit(root);
  }

  private getMetadata(object: THREE.Object3D): ModelryxMetadata | undefined {
    const raw = object.userData?.modelryx;
    return raw && typeof raw.partId === 'string' ? (raw as ModelryxMetadata) : undefined;
  }

  private applyModelryxDisplay(mesh: THREE.Mesh, metadata: ModelryxMetadata): void {
    const display = metadata.display;
    if (!display) return;
    // glTF exporters commonly reuse one material instance across many meshes.
    // CAD Body display color is per occurrence, so clone once before changing
    // color/opacity or the last processed Body would recolor every mesh.
    if (!this.resolvedAppearanceMeshes.has(mesh)) {
      const cloneMaterial = (material: THREE.Material): THREE.Material => {
        const clone = material.clone();
        const source = this.sourceMaterialState.get(material);
        if (source) this.sourceMaterialState.set(clone, { ...source });
        return clone;
      };
      mesh.material = Array.isArray(mesh.material)
        ? mesh.material.map(cloneMaterial)
        : cloneMaterial(mesh.material);
      this.resolvedAppearanceMeshes.add(mesh);
    }
    mesh.visible = display.visible ?? mesh.visible;
    const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
    materials.forEach((material) => {
      const cadMaterial = material as THREE.MeshStandardMaterial;
      if (display.color && /^#[0-9a-f]{6}$/i.test(display.color)) {
        cadMaterial.color.set(display.color);
        // The direct converter also embeds vertex colours. Those are useful for
        // generic GLB tools, but would multiply the Modelryx Body colour.
        cadMaterial.vertexColors = false;
      }
      if (typeof display.opacity === 'number') {
        cadMaterial.opacity = THREE.MathUtils.clamp(display.opacity, 0, 1);
        cadMaterial.transparent = cadMaterial.opacity < 1;
        cadMaterial.depthWrite = cadMaterial.opacity === 1;
        const source = this.sourceMaterialState.get(material);
        if (source) {
          source.opacity = cadMaterial.opacity;
          source.transparent = cadMaterial.transparent;
          source.depthWrite = cadMaterial.depthWrite;
        }
      }
      cadMaterial.needsUpdate = true;
    });
  }

  private countParts(root: THREE.Object3D): number {
    const partIds = new Set<string>();
    root.traverse((object) => {
      const metadata = this.getMetadata(object);
      if (metadata) partIds.add(metadata.partId);
    });
    return partIds.size;
  }

  private applyRenderMode(): void {
    this.modelRoot.traverse((object) => {
      if (!(object instanceof THREE.Mesh)) return;
      const mesh = object as THREE.Mesh;
      const materials = Array.isArray(mesh.material) ? mesh.material : [mesh.material];
      materials.forEach((material) => {
        const renderMaterial = material as THREE.MeshStandardMaterial;
        const source = this.sourceMaterialState.get(material) ?? {
          opacity: renderMaterial.opacity,
          transparent: renderMaterial.transparent,
          depthWrite: renderMaterial.depthWrite,
          metalness: renderMaterial.metalness,
          roughness: renderMaterial.roughness,
          side: renderMaterial.side,
        };
        this.sourceMaterialState.set(material, source);
        renderMaterial.envMapIntensity = displayProfiles[this.profile].environmentIntensity;
        renderMaterial.wireframe = this.renderMode === 'wireframe';
        renderMaterial.clippingPlanes = this.section ? [this.sectionPlane] : null;
        // Show the inside of walls where a cut face cannot be filled.
        renderMaterial.side = this.section ? THREE.DoubleSide : source.side;
        if (renderMaterial.isMeshStandardMaterial) {
          renderMaterial.metalness = this.renderMode === 'metal' ? 0.9 : source.metalness;
          renderMaterial.roughness = this.renderMode === 'metal' ? 0.22 : source.roughness;
        }
        const viewerOpacity = 1 - this.transparency / 100;
        renderMaterial.transparent = source.transparent || this.transparency > 0;
        renderMaterial.opacity = source.opacity * viewerOpacity;
        renderMaterial.depthWrite = this.transparency === 0 ? source.depthWrite : false;
        renderMaterial.needsUpdate = true;
      });
      const existing = mesh.getObjectByName(EDGE_OBJECT);
      if (this.renderMode === 'shaded-edges' && !this.comparisonWithoutEdges.has(mesh)) {
        if (!existing) this.addEdges(mesh);
        mesh.getObjectByName(EDGE_OBJECT)!.visible = true;
      } else if (existing) existing.visible = false;
    });
    this.modelChanged();
  }

  private addEdges(mesh: THREE.Mesh): void {
    const edgeGeometry = this.edgeGeometry(mesh);
    const edges = new THREE.LineSegments(edgeGeometry, this.edgeMaterial);
    edges.name = EDGE_OBJECT;
    // Edges are never picked. Testing them made every pointer move slow on large models.
    edges.raycast = () => undefined;
    edges.renderOrder = 1;
    mesh.add(edges);
  }

  /** Edges for highlighting a part. They are found once and shared by later highlights. */
  private outlineGeometry(mesh: THREE.Mesh, search: boolean): THREE.BufferGeometry | undefined {
    const drawn = mesh.children.find((child) => child.name === EDGE_OBJECT);
    if (drawn instanceof THREE.LineSegments) return drawn.geometry;
    let outline = this.outlines.get(mesh);
    if (!outline && (search || this.findMetadata(mesh)?.edgeSegments?.length)) {
      outline = this.edgeGeometry(mesh);
      this.outlines.set(mesh, outline);
    }
    return outline;
  }

  private edgeGeometry(mesh: THREE.Mesh): THREE.BufferGeometry {
    const segments = this.findMetadata(mesh)?.edgeSegments;
    if (
      segments &&
      segments.length >= 6 &&
      segments.length % 6 === 0 &&
      segments.every((value) => Number.isFinite(value))
    ) {
      const geometry = new THREE.BufferGeometry();
      geometry.setAttribute('position', new THREE.Float32BufferAttribute(segments, 3));
      return geometry;
    }
    return this.edgeShapes.find(mesh.geometry, this.edgeThresholdAngle);
  }

  private setVisible(partIds: string[], visible: boolean): void {
    partIds.forEach((id) =>
      (this.partIndex.get(id) ?? []).forEach((object) => {
        object.visible = visible;
      })
    );
    this.rebuildSelectionOverlays();
    this.modelChanged();
  }

  private setOccurrencesVisible(occurrenceIds: string[], visible: boolean): void {
    occurrenceIds.forEach((id) =>
      this.objectsForOccurrence(id).forEach((object) => {
        object.visible = visible;
      })
    );
    this.rebuildSelectionOverlays();
    this.modelChanged();
  }

  /** The structure by ID, because an answer or a legend can ask for thousands of parts at once. */
  private structureOf(bom: ModelryxBom) {
    if (this.structure?.bom !== bom) {
      const items = new Map<string, ModelryxBomItem>();
      const children = new Map<string, ModelryxBomItem[]>();
      bom.items.forEach((item) => {
        if (!items.has(item.occurrenceId)) items.set(item.occurrenceId, item);
        if (!item.parentOccurrenceId) return;
        const siblings = children.get(item.parentOccurrenceId);
        if (siblings) siblings.push(item);
        else children.set(item.parentOccurrenceId, [item]);
      });
      this.structure = { bom, items, children };
    }
    return this.structure;
  }

  private objectsForOccurrence(occurrenceId: string): THREE.Object3D[] {
    const item = this.getBomItem(occurrenceId);
    const renderOccurrenceIds = item?.renderOccurrenceIds?.length
      ? item.renderOccurrenceIds
      : [item?.renderOccurrenceId ?? occurrenceId];
    const objects = new Set<THREE.Object3D>();
    renderOccurrenceIds.forEach((renderOccurrenceId) => {
      (this.occurrenceIndex.get(renderOccurrenceId) ?? []).forEach((object) => objects.add(object));
    });

    // Some native CAD formats expose logical component occurrences in the BOM
    // while attaching renderable solids below those occurrences. CAD workers, for
    // example, can navigate with `model/335/328` and render its AcDb3dSolid as
    // `model/335/328/2F4`. Bind the component to every indexed descendant so
    // tree selection, visibility, isolation, and fit-selection operate on its
    // geometry without requiring solid implementation details in navigation.
    const descendantPrefix = `${occurrenceId}/`;
    this.occurrenceIndex.forEach((indexedObjects, indexedOccurrenceId) => {
      if (!indexedOccurrenceId.startsWith(descendantPrefix)) return;
      indexedObjects.forEach((object) => objects.add(object));
    });
    if (!this.bom) return [...objects];

    const childrenByParent = this.structureOf(this.bom).children;
    const children = childrenByParent.get(occurrenceId) ?? [];
    if (item?.nodeType !== 'assembly' && children.length === 0) return [...objects];

    // An assembly may have a directly indexed STEP/glTF container or even a
    // coarse mesh as well as separately rendered child occurrences. Returning
    // early for that direct object left part of the assembly unselected. Union
    // the direct binding with every rendered descendant for all group actions.
    const pending = [...children];
    while (pending.length) {
      const child = pending.pop()!;
      const renderIds = child.renderOccurrenceIds?.length
        ? child.renderOccurrenceIds
        : [child.renderOccurrenceId ?? child.occurrenceId];
      renderIds.forEach((renderId) => {
        (this.occurrenceIndex.get(renderId) ?? []).forEach((object) => objects.add(object));
      });
      pending.push(...(childrenByParent.get(child.occurrenceId) ?? []));
    }
    return [...objects];
  }

  private setSelection(partIds: string[], source: 'viewer' | 'api'): void {
    const ids = partIds.filter((id) => this.partIndex.has(id));
    this.setSelectionObjects(
      ids.flatMap((id) => this.partIndex.get(id) ?? []),
      ids,
      source
    );
  }

  selectOccurrences(occurrenceIds: string[], source: 'viewer' | 'api' = 'api'): void {
    const ids = [...new Set(occurrenceIds)].filter(
      (id) => Boolean(this.getBomItem(id)) || this.occurrenceIndex.has(id)
    );
    const objects = ids.flatMap((id) => this.objectsForOccurrence(id));
    const partIds = ids
      .map((id) => this.getBomItem(id)?.partId)
      .filter((id): id is string => Boolean(id));
    this.setSelectionObjects(objects, partIds, source, ids);
  }

  private setSelectionObjects(
    objects: THREE.Object3D[],
    partIds: string[],
    source: 'viewer' | 'api',
    occurrenceIds?: string[]
  ): void {
    this.selected.clear();
    partIds.forEach((id) => this.selected.add(id));
    this.selectedOccurrenceIds.clear();
    (
      occurrenceIds ??
      objects
        .map((object) => this.findMetadata(object)?.occurrenceId)
        .filter((id): id is string => Boolean(id))
    ).forEach((id) => this.selectedOccurrenceIds.add(id));
    this.selectedObjects = [...new Set(objects)];
    this.markSelectedSectionFaces();
    this.rebuildSelectionOverlays();
    this.rebuildHoverOverlay();
    this.emit('selectionChanged', {
      partIds: [...this.selected],
      occurrenceIds: [...this.selectedOccurrenceIds],
      source,
    });
    this.invalidate();
  }

  private rebuildSelectionOverlays(): void {
    this.disposeOverlayGeometry(this.selectionOverlays);
    this.selectionOverlays.clear();
    const meshes = this.selectedObjects.filter(
      (object): object is THREE.Mesh =>
        object instanceof THREE.Mesh && this.isVisibleInScene(object)
    );
    meshes.forEach((mesh) => {
      const outline = this.outlineGeometry(mesh, meshes.length <= OUTLINE_SEARCH_LIMIT);
      // A tint would hide the color that tells what changed, or what is known about the part.
      const outlineOnly =
        outline &&
        (this.cadMaterials.size > 0 ||
          (this.comparisonFromRoot && this.comparisonMode === 'changes'));
      if (!outlineOnly) {
        const overlay = new THREE.Mesh(mesh.geometry, this.selectionMaterial);
        overlay.userData[SOURCE_MESH] = mesh;
        overlay.matrixAutoUpdate = false;
        overlay.matrix.copy(mesh.matrixWorld);
        this.selectionOverlays.add(overlay);
      }
      if (!outline) return;
      const painted = this.cadMaterials.has(mesh);
      const edges = new THREE.LineSegments(
        outline,
        painted ? this.paintedSelectionEdges : this.selectionEdgeMaterial
      );
      if (painted) edges.renderOrder = 2;
      edges.userData[SOURCE_MESH] = mesh;
      edges.matrixAutoUpdate = false;
      edges.matrix.copy(mesh.matrixWorld);
      this.selectionOverlays.add(edges);
    });
  }

  private fitObject(value: THREE.Object3D | THREE.Object3D[]): void {
    const box = new THREE.Box3();
    (Array.isArray(value) ? value : [value]).forEach((object) => box.expandByObject(object));
    this.fitBox(box);
  }
  private fitBox(box: THREE.Box3, covered = 0): void {
    if (box.isEmpty()) return;
    const center = box.getCenter(new THREE.Vector3());
    // Keep the user's current viewing direction. Fit is a framing action, not
    // a request to reset the camera to the default isometric orientation.
    const direction = this.camera.position.clone().sub(this.controls.target);
    if (direction.lengthSq() < Number.EPSILON) direction.copy(viewDirection('iso', this.upAxis));
    direction.normalize();
    const aspect = this.camera.aspect * (1 - covered);
    const distance = Math.max(
      framingDistance(box, direction, this.camera.up, this.camera.fov, aspect),
      1e-4
    );
    if (covered) {
      const halfWidth =
        Math.tan(THREE.MathUtils.degToRad(this.camera.fov / 2)) * this.camera.aspect * distance;
      const right = new THREE.Vector3().crossVectors(this.camera.up, direction);
      if (right.lengthSq() > 1e-9) center.addScaledVector(right.normalize(), -covered * halfWidth);
    }
    this.controls.target.copy(center);
    this.camera.position.copy(direction.multiplyScalar(distance).add(center));
    this.controls.update();
    this.invalidate();
  }

  private isVisibleInScene(object: THREE.Object3D): boolean {
    for (let current: THREE.Object3D | null = object; current; current = current.parent) {
      if (!current.visible) return false;
    }
    return true;
  }

  private createGradientBackground(top: number, bottom: number): THREE.Texture {
    const canvas = document.createElement('canvas');
    canvas.width = 2;
    canvas.height = 256;
    const context = canvas.getContext('2d')!;
    const gradient = context.createLinearGradient(0, 0, 0, canvas.height);
    gradient.addColorStop(0, `#${top.toString(16).padStart(6, '0')}`);
    gradient.addColorStop(1, `#${bottom.toString(16).padStart(6, '0')}`);
    context.fillStyle = gradient;
    context.fillRect(0, 0, canvas.width, canvas.height);
    const texture = new THREE.CanvasTexture(canvas);
    texture.colorSpace = THREE.SRGBColorSpace;
    const previous = this.scene.background;
    this.scene.background = texture;
    if (previous instanceof THREE.Texture) previous.dispose();
    return texture;
  }

  // The narrower field of view limits a bounding sphere, especially when a panel
  // opens on a portrait screen. Keep the user's zoom relative to that field.
  private framingScale(aspect: number): number {
    return 1.1 / this.reach(aspect);
  }

  /** Radius of the largest ball that fits in the picture, for each unit of distance. */
  private reach(aspect: number): number {
    const halfAngle = THREE.MathUtils.degToRad(this.camera.fov / 2);
    return Math.sin(Math.atan(Math.tan(halfAngle) * Math.min(1, aspect)));
  }

  private resize(): void {
    const { width, height } = this.container.getBoundingClientRect();
    if (!width || !height) return;
    const aspect = width / height;
    if (this.modelRoot.children.length && aspect !== this.camera.aspect) {
      const ratio = this.framingScale(aspect) / this.framingScale(this.camera.aspect);
      if (ratio !== 1) {
        const target = this.controls.target;
        this.camera.position.sub(target).multiplyScalar(ratio).add(target);
      }
    }
    this.camera.aspect = aspect;
    this.camera.updateProjectionMatrix();
    this.renderer.setSize(width, height, false);
    this.invalidate();
  }

  private async waitForLayout(): Promise<void> {
    for (let attempt = 0; attempt < 4; attempt += 1) {
      this.resize();
      const { width, height } = this.container.getBoundingClientRect();
      if (width > 1 && height > 1) return;
      await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
    }
  }

  private async commitInitialPresentation(): Promise<void> {
    // Give the host UI one layout cycle to mount the BOM tree/sidebar, then
    // draw at the final canvas size before removing its loading overlay.
    await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
    await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));
    this.resize();
    this.renderNow();
  }

  private invalidate = (): void => {
    if (this.frameRequested || this.disposed) return;
    this.frameRequested = true;
    requestAnimationFrame(() => {
      this.frameRequested = false;
      this.renderNow();
    });
  };

  private renderNow(): void {
    if (this.disposed) return;
    this.controls.update();
    if (this.reportedView.angleTo(this.camera.quaternion) > 1e-4) {
      this.reportedView.copy(this.camera.quaternion);
      this.emit('cameraChanged', { rotation: this.getViewRotation() });
    }
    this.updateBatches();
    this.updateSectionFaces();
    this.updateShadow();
    this.updateDepthRange();
    this.annotations.update(this.camera);
    this.renderer.render(this.scene, this.camera);
    if (this.canShadeContacts()) {
      if (this.contactShading.isCurrent(this.renderer, this.camera))
        this.contactShading.draw(this.renderer);
      else this.scheduleContactShading();
    }
    this.announceRedrawn();
    this.updatePins();
    const rect = this.renderer.domElement.getBoundingClientRect();
    const labels = this.annotationLabel
      ? [...this.measurementLabels, this.annotationLabel]
      : this.measurementLabels;
    labels.forEach(({ position, element }) => {
      const projected = position.clone().project(this.camera);
      element.hidden = projected.z < -1 || projected.z > 1;
      element.style.left = `${(projected.x * 0.5 + 0.5) * rect.width}px`;
      element.style.top = `${(-projected.y * 0.5 + 0.5) * rect.height}px`;
    });
  }

  private announceRedrawn(): void {
    // The model glides on for seconds after a turn, so do not wait until everything stands still.
    if (this.redrawnTimer !== undefined || !this.listeners.get('redrawn')?.size) return;
    this.redrawnTimer = window.setTimeout(() => {
      this.redrawnTimer = undefined;
      this.emit('redrawn', undefined);
    }, REDRAWN_MS);
  }

  private updateShadow(): void {
    if (!this.shadowOutdated) return;
    this.shadowOutdated = false;
    const box = this.visibleBounds();
    box.getBoundingSphere(this.modelSphere);
    this.groundShadow.update(
      this.renderer,
      this.scene,
      [this.modelRoot, this.batches.root],
      box,
      this.upAxis,
      this.isSolidDisplay() ? displayProfiles[this.profile].shadowStrength : 0
    );
  }

  private isSolidDisplay(): boolean {
    return !this.comparisonFromRoot && this.renderMode !== 'wireframe' && this.transparency === 0;
  }

  /** A tight depth range keeps thin gaps and edge lines clean at every zoom level. */
  private updateDepthRange(): void {
    if (this.modelSphere.isEmpty()) return;
    const { center } = this.modelSphere;
    const pictures = this.annotations.bounds();
    const reach = pictures.isEmpty()
      ? 0
      : pictures.getCenter(new THREE.Vector3()).distanceTo(center) +
        pictures.getSize(new THREE.Vector3()).length() / 2;
    const radius = Math.max(this.modelSphere.radius * 2.2, reach * 1.05, 2.2e-4);
    const distance = this.camera.position.distanceTo(this.modelSphere.center);
    this.camera.near = Math.max(distance - radius, radius / 500);
    this.camera.far = distance + radius;
    this.camera.updateProjectionMatrix();
  }

  private canShadeContacts(): boolean {
    return this.isSolidDisplay() && !this.modelSphere.isEmpty();
  }

  private scheduleContactShading(): void {
    window.clearTimeout(this.shadingTimer);
    this.shadingTimer = window.setTimeout(() => {
      if (this.disposed || !this.canShadeContacts()) return;
      this.contactShading.compute(this.renderer, this.camera, this.modelSphere.radius * 0.12, [
        this.groundShadow.object,
        this.jointMarkers,
        this.annotations.root,
        this.measurementRoot,
        this.snapPreview,
        this.hoverOverlays,
        this.selectionOverlays,
      ]);
      this.invalidate();
    }, SHADING_DELAY_MS);
  }

  private renderAfterLayoutSettles(): void {
    const generation = ++this.loadRenderGeneration;
    let remainingFrames = 3;
    const render = (): void => {
      if (this.disposed || generation !== this.loadRenderGeneration) return;
      this.resize();
      this.renderNow();
      remainingFrames -= 1;
      if (remainingFrames > 0) requestAnimationFrame(render);
    };
    requestAnimationFrame(render);
    // Firefox can complete WebGL drawing before the grid reflow caused by the
    // newly-visible BOM panel reaches the canvas. These delayed redraws happen
    // only after a model load and avoid an always-running animation loop.
    [50, 180, 450].forEach((delay) => {
      const timer = window.setTimeout(() => {
        this.delayedRenderTimers.delete(timer);
        if (this.disposed || generation !== this.loadRenderGeneration) return;
        this.resize();
        this.renderNow();
      }, delay);
      this.delayedRenderTimers.add(timer);
    });
  }

  private warmUpAfterLoad(): void {
    const generation = ++this.loadRenderGeneration;
    const deadline = performance.now() + 1_000;
    const render = (): void => {
      if (this.disposed || generation !== this.loadRenderGeneration) return;
      this.resize();
      this.renderNow();
      if (performance.now() < deadline) requestAnimationFrame(render);
    };
    requestAnimationFrame(render);
  }

  private handleContextRestored = (): void => {
    this.updateEnvironment();
    this.modelChanged();
    this.resize();
    this.renderAfterLayoutSettles();
    this.warmUpAfterLoad();
  };

  private handlePointerDown = (event: PointerEvent): void => this.click.press(event);

  private handlePointerCancel = (): void => this.click.cancel();

  /** Only a click picks something. A drag turns or moves the model and leaves all as it is. */
  private handlePointerUp = (event: PointerEvent): void => {
    if (!this.click.release(event)) return;
    if (this.measurementActive) {
      const target = this.measurementTarget(event.clientX, event.clientY, event.shiftKey);
      const byEdge = this.measurementType === 'edge' || this.measurementType === 'diameter';
      if (!byEdge && target.point) this.addMeasurementPoint(target.point);
      else if (byEdge && target.edge) this.addEdgeMeasurement(target.edge);
      else if (byEdge && this.pick(event.clientX, event.clientY, true))
        this.emit('measurementChanged', {
          state: 'not-found',
          unit: this.measurementUnit,
          measurementType: this.measurementType,
        });
      return;
    }
    if (this.placing) return this.pickPlace(event);
    const picture = this.pickAnnotation(event);
    if (picture) return this.emit('annotationPicked', { picture });
    const hit = this.pick(event.clientX, event.clientY);
    const metadata = hit ? this.findMetadata(hit.object) : undefined;
    if (!metadata?.occurrenceId) {
      this.setSelection([], 'viewer');
      return;
    }
    if (event.ctrlKey || event.metaKey) this.toggleOccurrence(metadata.occurrenceId, 'viewer');
    else this.selectOccurrences([metadata.occurrenceId], 'viewer');
  };

  private pickPlace(event: PointerEvent): void {
    const hit = this.pick(event.clientX, event.clientY, true);
    const mesh = hit && ((hit.object.userData[SOURCE_MESH] as THREE.Mesh) ?? hit.object);
    if (!mesh) return this.emit('placePicked', {});
    const target = this.placeOn(mesh, hit.point);
    if (!target) return;
    this.stopPlacing();
    this.emit('placePicked', { target });
  }

  /** A point in the scene as a place on the part that a mesh belongs to. */
  private placeOn(mesh: THREE.Object3D, point: THREE.Vector3): PlacePickedEvent['target'] {
    const metadata = this.findMetadata(mesh);
    const occurrenceId = metadata?.occurrenceId ?? metadata?.partId ?? WHOLE_MODEL;
    const frame = this.partFrame(occurrenceId);
    if (!frame) return undefined;
    const items = metadata?.occurrenceId
      ? structureChains(this.bom?.items ?? [])(metadata.occurrenceId)
      : [];
    const name =
      items[items.length - 1]?.name ??
      // A plain STEP part has no name of its own.
      (metadata?.partId === 'step-model' ? undefined : metadata?.partId);
    return { occurrenceId, name: name || 'Model', place: frame.placeOf(point) };
  }

  private handlePointerMove = (event: PointerEvent): void => {
    this.click.move(event);
    if (this.measurementActive) {
      if (event.buttons === 0) this.showSnap(event.clientX, event.clientY, event.shiftKey);
      return;
    }
    if (event.buttons !== 0) {
      this.clearHover();
      return;
    }
    const overAnnotation = !this.placing && !!this.pickAnnotation(event);
    if (overAnnotation || this.overAnnotation) {
      this.overAnnotation = overAnnotation;
      this.clearHover();
      this.renderer.domElement.style.cursor = overAnnotation ? 'pointer' : '';
      if (overAnnotation) return;
    }
    const hit = this.pick(event.clientX, event.clientY);
    const mesh: THREE.Mesh | undefined =
      hit?.object.userData[SOURCE_MESH] ??
      (hit?.object instanceof THREE.Mesh ? hit.object : undefined);
    const metadata = mesh ? this.findMetadata(mesh) : undefined;
    if (!mesh || !metadata) {
      this.clearHover();
      return;
    }
    const occurrenceId = metadata.occurrenceId;
    const item = occurrenceId ? this.getBomItem(occurrenceId) : undefined;
    if (this.hoveredObject !== mesh) {
      this.hoveredObject = mesh;
      this.hoveredOccurrenceId = occurrenceId;
      this.rebuildHoverOverlay();
    }
    this.renderer.domElement.style.cursor = this.placing ? 'crosshair' : 'pointer';
    this.emit('hoverChanged', {
      partId: metadata.partId,
      occurrenceId,
      name: item?.name ?? mesh.name ?? metadata.partId,
      nodeType: item?.nodeType ?? metadata.nodeType,
      clientX: event.clientX,
      clientY: event.clientY,
    });
  };

  private handlePointerLeave = (): void => {
    this.clearHover();
  };

  private rebuildHoverOverlay(): void {
    this.disposeOverlayGeometry(this.hoverOverlays);
    this.hoverOverlays.clear();
    const mesh = this.hoveredObject;
    if (
      !mesh ||
      !this.isVisibleInScene(mesh) ||
      (this.hoveredOccurrenceId && this.selectedOccurrenceIds.has(this.hoveredOccurrenceId))
    )
      return;
    const overlay = new THREE.Mesh(mesh.geometry, this.hoverMaterial);
    overlay.matrixAutoUpdate = false;
    overlay.matrix.copy(mesh.matrixWorld);
    const edges = new THREE.LineSegments(this.outlineGeometry(mesh, true), this.hoverEdgeMaterial);
    edges.userData[SOURCE_MESH] = mesh;
    edges.matrixAutoUpdate = false;
    edges.matrix.copy(mesh.matrixWorld);
    this.hoverOverlays.add(overlay, edges);
    this.invalidate();
  }

  private clearHover(): void {
    if (!this.hoveredObject && !this.hoverOverlays.children.length) return;
    this.hoveredObject = undefined;
    this.hoveredOccurrenceId = undefined;
    this.disposeOverlayGeometry(this.hoverOverlays);
    this.hoverOverlays.clear();
    if (this.renderer) this.renderer.domElement.style.cursor = this.placing ? 'crosshair' : '';
    this.emit('hoverChanged', {});
    this.invalidate();
  }

  private disposeOverlayGeometry(group: THREE.Group): void {
    group.children.forEach((child) => {
      if (!(child instanceof THREE.LineSegments)) return;
      // Drawn edges stay in use. For others this frees graphics memory until the next highlight.
      const mesh = child.userData[SOURCE_MESH] as THREE.Mesh | undefined;
      if (mesh && this.outlines.get(mesh) === child.geometry) child.geometry.dispose();
    });
  }

  /** `any` also finds shapes without a part ID, which can be measured but not selected. */
  private pick(clientX: number, clientY: number, any = false): THREE.Intersection | undefined {
    const rect = this.renderer.domElement.getBoundingClientRect();
    this.pointer.set(
      ((clientX - rect.left) / rect.width) * 2 - 1,
      -((clientY - rect.top) / rect.height) * 2 + 1
    );
    this.raycaster.setFromCamera(this.pointer, this.camera);
    return this.firstHit(any);
  }
  /** The first visible surface that the raycaster meets. */
  private firstHit(any: boolean): THREE.Intersection | undefined {
    const cut = this.section && this.sectionPlane;
    return this.raycaster
      .intersectObjects([...this.modelRoot.children, ...this.sectionFaces.children], true)
      .find(
        ({ object, point }) =>
          (any || object.userData[SELECTABLE]) &&
          object instanceof THREE.Mesh &&
          this.isVisibleInScene(object) &&
          (!cut || object.parent === this.sectionFaces || cut.distanceToPoint(point) >= 0)
      );
  }

  private addMeasurementPoint(point: THREE.Vector3): void {
    const marker = this.measurementMarker(point);
    if (!this.measurementDraft) {
      this.measurementDraft = new THREE.Group();
      this.measurementRoot.add(this.measurementDraft);
    }
    this.measurementPoints.push(point.clone());
    this.measurementDraft.add(marker);
    const requiredPoints =
      this.measurementType === 'distance' ? 2 : this.measurementType === 'angle' ? 3 : 1;
    if (this.measurementPoints.length < requiredPoints) {
      this.emit('measurementChanged', {
        state: 'point-picked',
        pointCount: this.measurementPoints.length,
        unit: this.measurementUnit,
        measurementType: this.measurementType,
      });
      this.invalidate();
      return;
    }

    let value: number | THREE.Vector3;
    let labelPosition: THREE.Vector3;
    if (this.measurementType === 'distance') {
      const [first, second] = this.measurementPoints;
      value = first.distanceTo(second);
      labelPosition = first.clone().add(second).multiplyScalar(0.5);
      this.addMeasurementLine(this.measurementDraft, [first, second]);
    } else if (this.measurementType === 'angle') {
      const [first, vertex, third] = this.measurementPoints;
      value = THREE.MathUtils.radToDeg(
        first.clone().sub(vertex).angleTo(third.clone().sub(vertex))
      );
      labelPosition = vertex.clone();
      this.addMeasurementLine(this.measurementDraft, [first, vertex, third]);
    } else {
      value = point.clone();
      labelPosition = point.clone();
    }
    this.finishMeasurement(labelPosition, value, requiredPoints, {
      type: this.measurementType,
      points: this.measurementPoints.map(toPoint),
    });
  }

  private addEdgeMeasurement(edge: CadEdge): void {
    const { points, circle, kind } = edge;
    const across = this.measurementType === 'diameter' && circle;
    const group = new THREE.Group();
    const closed = points[0].equals(points[points.length - 1]);
    this.addMeasurementLine(group, points);
    if (across)
      this.addMeasurementLine(group, [
        points[0],
        closed ? circle.center.clone().multiplyScalar(2).sub(points[0]) : circle.center,
      ]);
    else if (!closed)
      [points[0], points[points.length - 1]].forEach((point) =>
        group.add(this.measurementMarker(point))
      );
    this.measurementRoot.add(group);
    // A rounding is known by its radius, and a hole or shaft by its diameter.
    const isRound = !!circle && circle.sweep > Math.PI * 0.99;
    const value = across ? circle.radius * (isRound ? 2 : 1) : edgeLength(edge);
    const prefix = across ? (isRound ? '⌀ ' : 'R ') : kind === 'curve' ? '≈ ' : '';
    const middle = points[Math.floor(points.length / 2)];
    const position =
      across && closed
        ? circle.center.clone()
        : points.length === 2
          ? points[0].clone().lerp(points[1], 0.5)
          : middle.clone();
    const record = { type: this.measurementType, ...storeEdge(edge, edgeLength(edge)) };
    this.finishMeasurement(position, value, 1, record, prefix);
  }

  private finishMeasurement(
    position: THREE.Vector3,
    value: number | THREE.Vector3,
    pointCount: number,
    record: ViewMeasurement,
    prefix = ''
  ): void {
    const kind = this.measurementType;
    const formattedValue = prefix + this.formatMeasurement(kind, value);
    const element = document.createElement('span');
    element.className = 'measurement-label';
    element.textContent = formattedValue;
    this.container.append(element);
    this.measurementLabels.push({ position, kind, value, prefix, element, record });
    this.measurementDraft = undefined;
    this.measurementPoints.length = 0;
    this.measurementActive = false;
    this.clearSnap();
    this.renderer.domElement.style.cursor = '';
    this.emit('measurementChanged', {
      state: 'completed',
      pointCount,
      unit: this.measurementUnit,
      measurementType: kind,
      distance: typeof value === 'number' && kind !== 'angle' ? value : undefined,
      formattedDistance: kind === 'distance' ? formattedValue : undefined,
      formattedValue,
    });
    this.invalidate();
  }

  private measurementMarker(point: THREE.Vector3): THREE.Mesh {
    const marker = new THREE.Mesh(this.measurementPointGeometry, this.measurementPointMaterial);
    marker.position.copy(point);
    marker.scale.setScalar(this.measurementMarkerSize);
    marker.renderOrder = 20;
    return marker;
  }

  /** The edges drawn on a mesh or cut face, put back together. They are prepared once. */
  private cadEdges(mesh: THREE.Mesh, wait: boolean): CadEdges | undefined {
    const known = this.edgeIndex.get(mesh);
    if (known) return known;
    const outline = mesh.userData[CUT_OUTLINE] as number[] | undefined;
    let edges: CadEdges;
    if (outline) edges = new CadEdges(outline);
    else {
      const drawn = mesh.getObjectByName(EDGE_OBJECT) as THREE.LineSegments | undefined;
      const slow =
        !drawn &&
        !this.findMetadata(mesh)?.edgeSegments?.length &&
        this.triangleCount(mesh.geometry) > EDGE_SEARCH_TRIANGLE_LIMIT;
      if (slow && !wait) return undefined;
      const geometry = drawn?.geometry ?? this.edgeGeometry(mesh);
      const drawnPoints = geometry.getAttribute('position').array;
      const exact = this.findMetadata(mesh)?.edgeSegments;
      edges = new CadEdges(
        // Prefer the points from the CAD system; the drawn ones are rounded for graphics.
        exact?.length === drawnPoints.length ? exact : drawnPoints,
        mesh.geometry.getAttribute('position')
      );
      if (!drawn) geometry.dispose();
    }
    this.edgeIndex.set(mesh, edges);
    return edges;
  }

  private edgeInScene(edge: CadEdge, mesh: THREE.Mesh): CadEdge {
    const points = edge.points.map((point) => point.clone().applyMatrix4(mesh.matrixWorld));
    if (!edge.circle) return { ...edge, points };
    const center = edge.circle.center.clone().applyMatrix4(mesh.matrixWorld);
    return {
      ...edge,
      points,
      circle: { ...edge.circle, center, radius: center.distanceTo(points[0]) },
    };
  }

  private pixelsFrom(point: THREE.Vector3, clientX: number, clientY: number): number {
    const rect = this.renderer.domElement.getBoundingClientRect();
    const at = point.clone().project(this.camera);
    return Math.hypot(
      (at.x * 0.5 + 0.5) * rect.width + rect.left - clientX,
      (-at.y * 0.5 + 0.5) * rect.height + rect.top - clientY
    );
  }

  /** What a click at this place would measure or pick. */
  private measurementTarget(
    clientX: number,
    clientY: number,
    free: boolean
  ): { point?: THREE.Vector3; edge?: CadEdge; snapped?: boolean } {
    const byEdge = this.measurementType === 'edge' || this.measurementType === 'diameter';
    if (
      !byEdge &&
      !free &&
      this.snapCenter &&
      this.pixelsFrom(this.snapCenter, clientX, clientY) < 12
    )
      return { point: this.snapCenter.clone(), snapped: true };
    const hit = this.pick(clientX, clientY, true);
    if (!(hit?.object instanceof THREE.Mesh)) return {};
    const mesh = hit.object as THREE.Mesh;
    const edges = free && !byEdge ? undefined : this.cadEdges(mesh, byEdge);
    const local = mesh.worldToLocal(hit.point.clone());
    if (this.measurementType === 'diameter') {
      const arc = edges?.nearestArc(local);
      return arc ? { edge: this.edgeInScene(arc, mesh) } : {};
    }
    const near = edges?.nearest(local);
    if (byEdge) return near ? { edge: this.edgeInScene(edges!.edgeAt(near.segment), mesh) } : {};
    if (!near) return { point: hit.point };
    const onEdge = mesh.localToWorld(near.point);
    const removed = this.section && this.sectionPlane.distanceToPoint(onEdge) < 0;
    if (removed || this.pixelsFrom(onEdge, clientX, clientY) > 10) return { point: hit.point };
    const edge = this.edgeInScene(edges!.edgeAt(near.segment), mesh);
    const corner = [edge.points[0], edge.points[edge.points.length - 1]].find(
      (point) =>
        !edge.points[0].equals(edge.points[edge.points.length - 1]) &&
        this.pixelsFrom(point, clientX, clientY) < 12
    );
    return { point: corner?.clone() ?? onEdge, edge, snapped: true };
  }

  private showSnap(clientX: number, clientY: number, free: boolean): void {
    const { point, edge, snapped } = this.measurementTarget(clientX, clientY, free);
    const byEdge = this.measurementType === 'edge' || this.measurementType === 'diameter';
    if (edge?.circle && !byEdge) this.snapCenter = edge.circle.center;
    this.emptySnapPreview();
    if (edge) this.addMeasurementLine(this.snapPreview, edge.points);
    if (snapped && point) this.snapPreview.add(this.measurementMarker(point));
    if (this.snapCenter) {
      const center = this.measurementMarker(this.snapCenter);
      center.scale.multiplyScalar(0.7);
      this.snapPreview.add(center);
    }
    this.invalidate();
  }

  private emptySnapPreview(): void {
    this.snapPreview.children.forEach((child) => {
      if (child instanceof THREE.Line) child.geometry.dispose();
    });
    this.snapPreview.clear();
  }

  private clearSnap(): void {
    this.snapCenter = undefined;
    this.emptySnapPreview();
    this.invalidate();
  }

  private addMeasurementLine(group: THREE.Group, points: THREE.Vector3[]): void {
    const line = new THREE.Line(
      new THREE.BufferGeometry().setFromPoints(points),
      this.measurementLineMaterial
    );
    line.renderOrder = 20;
    group.add(line);
  }

  private formatMeasurement(kind: MeasurementType, value: number | THREE.Vector3): string {
    if (kind === 'angle') return `${(value as number).toFixed(2)}°`;
    if (kind === 'point') {
      const point = value as THREE.Vector3;
      return `X ${this.formatDistance(point.x)} · Y ${this.formatDistance(point.y)} · Z ${this.formatDistance(point.z)}`;
    }
    return this.formatDistance(value as number);
  }

  private formatDistance(distance: number): string {
    const scales: Record<MeasurementUnit, number> = { mm: 1000, cm: 100, m: 1, in: 39.3700787402 };
    const value = distance * scales[this.measurementUnit];
    const precision = value >= 100 ? 1 : value >= 10 ? 2 : 3;
    return `${value.toFixed(precision)} ${this.measurementUnit}`;
  }

  private handleCanvasContextMenu = (event: MouseEvent): void => {
    event.preventDefault();
    const hit = this.pick(event.clientX, event.clientY);
    const occurrenceId = hit ? this.findMetadata(hit.object)?.occurrenceId : undefined;
    if (occurrenceId && !this.selectedOccurrenceIds.has(occurrenceId)) {
      this.selectOccurrences([occurrenceId], 'viewer');
    }
    this.container.dispatchEvent(
      new CustomEvent('modelryx-contextmenu', { detail: { x: event.clientX, y: event.clientY } })
    );
  };

  private disposeObject(object: THREE.Object3D): void {
    object.traverse((child) => {
      if (child instanceof THREE.LineSegments) child.geometry.dispose();
      if (!(child instanceof THREE.Mesh)) return;
      const mesh = child as THREE.Mesh;
      mesh.geometry.dispose();
      (Array.isArray(mesh.material) ? mesh.material : [mesh.material]).forEach((material) =>
        material.dispose()
      );
    });
  }

  private findMetadata(object: THREE.Object3D): ModelryxMetadata | undefined {
    let current: THREE.Object3D | null = object;
    while (current) {
      const metadata = this.getMetadata(current);
      if (metadata) return metadata;
      current = current.parent;
    }
    return undefined;
  }

  private isBom(value: unknown): value is ModelryxBom {
    if (!value || typeof value !== 'object') return false;
    const bom = value as Partial<ModelryxBom>;
    return (
      typeof bom.schemaVersion === 'number' &&
      typeof bom.rootOccurrenceId === 'string' &&
      Array.isArray(bom.items) &&
      bom.items.every(
        (item) =>
          item &&
          typeof item.partId === 'string' &&
          typeof item.occurrenceId === 'string' &&
          typeof item.name === 'string'
      )
    );
  }

  private isPfgManifest(
    value: unknown
  ): value is { format: 'Modelryx Graphics'; version: 1; model: string; modelPreview: string } {
    if (!value || typeof value !== 'object') return false;
    const manifest = value as {
      format?: unknown;
      version?: unknown;
      model?: unknown;
      modelPreview?: unknown;
    };
    return (
      manifest.format === 'Modelryx Graphics' &&
      manifest.version === 1 &&
      typeof manifest.model === 'string' &&
      typeof manifest.modelPreview === 'string'
    );
  }

  private emit<K extends ViewerEventName>(event: K, payload: ViewerEvents[K]): void {
    if (this.restoringMeasurements && event === 'measurementChanged') return;
    this.listeners
      .get(event)
      ?.forEach((listener) => (listener as Listener<ViewerEvents[K]>)(payload));
  }
  private assertActive(): void {
    if (this.disposed) throw new Error('Viewer has been disposed.');
  }
  private normalizeTransparency(value: number): number {
    return THREE.MathUtils.clamp(value, 0, 100);
  }
}
