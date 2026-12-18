import assert from 'node:assert/strict';
import test from 'node:test';

import {
  normalizeAuthSession,
  normalizeUserSummary,
  parseStoredSession,
} from '../src/auth.ts';

test('normalizeAuthSession 正确转换后端 snake_case 字段为前端会话结构', () => {
  const session = normalizeAuthSession({
    access_token: 'jwt.token.value',
    user: {
      id: 42,
      username: 'alice',
      email: 'alice@example.com',
      display_name: '爱丽丝',
    },
  });

  assert.deepEqual(session, {
    accessToken: 'jwt.token.value',
    user: {
      id: 42,
      username: 'alice',
      email: 'alice@example.com',
      displayName: '爱丽丝',
      role: 'user',
    },
  });
});

test('normalizeUserSummary 支持缺失 display_name 回退为 null 与 role 透传', () => {
  assert.deepEqual(
    normalizeUserSummary({
      id: 1,
      username: 'bob',
      email: 'bob@example.com',
    }),
    {
      id: 1,
      username: 'bob',
      email: 'bob@example.com',
      displayName: null,
      role: 'user',
    },
  );
  assert.equal(
    normalizeUserSummary({
      id: 2,
      username: 'ops',
      email: 'ops@example.com',
      role: 'agent',
    }).role,
    'agent',
  );
});

test('parseStoredSession 拒绝缺少 accessToken 的旧格式缓存及损坏数据', () => {
  assert.equal(parseStoredSession(null), null);
  assert.equal(parseStoredSession('not-json'), null);
  assert.equal(
    parseStoredSession(JSON.stringify({ user: { id: 1, username: 'heima', email: 'a@b.com' } })),
    null,
  );
  assert.equal(
    parseStoredSession(JSON.stringify({ accessToken: '   ', user: { id: 1, username: 'a', email: 'a@b.com' } })),
    null,
  );

  const valid = parseStoredSession(
    JSON.stringify({
      accessToken: 'valid-token',
      user: { id: 9, username: 'carol', email: 'carol@example.com', displayName: null },
    }),
  );
  assert.deepEqual(valid, {
    accessToken: 'valid-token',
    user: { id: 9, username: 'carol', email: 'carol@example.com', displayName: null, role: 'user' },
  });
});
