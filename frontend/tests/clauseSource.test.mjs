import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import test from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import { buildSync } from 'esbuild';

// Exercise the real drawer and source list without exporting private UI helpers.
const sourceUrl = new URL('../src/AdvisorPage.tsx', import.meta.url);
const compiled = buildSync({
  stdin: {
    contents: `${readFileSync(sourceUrl, 'utf8')}\nexport { ClauseSourceDetail, MessageContent };`,
    loader: 'tsx',
    resolveDir: fileURLToPath(new URL('../src/', import.meta.url)),
  },
  bundle: true, packages: 'external', platform: 'node', format: 'cjs',
  jsx: 'automatic', write: false,
});
const component = { exports: {} };
new Function('module', 'exports', 'require', compiled.outputFiles[0].text)(
  component, component.exports, createRequire(sourceUrl),
);
const { ClauseSourceDetail, MessageContent } = component.exports;

const source = {
  source_id: 'S1', clause_name: '保险主条款.pdf',
  content: '  # 原始条款\n保障金额为100万元。<sup>1</sup>\n不承担 **除外责任**。  ',
  source_sha256: 'a'.repeat(64), page_number: 50,
  page_text_sha256: 'b'.repeat(64), provenance_version: 'pdf_text_v1',
  extractor_version: 'pypdf:7.0.1',
};

function drawer(value) {
  return renderToStaticMarkup(createElement(ClauseSourceDetail, { source: value, answerContent: '保障金额为100万元。[S1]' }));
}

test('original PDF text stays literal and links to its physical page on the same origin', () => {
  const html = drawer({ ...source, url: 'https://untrusted.example/not-the-source.pdf' });
  assert.match(html, /PDF 物理第 50 页/);
  assert.ok(html.includes('href="/api/v1/clauses/' + 'a'.repeat(64) + '/pdf#page=50"'));
  assert.match(html, /target="_blank"/);
  assert.match(html, /rel="noopener noreferrer"/);
  assert.ok(html.includes('<pre class="clause-original-text">  # 原始条款\n保障金额为100万元。&lt;sup&gt;1&lt;/sup&gt;\n不承担 **除外责任**。  </pre>'));
  assert.doesNotMatch(html, /untrusted|<sup>|is-highlighted|markdown-message/);
});

test('invalid original-source identities cannot create a PDF link or an asserted page number', () => {
  for (const change of [
    { source_sha256: '../escape' }, { source_sha256: 'A'.repeat(64) },
    { source_sha256: 'a'.repeat(63) }, { source_sha256: 'a'.repeat(64) + '\n' }, { source_sha256: 1 },
    { page_number: 0 }, { page_number: -1 }, { page_number: 1.5 },
    { page_number: '50' }, { page_number: true }, { page_number: Number.MAX_SAFE_INTEGER + 1 },
    { page_text_sha256: null }, { page_text_sha256: 'wrong' }, { page_text_sha256: 'b'.repeat(64) + '\n' },
    { provenance_version: 'pdf_text_v2' }, { provenance_version: null },
    { extractor_version: 'pypdf:unknown' }, { extractor_version: null },
  ]) {
    const html = drawer({ ...source, ...change, pdf_url: 'javascript:alert(1)' });
    assert.doesNotMatch(html, /href=|PDF 物理第/);
    assert.match(html, /尚未核验/);
  }
});

test('legacy history stays readable and explicitly lacks verified original provenance', () => {
  const html = drawer({ source_id: 'S1', clause_name: '历史条款.pdf', content: '历史保障内容', page_number: 3 });
  assert.match(html, /历史保障内容/);
  assert.match(html, /尚未核验/);
  assert.doesNotMatch(html, /href=|PDF 物理第|is-highlighted/);
});

test('the source list labels physical pages only for a complete original-source identity', () => {
  const props = {
    message: { role: 'assistant', content: '保障范围见[S1]、[S2]。', additionalInfo: [{
      type: 'clause_sources', sources: [source, { source_id: 'S2', clause_name: '历史.pdf', content: '历史内容' }],
    }] },
    onSourceClick() {}, onApplyProduct() {}, onRefreshTicket() {},
    planItemStatuses: {}, refreshingTicketId: null,
  };
  const html = renderToStaticMarkup(createElement(MessageContent, props));
  assert.match(html, /保险主条款.pdf · PDF 物理第 50 页/);
  assert.match(html, /历史.pdf · 原文尚未核验/);
});
