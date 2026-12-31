import type { Item } from '../../api';

export const ROLES = ['reader', 'designer', 'reviewer', 'administrator'] as const;
export type Role = (typeof ROLES)[number];

/** One role held by one user in one group. */
export type Membership = {
  group_id: string;
  group_name: string;
  user_id: string;
  username: string;
  display_name: string;
  user_is_active: boolean;
  role: Role;
  is_group_admin: boolean;
  is_default: boolean;
  added_at: string;
};

export type User = {
  id: string;
  username: string;
  display_name: string;
  /** Where notifications go. Missing from an older server. */
  email?: string | null;
  /** Union of the roles of the user's memberships in active groups, plus reader. */
  roles: Role[];
  memberships: Membership[];
  is_active: boolean;
  failed_login_attempts: number;
  locked_until: string | null;
  last_login_at: string | null;
  password_changed_at: string | null;
  created_at: string;
};

export type UserActivity = {
  id: string;
  action: string;
  entity_type: string;
  entity_id: string | null;
  occurred_at: string;
  details: Record<string, unknown>;
};

/** A node of the organization tree. */
export type UserGroup = {
  id: string;
  name: string;
  description: string | null;
  parent_id: string | null;
  is_active: boolean;
  is_system: boolean;
  roles: Role[];
  members: Membership[];
  can_manage_members: boolean;
  linked_projects?: string[];
  approval_count?: number;
  created_by: string;
  created_at: string;
};

export type QueueLoad = {
  pending: number;
  running: number;
  waiting_for_worker: number;
  succeeded_24h: number;
  failed_24h: number;
};

export type EndpointLoad = {
  url: string;
  occupied_slots: number;
  succeeded_24h: number;
  last_success_24h: string | null;
};

export type CadWorkload = {
  sampled_at: string;
  native: QueueLoad;
  step: QueueLoad;
  other: QueueLoad;
  endpoints: EndpointLoad[];
};

export type Status = {
  cad_workload?: CadWorkload;
  overdue_approval_requests?: number;
  status: string;
  queue_depth: number;
  active_staging_sessions: number;
  verified_artifact_bytes: number;
  storage_free_bytes: number | null;
  processing_jobs: Record<string, number>;
  revisions: Record<string, number>;
  checkout_notification_health: 'HEALTHY' | 'WARNING' | 'DEGRADED';
  checkout_notification_consecutive_failures: number;
  checkout_notification_last_attempt_at: string | null;
  checkout_notification_last_success_at: string | null;
  checkout_notification_last_examined: number;
  checkout_notification_last_created: number;
  backup: {
    health: 'NOT_SET_UP' | 'HEALTHY' | 'FAILED' | 'OVERDUE';
    detail: string;
    last_run_at: string | null;
    last_success_at: string | null;
    size_bytes: number | null;
    copied: 'encrypted' | 'plain' | null;
    last_drill_at: string | null;
  };
  workers: WorkerStatus[];
};

export type WorkerStatus = {
  worker_type: string;
  availability: 'ONLINE' | 'OFFLINE';
  machine_name: string | null;
  worker_version: string | null;
  application_version: string | null;
  adapter_version: string | null;
  compatibility_state: 'COMPATIBLE' | 'INCOMPATIBLE' | 'UNKNOWN';
  capabilities: Record<string, boolean | string | number | null>;
  status: 'IDLE' | 'BUSY' | 'DEGRADED' | null;
  current_job: boolean;
  detail: string | null;
  last_heartbeat_at: string | null;
  configured_url: string | null;
};

export type CadWorkerSettings = {
  worker_url: string | null;
};

/** Whether a worker reaches the STEP server that makes its 3D previews. Older workers do not report it. */
export type GeometryConversion = {
  status: 'AVAILABLE' | 'UNAVAILABLE';
  detail: string | null;
};

export type CadWorkerConnectionStatus = {
  cad_system: string;
  cad_system_label?: string | null;
  url: string | null;
  availability: 'ONLINE' | 'OFFLINE' | 'NOT_CONFIGURED';
  configuration_source:
    'ADMIN_OVERRIDE' | 'ENVIRONMENT_DEFAULT' | 'ADMIN_DISABLED' | 'NOT_CONFIGURED';
  checked_at: string;
  detail: string | null;
  capabilities: Record<string, unknown>;
  cad_version?: string | null;
  geometry_conversion?: GeometryConversion | null;
  max_concurrent_jobs?: number | null;
  probe_ms?: number | null;
  processing_readiness: 'READY' | 'NOT_READY' | 'UNKNOWN' | 'NOT_APPLICABLE';
  readiness_code: string | null;
  readiness_detail: string | null;
};

export type CadWorkerStatus = {
  worker: CadWorkerConnectionStatus;
};

export type AuditEntry = {
  id: string;
  action: string;
  entity_type: string;
  occurred_at: string;
  details: Record<string, unknown>;
};

export type ItemPurgePreview = {
  item_id: string;
  item_number: string;
  name: string;
  revision_count: number;
  artifact_count: number;
  stored_bytes: number;
  attachment_count: number;
  blocking_reference_count: number;
  blocking_item_numbers?: string[];
  cascade_item_numbers: string[];
  protected_legacy_item_numbers: string[];
  external_reference_item_numbers: string[];
};

export type ItemPurgeDialog = {
  item: Item;
  preview: ItemPurgePreview;
  selectedItemNumbers: string[];
  confirmation: string;
};

export type RevisionDeletionOption = {
  id: string;
  revision_code: string;
  state: string;
  lifecycle_state: string;
  created_at: string;
  is_current: boolean;
  eligible: boolean;
  reason: string | null;
};

export type RevisionDeletionDialog = {
  item: Item;
  revisions: RevisionDeletionOption[];
  selectedRevisionId: string;
  confirmation: string;
};

export type CheckoutNotificationRun = {
  examined: number;
  created: number;
  warning_seconds: number;
};

export type ItemNumberTemplate = {
  id: string;
  name: string;
  part_pattern: string;
  assembly_pattern: string;
  part_next_value: number;
  assembly_next_value: number;
  is_enabled: boolean;
  is_selected: boolean;
  part_example: string;
  assembly_example: string;
};
