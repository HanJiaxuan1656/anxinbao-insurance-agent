import test from 'node:test';
import assert from 'node:assert/strict';
import { createEditorScope } from '../src/workbenchState.ts';

test('迟到的提交不能切回上一条记录或覆盖重新打开的同一条记录', () => {
  const editor = createEditorScope();
  editor.open('A');
  const first = editor.capture();
  assert.equal(first.isCurrent(), true);
  editor.close();
  assert.equal(first.isCurrent(), false);
  editor.open('B');
  assert.equal(first.isCurrent(), false);
  assert.equal(first.sameList(), true);
  const second = editor.capture();
  editor.open('A');
  assert.equal(first.isCurrent(), false);
  assert.equal(second.isCurrent(), false);
  assert.equal(editor.capture().isCurrent(), true);
});

test('换页、筛选或退出后，旧响应不能改写新列表或关闭刚打开的抽屉', () => {
  const editor = createEditorScope();
  editor.open('A');
  const submitted = editor.capture();
  editor.changeList();
  assert.equal(submitted.sameList(), false);
  const refresh = editor.capture();
  editor.open('B');
  assert.equal(refresh.isCurrent(), false);
  assert.equal(refresh.sameList(), true);
  const current = editor.capture();
  editor.reset();
  assert.equal(current.isCurrent(), false);
  assert.equal(current.sameList(), false);
});
