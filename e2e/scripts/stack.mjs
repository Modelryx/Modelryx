// Starts, shows and removes the Docker stack of the browser tests.
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../../', import.meta.url));
// A project of its own: its containers and volumes are never those of the application.
const compose = [
  ...['compose', '-p', 'modelryx-e2e', '--env-file', 'e2e/stack.env'],
  ...['-f', 'compose.yaml', '-f', 'compose.https.yaml', '-f', 'e2e/compose.yaml'],
];
const actions = {
  // Builds missing images; "up --build" also brings the existing ones up to date.
  up: ['up', '-d', ...process.argv.slice(3), 'api', 'general-worker', 'cad-worker', 'web'],
  logs: ['logs', '--no-color', '--tail', '300'],
  down: ['down', '--volumes', '--remove-orphans'],
};

// Variables of the shell win over the file, so an application setting could reach the tests.
const env = Object.fromEntries(
  Object.entries(process.env).filter(([name]) => !/^(MODELRYX_|POSTGRES_|COMPOSE_)/i.test(name))
);
const docker = (args) =>
  spawnSync('docker', [...compose, ...args], {
    cwd: root,
    env,
    stdio: 'inherit',
  }).status ?? 1;

const action = process.argv[2];
if (!Object.hasOwn(actions, action)) {
  console.error(`Usage: node scripts/stack.mjs ${Object.keys(actions).join('|')}`);
  process.exit(2);
}
const status = docker(actions[action]);
if (status !== 0) process.exit(status);

if (action === 'up') {
  const deadline = Date.now() + 180_000;
  const ready = () =>
    fetch('http://127.0.0.1:18000/health/ready').then(
      (response) => response.ok,
      () => false
    );
  while (!(await ready())) {
    if (Date.now() > deadline) {
      docker(actions.logs);
      console.error('The API did not become ready.');
      process.exit(1);
    }
    await new Promise((resolve) => setTimeout(resolve, 1000));
  }
  console.log('The browser-test stack is ready.');
}
