import { describe, expect, it } from 'vitest';
import type { ColorShape } from '../viewer';
import { groupShapes, hasValues, PALETTE, type PartData, type PreviewPartData } from './partColors';

const part = (id: string, changes: Partial<PartData> = {}): PartData => ({
  item_id: `item-${id}`,
  item_number: id,
  item_name: id,
  item_type: 'PART',
  revision_id: id,
  revision_code: 'A',
  material: null,
  class_path: [],
  standard_status: null,
  release_state: 'WORKING',
  ...changes,
});
const data = (parts: PartData[], links: Record<string, string>): PreviewPartData => ({
  parts,
  links: Object.entries(links).map(([preview_id, revision_id]) => ({
    preview_id,
    revision_id,
    by_name: false,
  })),
  unlinked: 0,
  whole: null,
});
const shape = (id: string, path = [id], material?: string): ColorShape => ({ id, path, material });
const short = (groups: ReturnType<typeof groupShapes>) =>
  groups.map(({ label, shapes, count }) => [label, shapes.join(), count]);

describe('groupShapes', () => {
  it('uses the material of the 3D file, or else that of the item', () => {
    const known = data(
      [part('housing', { material: 'Aluminium' }), part('bolt', { material: 'steel' })],
      { h: 'housing', b1: 'bolt', b2: 'bolt', p: 'bolt' }
    );
    const groups = groupShapes(
      [
        shape('h', ['root', 'h']),
        shape('b1'),
        shape('b2', ['b2'], 'ByLayer'),
        shape('p', ['p'], ' Steel '),
        shape('x', ['root', 'x'], 'Brass'),
        shape('y'),
      ],
      known,
      'material'
    );
    // The most frequent first. Upper and lower case do not make another material.
    expect(short(groups)).toEqual([
      ['steel', 'b1,b2,p', 3],
      ['Aluminium', 'h', 1],
      ['Brass', 'x', 1],
      ['Not linked to an item', 'y', 1],
    ]);
    expect(groups.slice(0, 3).map(({ color }) => color)).toEqual(PALETTE.slice(0, 3));
  });

  it('takes the closest component, and no material from an assembly', () => {
    const known = data(
      [
        part('unit', { item_type: 'ASSEMBLY', material: 'Steel', release_state: 'RELEASED' }),
        part('pin', { material: 'Brass', release_state: 'OBSOLETE' }),
      ],
      { u: 'unit', p: 'pin' }
    );
    const shapes = [
      shape('u/1', ['root', 'u']),
      shape('p/1', ['root', 'u', 'p']),
      shape('p/2', ['root', 'u', 'p']),
    ];
    expect(short(groupShapes(shapes, known, 'material'))).toEqual([
      ['Brass', 'p/1,p/2', 1],
      ['No material', 'u/1', 1],
    ]);
    expect(short(groupShapes(shapes, known, 'release'))).toEqual([
      ['Released', 'u/1', 1],
      ['Obsolete', 'p/1,p/2', 1],
    ]);
  });

  it('gives states the same color in every model', () => {
    const color = (states: string[]) =>
      groupShapes(
        states.map((state) => shape(state)),
        data(
          states.map((state) => part(state, { standard_status: state })),
          Object.fromEntries(states.map((state) => [state, state]))
        ),
        'standard'
      ).find(({ key }) => key === 'OBSOLETE')?.color;
    expect(color(['OBSOLETE'])).toBe(color(['PREFERRED', 'APPROVED', 'RESTRICTED', 'OBSOLETE']));
  });

  it('colors the model of a single part as a whole', () => {
    const known = { ...data([part('p', { material: 'Steel' })], {}), whole: 'p' };
    const shapes = [shape('body 1'), shape('body 2', ['body 2'], 'Rubber')];
    expect(short(groupShapes(shapes, known, 'material'))).toEqual([
      ['Rubber', 'body 2', 1],
      ['Steel', 'body 1', 1],
    ]);
  });

  it('puts rare materials together when there are more than colors', () => {
    const shapes = Array.from({ length: 12 }, (_, i) => shape(`s${i}`, [`s${i}`], `M${i}`));
    shapes.push(shape('again', ['again'], 'M11'));
    const groups = groupShapes(shapes, undefined, 'material');
    expect(groups).toHaveLength(PALETTE.length);
    expect(groups[0].label).toBe('M11');
    expect(groups[7]).toMatchObject({ label: 'Other (5 materials)', count: 5 });
    expect(PALETTE).not.toContain(groups[7].color);
  });

  it('goes up the class tree until the colors are enough', () => {
    const classes = (count: number) => {
      const ids = Array.from({ length: count }, (_, i) => `c${i}`);
      const known = data(
        [
          ...ids.map((id, i) =>
            part(id, {
              class_path: [
                { code: 'ALL', name: 'Everything' },
                { code: i % 2 ? 'S' : 'N', name: i % 2 ? 'Screws' : 'Nuts' },
                { code: id, name: id },
              ],
            })
          ),
          part('general', { class_path: [{ code: 'ALL', name: 'Everything' }] }),
        ],
        Object.fromEntries([...ids, 'general'].map((id) => [id, id]))
      );
      return short(
        groupShapes(
          [...ids, 'general'].map((id) => shape(id)),
          known,
          'class'
        )
      );
    };
    expect(classes(3).map(([label]) => label)).toEqual(['c0', 'c1', 'c2', 'Everything']);
    expect(classes(12)).toEqual([
      ['Nuts', 'c0,c2,c4,c6,c8,c10', 6],
      ['Screws', 'c1,c3,c5,c7,c9,c11', 6],
      ['Everything', 'general', 1],
    ]);
  });

  it('knows when there is nothing to see', () => {
    const known = data([part('p')], { p: 'p' });
    expect(hasValues(groupShapes([shape('p')], known, 'class'))).toBe(false);
    expect(hasValues(groupShapes([shape('p')], known, 'release'))).toBe(true);
    // Without data from the server, the 3D file can still have materials.
    expect(hasValues(groupShapes([shape('p')], undefined, 'release'))).toBe(false);
    expect(hasValues(groupShapes([shape('p', ['p'], 'Steel')], undefined, 'material'))).toBe(true);
  });
});
