import { expect, it } from 'vitest';
import { uniqueWorkerFormats } from './workerFormats';

it('keeps one picker entry per system and extension without losing distinct formats', () => {
  const a = { id: 'a', cadSystem: 'Inventor', sourceExtensions: ['.ipt'] };
  const b = {
    id: 'b',
    cadSystem: 'Autodesk Inventor',
    cadSystemId: 'inventor',
    sourceExtensions: ['.ipt', '.iam'],
  };
  const other = { ...a, id: 'other', cadSystem: 'Other' };
  expect(uniqueWorkerFormats([a, b, { ...a, id: 'c' }, other])).toEqual([
    a,
    { ...b, sourceExtensions: ['.iam'] },
    other,
  ]);
  expect(b.sourceExtensions).toEqual(['.ipt', '.iam']);
});
