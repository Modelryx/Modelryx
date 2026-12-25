import { describe, expect, it } from 'vitest';
import { pmiLine, pmiNumber, type PmiAnnotation } from './pmiText';

const line = (entry: Partial<PmiAnnotation>) =>
  pmiLine({ stable_id: 'x', type: 'DIMENSION', ...entry });

describe('the words for annotations', () => {
  it('writes numbers like the CAD system, but never a wrong one', () => {
    expect(pmiNumber(20, 2)).toBe('20.00');
    // A computer stores 0.2375 as slightly less.
    expect(pmiNumber(0.2375, 3)).toBe('0.238');
    expect(pmiNumber(-0.2375, 3)).toBe('−0.238');
    // 0.05 mm in inches would be 0.00 with two decimals.
    expect(pmiNumber(0.0019685, 2)).toBe('0.002');
    expect(pmiNumber(0, 2)).toBe('0.00');
    expect(pmiNumber(0.78740157, undefined)).toBe('0.787402');
    expect(pmiNumber(35)).toBe('35');
  });

  it('keeps the signs of limits', () => {
    const boss = { subtype: 'diameter', value: 20, unit: 'mm', decimals: 2 };
    expect(line({ ...boss, upper: 0.05, lower: 0.02 })).toBe('Ø 20.00 +0.05 / +0.02 mm');
    expect(line({ ...boss, upper: 0.05, lower: -0.02 })).toBe('Ø 20.00 +0.05 / −0.02 mm');
    expect(line({ ...boss, upper: 0, lower: -0.2 })).toBe('Ø 20.00 0 / −0.20 mm');
    expect(line({ ...boss, upper: 0.2, lower: -0.2 })).toBe('Ø 20.00 ±0.20 mm');
    expect(line({ ...boss, fit: 'H7' })).toBe('Ø 20.00 H7 mm');
    expect(line({ value: 60, unit: 'deg', upper: 0.5, lower: -0.5 })).toBe('60° ±0.5°');
  });

  it('writes other kinds of dimensions', () => {
    const radius = { subtype: 'radius', unit: 'in', decimals: 3 };
    expect(line({ ...radius, value: 0.017, minimum: 0.012, maximum: 0.022, count: 31 })).toBe(
      '31 × R 0.017 (0.012 – 0.022) in'
    );
    expect(line({ ...radius, maximum: 0.5 })).toBe('R max. 0.500 in');
    expect(line({ value: 1.1, unit: 'in', reference: true })).toBe('(1.1 in)');
    expect(line({ value: 5, unit: 'mm', modifiers: ['controlled_radius'] })).toBe(
      '5 mm controlled radius'
    );
  });

  it('writes tolerances with their datums', () => {
    expect(
      line({
        type: 'GDT',
        subtype: 'position',
        value: 0.2,
        unit: 'mm',
        zone: 'diameter',
        modifiers: ['maximum_material_requirement', 'projected'],
        projected: 12,
        datums: [{ label: 'A' }, { label: 'H-J', modifiers: ['maximum_material_requirement'] }],
      })
    ).toBe('Position Ø 0.2 mm Ⓜ Ⓟ 12 A H-J Ⓜ');
    expect(line({ type: 'GDT', subtype: 'surface_profile', value: 0.5, unequal: 0.1 })).toBe(
      'Profile of a surface 0.5 Ⓤ 0.1'
    );
    expect(line({ type: 'GDT', subtype: 'straightness', value: 0.1, per: 25 })).toBe(
      'Straightness 0.1 / 25'
    );
  });

  it('writes datums, notes and symbols', () => {
    expect(line({ type: 'DATUM', subtype: 'feature', text: 'A' })).toBe('Datum A');
    expect(line({ type: 'DATUM', subtype: 'target', text: 'C1' })).toBe('Datum target C1');
    expect(line({ type: 'NOTE', text: 'Remove sharp edges' })).toBe('Remove sharp edges');
    expect(line({ type: 'OTHER', name: 'Surface Texture 1' })).toBe('Surface Texture 1');
    expect(line({ type: 'OTHER' })).toBe('Symbol');
  });
});
