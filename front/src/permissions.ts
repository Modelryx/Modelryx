import type { Session } from './api';

/**
 * What the signed-in user may do in the UI, derived from their roles. These only decide
 * what to show; the API enforces access on every request.
 */
export type Permissions = {
  isAdmin: boolean;
  /** Create items and edit engineering data. */
  canEdit: boolean;
  /** Review and approve revisions. */
  canReview: boolean;
  /** Release revisions. */
  canRelease: boolean;
};

const EDIT_ROLES = ['designer', 'engineer', 'reviewer', 'administrator'];
const REVIEW_ROLES = ['reviewer', 'administrator'];
const RELEASE_ROLES = ['designer', 'engineer', 'administrator'];

export function permissionsFor(session: Pick<Session, 'roles'>): Permissions {
  const has = (allowed: string[]) => session.roles.some((role) => allowed.includes(role));
  return {
    isAdmin: session.roles.includes('administrator'),
    canEdit: has(EDIT_ROLES),
    canReview: has(REVIEW_ROLES),
    canRelease: has(RELEASE_ROLES),
  };
}
