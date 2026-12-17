import assert from 'node:assert/strict';
import test from 'node:test';
import { componentHarness, jsonResponse } from './componentHarness.ts';

test('登录 API 将用户选择的账号类型发给服务端，未选择时使用自动识别', async () => {
  const requests = [];
  const app = componentHarness({
    fetch: async (_url, init) => {
      requests.push(JSON.parse(init.body));
      return jsonResponse({ access_token: 'synthetic', user: { id: 1, username: 'test', email: 'test@example.test' } });
    },
  });
  const { login } = app.load('api.ts');
  await login({ account: 'name@example.test', password: 'password', login_type: 'username' });
  await login({ account: 'name@example.test', password: 'password', login_type: 'email' });
  await login({ account: 'name@example.test', password: 'password' });
  assert.deepEqual(requests, [
    { account: 'name@example.test', password: 'password', login_type: 'username' },
    { account: 'name@example.test', password: 'password', login_type: 'email' },
    { account: 'name@example.test', password: 'password', login_type: 'auto' },
  ]);
});
