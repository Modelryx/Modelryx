import { describe, expect, it } from 'vitest';
import { permissionsFor } from './permissions';

describe('permissionsFor', () => {
  it('gives administrators every permission', () => {
    expect(permissionsFor({ roles: ['administrator'] })).toEqual({
      isAdmin: true,
      canEdit: true,
      canReview: true,
      canRelease: true,
      canManageChanges: true,
    });
  });
  it('lets reviewers edit and review but not release', () => {
    expect(permissionsFor({ roles: ['reviewer'] })).toEqual({
      isAdmin: false,
      canEdit: true,
      canReview: true,
      canRelease: false,
      canManageChanges: true,
    });
  });
  it('lets designers edit and release but not review', () => {
    expect(permissionsFor({ roles: ['designer'] })).toMatchObject({
      canEdit: true,
      canReview: false,
      canRelease: true,
    });
  });
  it('gives viewers read access only', () => {
    expect(permissionsFor({ roles: ['viewer'] })).toEqual({
      isAdmin: false,
      canEdit: false,
      canReview: false,
      canRelease: false,
      canManageChanges: false,
    });
  });
  it('keeps designers out of engineering changes, as before', () => {
    expect(permissionsFor({ roles: ['designer'] }).canManageChanges).toBe(false);
  });
});

describe('permissionsFor with server permissions', () => {
  it('uses the permission list instead of roles', () => {
    expect(permissionsFor({ roles: ['administrator'], permissions: ['item.author'] })).toEqual({
      isAdmin: false,
      canEdit: true,
      canReview: false,
      canRelease: true,
      canManageChanges: true,
    });
  });
  it('lets review-only users review and release but not edit', () => {
    expect(permissionsFor({ roles: [], permissions: ['revision.review'] })).toEqual({
      isAdmin: false,
      canEdit: false,
      canReview: true,
      canRelease: true,
      canManageChanges: true,
    });
  });
  it('does not give administrators authoring or review on their own', () => {
    expect(
      permissionsFor({ roles: ['administrator'], permissions: ['system.administer'] })
    ).toEqual({
      isAdmin: true,
      canEdit: false,
      canReview: false,
      canRelease: false,
      canManageChanges: false,
    });
  });
  it('treats an empty list as no permissions', () => {
    expect(permissionsFor({ roles: ['administrator'], permissions: [] })).toMatchObject({
      isAdmin: false,
      canEdit: false,
    });
  });
});
