import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { gunzipSync } from 'node:zlib';
import type { Page } from '@playwright/test';
import { strToU8, zipSync } from 'fflate';

type Vector = [number, number, number];
type Component = { name: string; file: string; position_mm: Vector };
/** A CAD file of the tests; e2e/cad-worker/worker.py reads it. */
type CadDocument =
  | {
      kind: 'part';
      name: string;
      material: string | null;
      size_mm: Vector;
      derived_from?: string;
    }
  | { kind: 'assembly'; name: string; components: Component[] }
  | { kind: 'drawing'; name: string; shows: string[] };

/** What the Local CAD Agent hands to the page: a report and a ZIP file. */
export type CadPackage = { report: object; archive: Uint8Array };

const DOCUMENT_TYPES = {
  part: 'PART',
  assembly: 'ASSEMBLY',
  drawing: 'DRAWING',
};

/** Writes files and the report of the Inventor preprocessor about them, in the order given. */
function cadPackage(root: string, documents: Record<string, CadDocument>): CadPackage {
  // Other bytes in every test, because Modelryx recognizes a file that it already has.
  const run = randomUUID();
  const references = Object.entries(documents).flatMap(([path, document]): object[] => {
    const reference = (child: string) => ({
      parent_logical_path: path,
      child_logical_path: child,
      source_reference: child,
    });
    if (document.kind === 'drawing') return document.shows.map(reference);
    if (document.kind === 'part')
      return document.derived_from ? [reference(document.derived_from)] : [];
    return document.components.map(({ name, file, position_mm: [x, y, z] }) => ({
      ...reference(file),
      instance_name: name,
      occurrence_id: name,
      transform: [1, 0, 0, x, 0, 1, 0, y, 0, 0, 1, z, 0, 0, 0, 1],
      is_visible: true,
      is_suppressed: false,
    }));
  });
  return {
    report: {
      contract_version: '1.0',
      document_type: DOCUMENT_TYPES[documents[root].kind],
      root_file: root.split('/').pop(),
      root_logical_path: root,
      files: Object.entries(documents).map(([path, { kind }]) => ({
        logical_path: path,
        is_root: path === root,
        document_type: DOCUMENT_TYPES[kind],
      })),
      references,
      missing_references: [],
      isolated_reopen_validated: true,
    },
    archive: zipSync(
      Object.fromEntries(
        Object.entries(documents).map(([path, document]) => [
          path,
          strToU8(JSON.stringify({ ...document, run })),
        ])
      )
    ),
  };
}

/** One part with two drawings that are listed before it, as with "Vertical Plate" of Inventor. */
export const platePackage = () =>
  cadPackage('Plate.ipt', {
    'Plate.dwg': { kind: 'drawing', name: 'Plate', shows: ['Plate.ipt'] },
    'Plate.idw': { kind: 'drawing', name: 'Plate', shows: ['Plate.ipt'] },
    'Plate.ipt': {
      kind: 'part',
      name: 'Plate',
      material: 'Steel',
      size_mm: [100, 60, 20],
    },
  });

/**
 * Built like the "Stapler" sample of Inventor: a subassembly, parts that are derived from a master
 * part which is not in the assembly, and drawings that show the assembly and one of its parts.
 * One of the four parts has no material.
 */
export const staplerPackage = () =>
  cadPackage('Stapler.iam', {
    'Stapler.dwg': {
      kind: 'drawing',
      name: 'Stapler',
      shows: ['Components/Channel - Base.ipt', 'Stapler.iam'],
    },
    'Stapler.idw': {
      kind: 'drawing',
      name: 'Stapler',
      shows: ['Components/Channel - Base.ipt', 'Stapler.iam'],
    },
    'Stapler.iam': {
      kind: 'assembly',
      name: 'Stapler',
      components: [
        {
          name: 'Bottom:1',
          file: 'Components/Bottom.iam',
          position_mm: [0, 0, 0],
        },
        {
          name: 'Channel - Base:1',
          file: 'Components/Channel - Base.ipt',
          position_mm: [0, 0, 30],
        },
        {
          name: 'Spring:1',
          file: 'Components/Spring.ipt',
          position_mm: [0, 0, 60],
        },
      ],
    },
    'Components/Bottom.iam': {
      kind: 'assembly',
      name: 'Bottom',
      components: [
        {
          name: 'Bottom - Back:1',
          file: 'Components/Bottom - Back.ipt',
          position_mm: [0, 0, 0],
        },
        {
          name: 'Bottom - Front:1',
          file: 'Components/Bottom - Front.ipt',
          position_mm: [70, 0, 0],
        },
      ],
    },
    'Components/Bottom - Master.ipt': {
      kind: 'part',
      name: 'Bottom - Master',
      material: 'ABS Plastic',
      size_mm: [130, 40, 20],
    },
    'Components/Bottom - Back.ipt': {
      kind: 'part',
      name: 'Bottom - Back',
      material: 'ABS Plastic',
      size_mm: [60, 40, 20],
      derived_from: 'Components/Bottom - Master.ipt',
    },
    'Components/Bottom - Front.ipt': {
      kind: 'part',
      name: 'Bottom - Front',
      material: 'ABS Plastic',
      size_mm: [60, 40, 15],
      derived_from: 'Components/Bottom - Master.ipt',
    },
    'Components/Channel - Base.ipt': {
      kind: 'part',
      name: 'Channel - Base',
      material: 'Galvanized Steel',
      size_mm: [130, 20, 15],
    },
    'Components/Spring.ipt': {
      kind: 'part',
      name: 'Spring',
      material: null,
      size_mm: [90, 10, 10],
    },
  });

/** A public STEP file (see the README beside it), with a comment that makes it a new file. */
export function stepFile() {
  const packed = readFileSync(
    new URL('../../workers/step/tests/fixtures/pmi/nist-ctc-01.stp.gz', import.meta.url)
  );
  const text = gunzipSync(packed).toString('latin1');
  return {
    name: 'nist-ctc-01.stp',
    mimeType: 'application/octet-stream',
    buffer: Buffer.from(text.replace('HEADER;', `HEADER;\n/* ${randomUUID()} */`), 'latin1'),
  };
}

const AGENT = 'http://127.0.0.1:47832';

/**
 * Answers for the Local CAD Agent, so that a test never reaches one that is installed on this
 * computer. "forbidden" is an agent that does not allow the address of the web app.
 */
export async function useCadAgent(page: Page, answer: CadPackage | 'forbidden') {
  const headers = {
    'Access-Control-Allow-Origin': '*',
    'Access-Control-Allow-Headers': 'content-type',
    'Access-Control-Allow-Private-Network': 'true',
  };
  await page.route(`${AGENT}/**`, async (route) => {
    const { pathname } = new URL(route.request().url());
    if (route.request().method() === 'OPTIONS') return route.fulfill({ status: 204, headers });
    if (answer === 'forbidden')
      return route.fulfill({
        status: 403,
        headers,
        json: { error: 'Origin is not allowed' },
      });
    if (pathname === '/health') return route.fulfill({ headers, json: { status: 'ok' } });
    if (pathname === '/api/v1/selections')
      return route.fulfill({
        headers,
        json: {
          status: 'complete',
          report: answer.report,
          package_url: `${AGENT}/package`,
          worker_id: 'inventor',
          cad_system: 'inventor',
        },
      });
    if (pathname === '/package')
      return route.fulfill({
        headers: { ...headers, 'Content-Type': 'application/zip' },
        body: Buffer.from(answer.archive),
      });
    return route.fulfill({ status: 404, headers });
  });
}
