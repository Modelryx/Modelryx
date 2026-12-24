import loadManifold from 'manifold-3d';
import wasmUrl from 'manifold-3d/manifold.wasm?url';
import { findClashes, type ClashInput, type ClashReport } from './clashFinder';

export type ClashMessage =
  | { type: 'progress'; done: number; total: number }
  | { type: 'done'; report: ClashReport }
  | { type: 'failed'; message: string };

const PROGRESS_MS = 100;
const post = (message: ClashMessage, transfer: Transferable[] = []) =>
  self.postMessage(message, { transfer });

self.onmessage = async ({ data }: MessageEvent<ClashInput>) => {
  try {
    const manifold = await loadManifold({ locateFile: () => wasmUrl });
    manifold.setup();
    const search = findClashes(manifold, data);
    let told = -Infinity;
    for (;;) {
      const step = search.next();
      if (step.done) {
        const report = step.value;
        post(
          { type: 'done', report },
          report.places.flatMap(({ overlap }) => [overlap.positions.buffer, overlap.indices.buffer])
        );
        return;
      }
      if (performance.now() - told < PROGRESS_MS) continue;
      told = performance.now();
      post({ type: 'progress', ...step.value });
    }
  } catch (reason) {
    post({ type: 'failed', message: reason instanceof Error ? reason.message : String(reason) });
  }
};
