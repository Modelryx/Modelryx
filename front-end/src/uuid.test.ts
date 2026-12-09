import { describe, expect, it, vi } from 'vitest';
import { randomUUID } from './uuid';

const UUID_V4 = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/;

describe('randomUUID', () => {
  it('uses crypto.randomUUID when the browser has it', () => {
    vi.stubGlobal('crypto', { randomUUID: () => 'native-id' });
    expect(randomUUID()).toBe('native-id');
  });

  it('builds a version-4 UUID from getRandomValues on non-secure pages', () => {
    vi.stubGlobal('crypto', {
      getRandomValues: (bytes: Uint8Array) => bytes.fill(0xff),
    });
    const value = randomUUID();
    expect(value).toMatch(UUID_V4);
    expect(value).toBe('ffffffff-ffff-4fff-bfff-ffffffffffff');
  });

  it('still returns a valid UUID with no crypto API at all', () => {
    vi.stubGlobal('crypto', undefined);
    const values = new Set(Array.from({ length: 50 }, () => randomUUID()));
    for (const value of values) expect(value).toMatch(UUID_V4);
    expect(values.size).toBe(50);
  });
});
