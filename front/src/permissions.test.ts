import { describe, expect, it } from 'vitest';
import { permissionsFor } from './permissions';

describe('permissionsFor', () => {
  it('gives administrators every permission', () => {
    expect(permissionsFor({ roles: ['administrator'] })).toEqual({
      isAdmin: true,
      canEdit: true,
      canReview: true,
      canRelease: true,
    });
  });
  it('lets reviewers edit and review but not release', () => {
    expect(permissionsFor({ roles: ['reviewer'] })).toEqual({
      isAdmin: false,
      canEdit: true,
      canReview: true,
      canRelease: false,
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
    });
  });
});
