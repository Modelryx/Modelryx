import { describe, expect, it } from 'vitest';
import {
  bomInstanceNames,
  cadProfile,
  createsManagedItem,
  fileSha256,
  flattenEditOccurrences,
  logicalPathDepth,
  managedBomReferences,
  normalizedCadReference,
  relatedSupportPaths,
  retainedFileOccurrence,
  setOccurrenceCheckoutStatus,
  withoutProcessingSupport,
  type CadDependencyReport,
  type EditOccurrence,
  type FileEntry,
} from './model';

type Reference = NonNullable<CadDependencyReport['references']>[number];
const reference = (parent: string, child: string, extra: Partial<Reference> = {}): Reference => ({
  parent_logical_path: parent,
  child_logical_path: child,
  ...extra,
});

const entry = (logicalPath: string, extra: Partial<FileEntry> = {}): FileEntry => ({
  file: new File([], logicalPath.split('/').at(-1) ?? logicalPath),
  logicalPath,
  sha256: null,
  status: 'ready',
  isDuplicate: false,
  itemNumber: '',
  itemName: '',
  description: '',
  revision: 'A',
  category: '',
  uploadProgress: 0,
  ...extra,
});

const report = (extra: Partial<CadDependencyReport> = {}): CadDependencyReport => ({
  document_type: 'ASSEMBLY',
  root_file: 'root.asm',
  root_logical_path: 'root.asm',
  files: [],
  missing_references: [],
  ...extra,
});

const occurrence = (
  id: string,
  sourceReference: string,
  item: { name: string; number: string },
  children: EditOccurrence[] = []
): EditOccurrence => ({
  id,
  occurrence_key: id,
  source_reference: sourceReference,
  quantity: 1,
  child_item: { id: `item-${id}`, item_number: item.number, name: item.name, item_type: 'PART' },
  child_revision: {
    id: `rev-${id}`,
    revision_code: 'A',
    lifecycle_state: 'WIP',
    checkout_status: 'AVAILABLE',
  },
  children,
});

describe('bomInstanceNames', () => {
  it('prefers occurrence key, then path, then a parent-scoped fallback', () => {
    expect(
      bomInstanceNames([
        reference('root', 'a', { occurrence_key: 'key-1', occurrence_path: 'path-1' }),
        reference('root', 'b', { occurrence_path: 'path-2' }),
        reference('root', 'c', { instance_name: 'Bolt:1' }),
        reference('root', 'd'),
      ])
    ).toEqual(['key-1', 'path-2', 'root::Bolt:1', 'root::d']);
  });

  it('numbers repeated names within one parent, ignoring case', () => {
    expect(
      bomInstanceNames([
        reference('root', 'bolt', { instance_name: 'Bolt' }),
        reference('ROOT', 'bolt', { instance_name: 'Bolt' }),
        reference('root', 'bolt', { instance_name: 'Bolt' }),
        reference('sub', 'bolt', { instance_name: 'Bolt' }),
      ])
    ).toEqual(['root::Bolt', 'ROOT::Bolt [2]', 'root::Bolt [3]', 'sub::Bolt']);
  });

  it('skips a suffix that another occurrence already uses', () => {
    expect(
      bomInstanceNames([
        reference('root', 'a', { occurrence_key: 'Bolt' }),
        reference('root', 'b', { occurrence_key: 'Bolt' }),
        reference('root', 'c', { occurrence_key: 'Bolt [2]' }),
      ])
    ).toEqual(['Bolt', 'Bolt [3]', 'Bolt [2]']);
  });

  it('keeps every name within the 255 character column limit', () => {
    const long = 'x'.repeat(300);
    const names = bomInstanceNames([
      reference('root', 'a', { occurrence_key: long }),
      reference('root', 'b', { occurrence_key: long }),
    ]);
    expect(names.map((name) => name.length)).toEqual([255, 255]);
    expect(names[1].endsWith(' [2]')).toBe(true);
  });
});

