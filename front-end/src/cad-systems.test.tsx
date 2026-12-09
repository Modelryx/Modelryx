import { renderHook, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { useCadSystemCatalog } from './cad-systems';
import { mockFetch } from './test/fetch';

describe('useCadSystemCatalog', () => {
  it('maps ids, labels and aliases to the display label, ignoring case and punctuation', async () => {
    mockFetch(200, [
      { id: 'solidworks', label: 'SolidWorks', aliases: ['SW', 'sldprt'], hasWorker: false },
      { id: 'solid-edge', label: 'Solid Edge', aliases: [], hasWorker: true },
    ]);
    const { result } = renderHook(() => useCadSystemCatalog());
    await waitFor(() => expect(result.current.systems).toHaveLength(2));
    const { label } = result.current;
    expect(label('SOLIDWORKS')).toBe('SolidWorks');
    expect(label('sw')).toBe('SolidWorks');
    expect(label('Solid_Edge')).toBe('Solid Edge');
    expect(label('  Catia ')).toBe('Catia');
    expect(label(null)).toBe('');
  });
});
