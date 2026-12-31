import { authorizedFetch, requireSignIn, signIn } from './auth-session';
import { getServerUrl } from './config';
import { serverApiUrl } from './workflow-api';

export type Session = {
  subject: string;
  display_name: string;
  /** @deprecated Use `roles` or `permissions` through permissionsFor(). */
  role: string;
  roles: string[];
  /** Sent by newer servers; see permissions.ts. */
  permissions?: string[] | null;
  can_manage_groups?: boolean;
};
export type Item = {
  id: string;
  item_number: string;
  name: string;
  item_type: string;
  status: string;
  cad_system?: string | null;
  category?: string | null;
  description?: string | null;
  current_revision_id?: string | null;
  current_revision_code?: string | null;
  workspace_revision_id?: string | null;
  workspace_revision_code?: string | null;
  checkout_scope?: string | null;
  class_id?: string | null;
  class_name?: string | null;
  standard_status?: string | null;
};
export type Revision = {
  id: string;
  revision_code: string;
  cad_system: string;
  native_format: string;
  state: string;
  lifecycle_state: string;
  approval_status?: string | null;
  checkout_status: string;
  created_at: string;
  metadata_json?: Record<string, unknown> | null;
  derived_metadata_json?: {
    partMetadata?: {
      configurations?: { kind: string; active?: string; available?: string[] }[];
    };
    /** The sizes of a part with a configuration table. */
    sizeFamily?: object;
  } | null;
};
export type Attachment = {
  id: string;
  name: string;
  attachment_type: string;
  lifecycle_state: string;
  latest_ready_version: {
    version_number: number;
    filename: string;
    download_url: string | null;
  } | null;
  versions: { version_number: number; state: string }[];
};
export type RevisionArtifact = {
  relation_id: string;
  relation_type: string;
  artifact: {
    id: string;
    name: string;
    artifact_type: string;
    classification: string;
    source: string;
    generator: string | null;
    derived_from_artifact_id: string | null;
    state: string;
    files: {
      id: string;
      original_filename: string;
      sha256: string;
      role: string | null;
      reference_name: string | null;
      byte_size: number;
      state: string;
      download_url: string | null;
    }[];
  };
};
export type RevisionMetadata = {
  metadata_status: string;
  current: {
    status: string;
    metadata: Record<string, unknown>;
    derived: Record<string, unknown>;
    warnings: unknown[];
    errors: unknown[];
  };
};
export type SearchRow = {
  item_id: string;
  revision_id?: string | null;
  item_number: string;
  name: string;
  item_type: string;
  revision_code?: string | null;
  cad_system?: string | null;
  item_status?: string | null;
  material?: string | null;
  mass_kg?: number | null;
  dimensions_mm?: number[] | null;
};
export type SearchResponse = {
  results: SearchRow[];
  total: number;
  warnings: string[];
  facets: {
    item_types: (string | null)[];
    cad_systems: (string | null)[];
    item_statuses: (string | null)[];
  } | null;
};
export type AssistantReference = {
  type: 'ITEM' | 'REVISION' | 'METADATA' | 'ASSEMBLY' | 'SEARCH_RESULT' | 'VALIDATION';
  item_id: string;
  revision_id: string | null;
  item_number: string;
  revision_code: string | null;
  label: string;
};
/** A cited knowledge passage: procedure, standard, known issue, change record or document. */
export type AssistantSource = {
  evidence_id: string | null;
  source_id: string;
  chunk_id: string;
  source_type: string;
  title: string;
  section: string | null;
  page: number | null;
  lifecycle_state: string | null;
  item_id: string | null;
  revision_id: string | null;
};
export type AssistantNavigationAction =
  | { type: 'OPEN_ITEM'; item_id: string; revision_id: string | null }
  | { type: 'OPEN_REVISION'; item_id: string; revision_id: string | null };
