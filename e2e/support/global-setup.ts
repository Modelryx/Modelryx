import { ADMIN, Api, ApiError, DESIGNER, REVIEWER } from './stack';

const GROUP = 'Browser tests';

/** Adds the accounts and registers the CAD worker, unless an earlier run already did. */
export default async function globalSetup() {
  let admin: Api;
  try {
    admin = await Api.signIn(ADMIN);
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw new Error('The browser-test stack is not running. Start it with: npm run stack:up');
  }
  await admin.request('/admin/external-workers/inventor', 'PUT', {
    url: 'http://cad-worker:8090',
    enabled: true,
  });
  const groups = await admin.request<Array<{ id: string; name: string }>>('/admin/groups');
  const group =
    groups.find(({ name }) => name === GROUP) ??
    (await admin.request<{ id: string }>('/admin/groups', 'POST', {
      name: GROUP,
      roles: ['designer', 'reviewer'],
    }));
  for (const [account, role] of [
    [DESIGNER, 'designer'],
    [REVIEWER, 'reviewer'],
  ] as const) {
    await admin
      .request('/admin/users', 'POST', {
        username: account.username,
        display_name: account.name,
        password: account.password,
        memberships: [{ group_id: group.id, role }],
      })
      .catch((error) => {
        if (!(error instanceof ApiError && error.status === 409)) throw error;
      });
  }
}
