import type { Session } from './api';

/**
 * What the signed-in user may do in the UI. These only decide what to show; the API
 * enforces access on every request.
 *
 * Servers that send `permissions` on the session are authoritative: an administrator
 * then gets authoring or review only through those permissions. Older servers send only
 * `roles`, which map to the same flags as before.
 */
export type Permissions = {
  isAdmin: boolean;
  /** Create items and edit engineering data. */
  canEdit: boolean;
  /** Review and approve revisions. */
  canReview: boolean;
  /** Release revisions. */
  canRelease: boolean;
  /** Open and work on engineering changes. */
  canManageChanges: boolean;
};

/** Permission names the server sends on the session. */
export const PERMISSION = {
  author: 'item.author',
  review: 'revision.review',
  administer: 'system.administer',
} as const;

const EDIT_ROLES = ['designer', 'engineer', 'reviewer', 'administrator'];
const REVIEW_ROLES = ['reviewer', 'administrator'];
const RELEASE_ROLES = ['designer', 'engineer', 'administrator'];
const CHANGE_ROLES = ['engineer', 'reviewer', 'administrator'];

export function permissionsFor(
  session: Pick<Session, 'roles'> & { permissions?: string[] | null }
): Permissions {
  if (Array.isArray(session.permissions)) {
    const granted = new Set(session.permissions);
    const author = granted.has(PERMISSION.author);
    const review = granted.has(PERMISSION.review);
    const isAdmin = granted.has(PERMISSION.administer);
    return {
      isAdmin,
      canEdit: author,
      canReview: review,
      // Authors may release only revisions they created; the server enforces that.
      canRelease: author || review,
      canManageChanges: author || review,
    };
  }
  const has = (allowed: string[]) => session.roles.some((role) => allowed.includes(role));
  return {
    isAdmin: session.roles.includes('administrator'),
    canEdit: has(EDIT_ROLES),
    canReview: has(REVIEW_ROLES),
    canRelease: has(RELEASE_ROLES),
    canManageChanges: has(CHANGE_ROLES),
  };
}
