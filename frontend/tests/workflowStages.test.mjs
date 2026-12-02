import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import test from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import ts from 'typescript';

// Compile the actual TSX component with the project's compiler, without a DOM or new test dependencies.
const sourceUrl = new URL('../src/WorkflowStagePanel.tsx', import.meta.url);
const compiled = ts.transpileModule(readFileSync(sourceUrl, 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX },
});
const component = {};
new Function('exports', 'require', compiled.outputText)(component, createRequire(sourceUrl));
const { WorkflowStagePanel } = component;

test('the progress record starts collapsed, summarizes the latest actual event and keeps ordered detail', () => {
  const stages = [
    { stage: 'research', status: 'completed', message: '资料核验完成' },
    { stage: 'planning', status: 'completed', message: '方案草稿已拟定' },
    { stage: 'review', status: 'blocked', message: '需要补充保障信息', reasoning: '隐藏推理内容' },
  ];
  const html = renderToStaticMarkup(createElement(WorkflowStagePanel, {
    info: [{ type: 'workflow_stages', stages }],
  }));
  const summary = html.match(/<summary>(.*?)<\/summary>/s)?.[1];
  assert.match(html, /<details class="workflow-progress">/);
  assert.doesNotMatch(html, /<details[^>]*\bopen(?:=|\s|>)/);
  assert.match(summary, /方案复核/);
  assert.match(summary, /已暂停/);
  assert.match(summary, /需要补充保障信息/);
  assert.doesNotMatch(summary, /资料核验完成/);
  assert.ok(html.indexOf('资料核验完成') < html.indexOf('方案草稿已拟定'));
  assert.doesNotMatch(html, /隐藏推理内容|reasoning/);
  assert.match(html, /aria-label="方案处理阶段记录"/);
});

test('ordinary messages do not gain synthetic workflow progress', () => {
  assert.equal(renderToStaticMarkup(createElement(WorkflowStagePanel, { info: undefined })), '');
  assert.equal(renderToStaticMarkup(createElement(WorkflowStagePanel, {
    info: [{ type: 'products', title: '推荐方案产品', products: [{ product_id: 8 }] }],
  })), '');
});

test('reaching the confirmation stage does not claim that user confirmation is complete', () => {
  const html = renderToStaticMarkup(createElement(WorkflowStagePanel, {
    info: [{ type: 'workflow_stages', stages: [
      { stage: 'awaiting_confirmation', status: 'completed', message: '请检查下方确认卡片' },
    ] }],
  }));
  const summary = html.match(/<summary>(.*?)<\/summary>/s)?.[1];
  assert.match(summary, /等待确认/);
  assert.doesNotMatch(summary, /已完成/);
});
