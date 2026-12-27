// Builds the web app into e2e/.web and serves it, without touching front/dist or a dev server.
import { fileURLToPath } from 'node:url';
import { build, preview } from '../../front/node_modules/vite/dist/node/index.js';

const root = fileURLToPath(new URL('../../front/', import.meta.url));
const outDir = fileURLToPath(new URL('../.web/', import.meta.url));

if (process.argv[2] === 'build') {
  await build({ root, build: { outDir, emptyOutDir: true } });
} else {
  await preview({
    root,
    build: { outDir },
    preview: {
      host: '127.0.0.1',
      port: 15173,
      strictPort: true,
      allowedHosts: ['modelryx.test'],
    },
  });
  console.log('Serving the web app on port 15173.');
}