describe('managedBomReferences', () => {
  it('drops only references marked as not BOM occurrences', () => {
    const kept = reference('root', 'a');
    const flagged = reference('root', 'b', { properties: { is_bom_occurrence: false } });
    const explicit = reference('root', 'c', { properties: { is_bom_occurrence: true } });
    expect(managedBomReferences([kept, flagged, explicit])).toEqual([kept, explicit]);
  });
});

describe('cadProfile', () => {
  it('maps STEP files to the STEP profile', () => {
    expect(cadProfile('Bracket.STP')).toEqual({
      cadSystem: 'STEP',
      nativeFormat: 'STEP',
      artifactType: 'STEP',
      itemType: 'PART',
    });
  });

  it('maps FreeCAD and unknown native files by document type', () => {
    expect(cadProfile('frame.FCStd', 'ASSEMBLY')).toEqual({
      cadSystem: 'FreeCAD',
      nativeFormat: 'FCStd',
      artifactType: 'CAD_ASSEMBLY',
      itemType: 'ASSEMBLY',
    });
    expect(cadProfile('plan.dwg', 'DRAWING')).toMatchObject({
      cadSystem: 'Unknown',
      nativeFormat: 'DWG',
      artifactType: 'DRAWING',
      itemType: 'PART',
    });
    expect(cadProfile('part.ipt')).toMatchObject({ artifactType: 'CAD_MODEL' });
  });
});

describe('logicalPathDepth', () => {
  it('counts folders with either slash style', () => {
    expect(logicalPathDepth('root.asm')).toBe(0);
    expect(logicalPathDepth('sub/part.ipt')).toBe(1);
    expect(logicalPathDepth('a\\b/part.ipt')).toBe(2);
  });
});

describe('createsManagedItem', () => {
  it('creates items for parts and assemblies, and for anything without a report', () => {
    expect(createsManagedItem(entry('a.ipt', { documentType: 'PART' }), report())).toBe(true);
    expect(createsManagedItem(entry('notes.txt', { documentType: 'UNKNOWN' }), null)).toBe(true);
  });

  it('skips drawings and supporting files that are not the root', () => {
    expect(createsManagedItem(entry('a.idw', { documentType: 'DRAWING' }), report())).toBe(false);
    expect(
      createsManagedItem(
        entry('lib.dat', { documentType: 'SUPPORTING', externalCadSystem: 'Inventor' }),
        null
      )
    ).toBe(false);
  });

  it('follows a worker that marks a file as unmanaged, except for the root', () => {
    const files = [
      { logical_path: 'root.asm', is_root: true, managed_item: false },
      { logical_path: 'skel.ipt', is_root: false, managed_item: false },
    ];
    expect(createsManagedItem(entry('skel.ipt', { documentType: 'PART' }), report({ files }))).toBe(
      false
    );
    expect(
      createsManagedItem(entry('root.asm', { documentType: 'ASSEMBLY' }), report({ files }))
    ).toBe(true);
  });
});

describe('relatedSupportPaths', () => {
  it('finds support files linked to the owner in either direction, once each', () => {
    expect(
      relatedSupportPaths(
        'root.asm',
        ['project.ipj', 'lib.dat', 'unrelated.dat'],
        [
          reference('project.ipj', 'root.asm'),
          reference('root.asm', 'lib.dat'),
          reference('root.asm', 'lib.dat'),
          reference('root.asm', 'part.ipt'),
        ]
      )
    ).toEqual(['project.ipj', 'lib.dat']);
  });
});