export type AssistantComparisonAction = {
  type: 'OPEN_COMPARISON';
  item_id: string;
  from_revision_id: string;
  to_revision_id: string;
  comparison_id: string;
};
/** Parts of the 3D preview, or what the user has selected in it. */
export type AssistantViewerParts = { ids: string[]; selected: boolean };
/** A new cut, or with `move` or `flip` a change of the one that is there. */
export type AssistantViewerSection = {
  /** Without one, across the axis that faces the user the most. */
  axis: 'x' | 'y' | 'z' | null;
  /** Without parts, a place or a move, through the middle of the model. */
  through: AssistantViewerParts | null;
  /** Share of the size of the model on the axis. */
  position: number | null;
  /** As the user sees it on the screen. */
  move: { toward: 'left' | 'right' | 'up' | 'down' | 'nearer' | 'farther'; by: number } | null;
  /** Removes the other side of the cut. */
  flip: boolean;
};
/** Changes the picture of the open 3D model; nothing is stored. What is null stays as it is. */
export type AssistantViewerAction = {
  type: 'SET_VIEW';
  /** The content that the part IDs belong to. */
  snapshot_id: string | null;
  show_all: boolean;
  /** One after the other. Selecting no parts clears the selection. */
  parts: (AssistantViewerParts & { do: 'select' | 'isolate' | 'hide' | 'show' })[];
  section: AssistantViewerSection | 'off' | null;
  /** 0 is assembled, 1 the furthest apart. */
  explosion: number | null;
  color_by: 'material' | 'class' | 'standard' | 'release' | 'cad' | null;
  look_from: 'iso' | 'front' | 'back' | 'left' | 'right' | 'top' | 'bottom' | null;
  fit: boolean;
  /** A view of the CAD file to open first, by its name. With `pmi`, only these annotations of it. */
  cad_view?: string | null;
  /** Dimensions, tolerances and notes to show on the model. Without IDs, all. */
  pmi?: { ids: string[] } | 'off' | null;
  /** Starts the clash check: the first parts against the second ones or all others, or all parts. */
  clashes?: { first: AssistantViewerParts | null; second: AssistantViewerParts | null } | null;
};
export type AssistantViewerCommand = AssistantViewerAction & { id: string };
/** A BOM as a file. The server makes it when the user clicks the button. */
export type AssistantExportAction = {
  type: 'EXPORT_BOM';
  item_id: string;
  revision_id: string;
  item_number: string;
  revision_code: string;
  contents: 'parts' | 'structure' | 'direct';
  format: 'xlsx' | 'csv';
};
export type AssistantAction =
  | AssistantNavigationAction
  | AssistantComparisonAction
  | AssistantViewerAction
  | AssistantExportAction;
