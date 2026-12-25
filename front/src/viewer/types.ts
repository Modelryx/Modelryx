import type { PartStatus } from './partComparison';
import type { PartPlace, PinPosition } from './pins';

export type DisplayProfileName = 'cad' | 'technical' | 'studio';
export type RenderMode = 'shaded' | 'shaded-edges' | 'wireframe' | 'metal';
export type StandardView = 'front' | 'back' | 'left' | 'right' | 'top' | 'bottom' | 'iso';
export type Projection = 'perspective' | 'parallel';
/** Usually Y or Z. A view that was saved in a CAD system can also turn the model over. */
export type UpAxis = 'x' | '-x' | 'y' | '-y' | 'z' | '-z';
export type MeasurementUnit = 'mm' | 'cm' | 'm' | 'in';
export type MeasurementType = 'distance' | 'edge' | 'diameter' | 'angle' | 'point';
export type SectionAxis = 'x' | 'y' | 'z';
/** As the user sees it; `nearer` is towards the user. */
export type ScreenDirection = 'left' | 'right' | 'up' | 'down' | 'nearer' | 'farther';
/** `all` also shows the annotations that the CAD system hides at first. */
export type AnnotationMode = 'shown' | 'all';
/** `changes` colors every part by what happened to it. */
export type ComparisonMode = 'changes' | 'from' | 'to' | 'overlay';

export interface ModelryxMetadata {
  partId: string;
  occurrenceId?: string;
  parentOccurrenceId?: string;
  nodeType?: 'assembly' | 'body' | 'part' | 'mesh' | 'feature' | 'reference' | 'joint';
  cadType?: string;
  renderOccurrenceId?: string;
  /** One or more rendered GLB occurrences represented by this navigation item. */
  renderOccurrenceIds?: string[];
  display?: {
    color?: string;
    opacity?: number;
    visible?: boolean;
  };
  placement?: { position: [number, number, number]; rotation?: [number, number, number, number] };
  revision?: string;
  source?: string | { system?: string; objectName?: string; objectLabel?: string; typeId?: string };
  sourceObjectId?: string;
  material?: string;
  finish?: string;
  displayColor?: string;
  /** Native CAD B-Rep edges as local-space XYZ line-segment pairs. */
  edgeSegments?: number[];
}

export interface ModelryxViewerOptions {
  displayProfile?: DisplayProfileName;
  renderMode?: RenderMode;
  edgeThresholdAngle?: number;
  maxPixelRatio?: number;
  transparency?: number;
  projection?: Projection;
  /** Model axis that points up on the screen. */
  upAxis?: UpAxis;
}

/** A cut through the model, square to one of its axes. */
export interface SectionView {
  axis: SectionAxis;
  /** Place of the cut between the lowest (0) and highest (1) point of the model on the axis. */
  position: number;
  /** Removes the side below the cut instead of the side above it. */
  flipped: boolean;
}

export interface LoadOptions {
  signal?: AbortSignal;
  onProgress?: (loaded: number, total?: number) => void;
}

export interface ComparisonLoadOptions extends LoadOptions {
  /** Structure files with the part names, for models that do not bring their own. */
  structures?: [string | undefined, string | undefined];
}

/** What happened to one part between the two models of a comparison. */
export interface PartChange {
  status: PartStatus;
  name: string;
  occurrenceIds: string[];
  /** For `similar`: all differences are smaller than this, in meters. */
  within?: number;
}

export interface SelectionChangedEvent {
  partIds: string[];
  occurrenceIds: string[];
  source: 'viewer' | 'api';
}

export interface HoverChangedEvent {
  partId?: string;
  occurrenceId?: string;
  name?: string;
  nodeType?: ModelryxMetadata['nodeType'];
  clientX?: number;
  clientY?: number;
}

export interface MeasurementChangedEvent {
  /** `not-found`: the click was not near anything that this tool can measure. */
  state: 'started' | 'point-picked' | 'not-found' | 'completed' | 'cancelled' | 'cleared';
  pointCount?: number;
  distance?: number;
  unit?: MeasurementUnit;
  formattedDistance?: string;
  measurementType?: MeasurementType;
  formattedValue?: string;
}

/** An annotation on the model, such as a dimension. */
export interface AnnotationTarget {
  id: string;
  /** Several annotations can share one. */
  picture?: string;
  /** Shown at its faces if there is no picture. */
  label?: string;
}

/** How a view of the CAD system looks at the annotations. */
export interface AnnotationView {
  /** From the model to the reader. */
  direction: [number, number, number];
  up: UpAxis;
  /** A cut across an axis, and the side of it that is taken away. */
  section?: { axis: SectionAxis; position_mm: number; removed: 'above' | 'below' };
  /** Parts of an assembly that it hides, by their structure IDs. */
  hidden_parts?: { id: string; path: string[] }[];
}

/** Something with a color of its own, to be colored by `colorParts`. */
export interface ColorShape {
  id: string;
  /** Structure IDs from the top down to the shape. */
  path: string[];
  /** Material from the CAD file. */
  material?: string;
}

/** A place that was clicked on after `startPlacing`. */
export interface PlacePickedEvent {
  /** Missing when the click was next to the model. */
  target?: { occurrenceId: string; name: string; place: PartPlace };
}

export interface ModelryxBomItem extends ModelryxMetadata {
  occurrenceId: string;
  name: string;
  properties?: Record<string, unknown>;
}

export interface ModelryxBom {
  schemaVersion: number;
  rootOccurrenceId: string;
  items: ModelryxBomItem[];
}

export interface ViewerEvents {
  selectionChanged: SelectionChangedEvent;
  hoverChanged: HoverChangedEvent;
  measurementChanged: MeasurementChangedEvent;
  /** The view direction changed. World to camera rotation as a column-major 4 by 4 matrix. */
  cameraChanged: { rotation: number[] };
  /** Shortly after the picture was drawn again, at most a few times a second. */
  redrawn: undefined;
  /** With every picture while there are pins. */
  pinsMoved: PinPosition[];
  placePicked: PlacePickedEvent;
  /** The picture of an annotation was clicked on. */
  annotationPicked: { picture: string };
  loadError: Error;
  loaded: { partCount: number };
  bomLoaded: { itemCount: number };
  bomCleared: undefined;
  loadingChanged: { loading: boolean };
  comparisonLoaded: { fromPartCount: number; toPartCount: number; mode: ComparisonMode };
}

export type ViewerEventName = keyof ViewerEvents;