describe('withoutProcessingSupport', () => {
  it('returns the same report when there is nothing to move', () => {
    const original = report({ files: [{ logical_path: 'root.asm', is_root: true }] });
    expect(withoutProcessingSupport(original)).toBe(original);
  });

  it('removes support files and moves linked-resource gaps to supporting references', () => {
    const result = withoutProcessingSupport(
      report({
        files: [
          { logical_path: 'root.asm', is_root: true, document_type: 'ASSEMBLY' },
          { logical_path: 'design.ipj', is_root: false, document_type: 'PROJECT' },
        ],
        references: [reference('design.ipj', 'root.asm'), reference('root.asm', 'part.ipt')],
        missing_references: [
          { reference: 'part2.ipt', referenced_by: 'root.asm' },
          { reference: 'steel.png', referenced_by: 'root.asm', kind: 'Linked-Resource' },
        ],
        missing_supporting_references: [{ reference: 'old.dat', referenced_by: 'root.asm' }],
      })
    );
    expect(result.files.map((file) => file.logical_path)).toEqual(['root.asm']);
    expect(result.references).toEqual([reference('root.asm', 'part.ipt')]);
    expect(result.missing_references).toEqual([
      { reference: 'part2.ipt', referenced_by: 'root.asm' },
    ]);
    expect(result.missing_supporting_references?.map((item) => item.reference)).toEqual([
      'old.dat',
      'steel.png',
    ]);
  });
});

describe('edit occurrences', () => {
  const tree = [
    occurrence('1', 'sub.iam', { name: 'Sub assembly', number: 'ASM-1' }, [
      occurrence('2', 'Parts\\Bolt M6.ipt', { name: 'Bolt M6', number: 'PRT-100' }),
    ]),
    occurrence('3', 'bracket.ipt', { name: 'Bracket', number: 'PRT-200' }),
  ];

  it('flattens nested occurrences with their depth', () => {
    expect(
      flattenEditOccurrences(tree).map(({ occurrence: item, depth }) => [item.id, depth])
    ).toEqual([
      ['1', 0],
      ['2', 1],
      ['3', 0],
    ]);
  });

  it('normalizes CAD references for comparison', () => {
    expect(normalizedCadReference('.\\Parts\\Bolt.IPT')).toBe('parts/bolt.ipt');
    expect(normalizedCadReference(null)).toBe('');
  });

  it('matches a retained file to the best occurrence', () => {
    const match = (reference_name: string | null, filename: string) =>
      retainedFileOccurrence({ reference_name, filename }, tree)?.id;
    expect(match('parts/bolt m6.ipt', 'whatever.ipt')).toBe('2');
    expect(match('C:/work/bracket.ipt', 'x.ipt')).toBe('3');
    expect(match(null, 'upload/bracket.ipt')).toBe('3');
    expect(match(null, 'bolt-m6.ipt')).toBe('2');
    expect(match(null, 'prt_200.step')).toBe('3');
    expect(match(null, 'nothing.ipt')).toBeUndefined();
  });

  it('updates checkout status deep in the tree without mutating it', () => {
    const updated = setOccurrenceCheckoutStatus(tree, 'rev-2', 'CHECKED_OUT');
    expect(updated[0].children[0].child_revision.checkout_status).toBe('CHECKED_OUT');
    expect(updated[1].child_revision.checkout_status).toBe('AVAILABLE');
    expect(tree[0].children[0].child_revision.checkout_status).toBe('AVAILABLE');
  });
});

describe('fileSha256', () => {
  // Compare against the platform's Web Crypto implementation.
  const sha = async (bytes: Uint8Array<ArrayBuffer>) =>
    Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), (byte) =>
      byte.toString(16).padStart(2, '0')
    ).join('');

  it.each([0, 1, 55, 56, 63, 64, 65, 1000])(
    'matches Web Crypto for a %i byte file',
    async (size) => {
      const bytes = Uint8Array.from({ length: size }, (_, index) => (index * 31 + 7) % 256);
      await expect(fileSha256(new File([bytes], 'part.bin'))).resolves.toBe(await sha(bytes));
    }
  );

  it('hashes across 4 MB chunk boundaries and reports progress', async () => {
    const bytes = new Uint8Array(4 * 1024 * 1024 + 100).map((_, index) => index % 251);
    const progress: number[] = [];
    await expect(
      fileSha256(new File([bytes], 'big.bin'), (percent) => progress.push(percent))
    ).resolves.toBe(await sha(bytes));
    expect(progress).toEqual([50, 100]);
  });
});