/** A change Ask Modelryx prepared (L4). Nothing changes until the user confirms it. */
export type AssistantProposal = {
  id: string;
  evidence_id: string | null;
  tool_name: string;
  risk: string;
  status: string;
  preview: {
    title?: string;
    summary?: string;
    target?: string;
    reason?: string;
    changes?: Record<string, { before: unknown; after: unknown }>;
    affected?: { item_number: string; revision: string; impact: string }[];
    review?: {
      required_approvals: number;
      reviewers: string;
      due_in_hours: number;
      content_version: number;
      comment?: string;
    };
    replaces?: string;
    persistent_change?: string;
    /** A new part: its sizes, and what the form has no place for. */
    sizes?: { label: string; value: string; assumed: boolean }[];
    left_out?: string[];
  };
  expires_at: string;
};
export type AssistantMessageResponse = {
  conversation_id: string;
  message_id: string;
  answer: string;
  intent: string;
  references: AssistantReference[];
  actions: AssistantAction[];
  warnings: string[];
  /** Supported phrasings offered when the question could not be answered as asked. */
  suggestions?: string[];
  /** Grouped assembly usage, for usage questions asked with no part open. */
  assembly_impact?: AssistantAssemblyImpact | null;
  /** How a follow-up question was read against the previous answer, when it was. */
  follow_up?: string | null;
  /** Knowledge passages the answer cites. */
  sources?: AssistantSource[];
  /** Changes prepared for the user to confirm or cancel. */
  proposals?: AssistantProposal[];
  trace_id: string;
};
export type AssemblyImpactRevision = {
  item_id: string;
  revision_id: string;
  item_number: string;
  revision_code: string;
};
export type AssemblyImpactMatch = AssemblyImpactRevision & {
  search_evidence_id: string;
  usage: {
    evidence_id: string;
    depth: number;
    partial: boolean;
    assembly_revision_count: number;
    assemblies: (AssemblyImpactRevision & { direct: boolean; total_quantity: number })[];
  } | null;
};
export type AssistantAssemblyImpact = {
  scope: 'current' | 'released';
  coverage: {
    retrieved_revisions: number;
    checked_revisions: number;
    status: 'complete' | 'partial' | 'unverified';
  };
  matches: AssemblyImpactMatch[];
};
/** Browser context sent with each assistant message; identifiers only. */
export type AssistantRequestContext = {
  workspace?: { page: string };
  item?: { item_id: string; revision_id?: string | null };
  assembly?: { item_id: string; revision_id?: string | null; selected_occurrence_id?: string };
  selection?: { object_ids: string[] };
  view?: AssistantViewContext;
};
/** What the 3D view is set to. Only a page that has one sends it; `open` says it is on the screen. */
export type AssistantViewContext = {
  open: boolean;
  /** The first few, by their IDs in the 3D file. */
  selected?: string[];
  selected_count?: number;
  section?: { axis: 'x' | 'y' | 'z'; position: number; flipped: boolean } | null;
  explosion?: number;
  color_by?: 'material' | 'class' | 'standard' | 'release' | null;
  /** Dimensions and tolerances are shown on the model. */
  pmi?: boolean;
  /** Those of this view of the CAD file, by its name. */
  cad_view?: string;
};
export type AssistantConversationSummary = {
  id: string;
  title: string;
  /** First question, or null when its sources can no longer be verified. */
  preview: string | null;
  created_at: string;
  updated_at: string;
};
export type AssistantStoredMessage = {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  context: Record<string, unknown>;
  response: Partial<AssistantMessageResponse>;
  created_at: string;
};
export type AssistantConversation = {
  id: string;
  title: string;
  messages: AssistantStoredMessage[];
  created_at: string;
};
export type Upload = {
  id: string;
  status: string;
  operation: string;
  item_number: string | null;
  item_name: string | null;
  primary_filename: string | null;
  workflow_state: string | null;
  progress_percent: number;
  is_finished: boolean;
  is_archived: boolean;
  item_id: string | null;
  revision_id: string | null;
  can_edit: boolean;
  can_resume: boolean;
  can_cancel: boolean;
  download_url: string | null;
};
export async function api<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const response = await authorizedFetch(serverApiUrl(path), {
    method,
    headers: body !== undefined ? { 'Content-Type': 'application/json' } : {},
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (!response.ok) {
    const result = await response.json().catch(() => ({}));
    if (response.status === 401) requireSignIn();
    throw new Error(
      typeof result.detail === 'string' ? result.detail : `Request failed (${response.status})`
    );
  }
  return response.status === 204 ? (undefined as T) : (response.json() as Promise<T>);
}
/** Send one file as the request body, without a form around it. */
export async function uploadFile<T>(path: string, file: File): Promise<T> {
  const response = await authorizedFetch(serverApiUrl(path), {
    method: 'POST',
    headers: { 'Content-Type': 'application/octet-stream' },
    body: file,
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401) requireSignIn();
    throw new Error(
      typeof result.detail === 'string' ? result.detail : `Upload failed (${response.status})`
    );
  }
  return result as T;
}
/** Sign in and start a browser session; the access token is kept in memory only. */
export const login = signIn;

/** With a `body`, the file is asked for with a POST request. */
export async function downloadManagedFile(
  path: string,
  filename: string,
  body?: unknown
): Promise<void> {
  const base = new URL(getServerUrl());
  const url = new URL(path, base);
  if (url.origin !== base.origin || !url.pathname.startsWith('/api/v1/')) {
    throw new Error('The server returned an unsupported download address.');
  }
  const response = await authorizedFetch(
    url,
    body === undefined
      ? {}
      : {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
        }
  );
  if (!response.ok) {
    if (response.status === 401) requireSignIn();
    const result = await response.json().catch(() => ({}));
    throw new Error(
      typeof result.detail === 'string' ? result.detail : `Download failed (${response.status})`
    );
  }
  const objectUrl = URL.createObjectURL(await response.blob());
  const link = document.createElement('a');
  link.href = objectUrl;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
}

/** `total` is missing when the server does not say how large the file is. */
export type DownloadProgress = (loaded: number, total?: number) => void;

async function readWithProgress(response: Response, onProgress: DownloadProgress): Promise<Blob> {
  const reader = response.body?.getReader();
  if (!reader) return response.blob();
  // The length counts compressed bytes, which the browser has already unpacked here.
  const total = response.headers.get('content-encoding')
    ? undefined
    : Number(response.headers.get('content-length')) || undefined;
  const chunks: BlobPart[] = [];
  let loaded = 0;
  for (let part = await reader.read(); !part.done; part = await reader.read()) {
    chunks.push(part.value as BlobPart);
    loaded += part.value.byteLength;
    onProgress(loaded, total && loaded <= total ? total : undefined);
  }
  return new Blob(chunks, { type: response.headers.get('content-type') ?? '' });
}

export async function fetchPreviewBlob(
  path: string,
  signal: AbortSignal,
  onProgress?: DownloadProgress
): Promise<Blob> {
  const base = new URL(getServerUrl());
  const apiPath = path.startsWith('/api/v1/') ? path : `/api/v1${path}`;
  const url = new URL(apiPath, base);
  if (
    url.origin !== base.origin ||
    !(
      url.pathname.startsWith('/api/v1/revisions/') ||
      /^\/api\/v1\/cad-sessions\/[^/]+\/result\/drawing$/.test(url.pathname) ||
      /^\/api\/v1\/part-drafts\/[^/]+\/files\/(model|preview)$/.test(url.pathname)
    )
  ) {
    throw new Error('The server returned an unsupported preview address.');
  }
  const response = await authorizedFetch(url, { signal });
  if (!response.ok) {
    if (response.status === 401) requireSignIn();
    const body = await response.json().catch(() => ({}));
    throw new Error(
      typeof body.detail === 'string' ? body.detail : `Preview request failed (${response.status})`
    );
  }
  return onProgress ? readWithProgress(response, onProgress) : response.blob();
}
