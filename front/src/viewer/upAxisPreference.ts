// Pages load this file up front, so it must not import three.js.
import type { UpAxis } from './types';

/**
 * Up direction used by each CAD system for new documents. Preview files do not record
 * it, so an unknown system uses Z, the usual choice for engineering data.
 */
export function defaultUpAxis(cadSystem?: string | null): UpAxis {
  return /inventor|solid\s*works/i.test(cadSystem ?? '') ? 'y' : 'z';
}

const key = (cadSystem?: string | null) =>
  `modelryx-up-axis:${(cadSystem || 'other').toLowerCase().replace(/\s+/g, '')}`;

/** The up direction the person last chose for this CAD system, or its usual one. */
export function readUpAxis(cadSystem?: string | null): UpAxis {
  try {
    const saved = localStorage.getItem(key(cadSystem));
    if (saved === 'y' || saved === 'z') return saved;
  } catch {
    /* Storage can be blocked; use the default. */
  }
  return defaultUpAxis(cadSystem);
}

export function saveUpAxis(cadSystem: string | null | undefined, upAxis: UpAxis): void {
  try {
    localStorage.setItem(key(cadSystem), upAxis);
  } catch {
    /* The choice still applies to the open model. */
  }
}
