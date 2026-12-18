import { FilePdfOutlined } from '@ant-design/icons';
import { Drawer } from 'antd';

import { MarkdownMessage } from '../../MarkdownMessage';
import type { ClauseSource } from '../../types';
import { documentName, escapeRegExp, textOf } from './advisorFormatters';

export interface SelectedSource {
  source: ClauseSource;
  answerContent: string;
}

const STOP_WORDS = new Set([
  '保险',
  '条款',
  '产品',
  '可以',
  '如果',
  '以及',
  '或者',
  '这个',
  '该款',
  '相关',
  '责任',
  '保障',
]);

function normalizeText(text: string): string {
  return text.replace(/\s+/g, ' ').trim();
}

function significantTokens(text: string): Set<string> {
  const normalized = normalizeText(text);
  const tokens = new Set<string>();
  for (const match of normalized.matchAll(/[\u4e00-\u9fa5]{2,}|[a-zA-Z0-9]{2,}/g)) {
    const token = match[0].toLowerCase();
    if (!STOP_WORDS.has(token)) tokens.add(token);
  }
  return tokens;
}

function textSimilarity(left: string, right: string): number {
  const leftTokens = significantTokens(left);
  const rightTokens = significantTokens(right);
  if (leftTokens.size === 0 || rightTokens.size === 0) return 0;
  let overlap = 0;
  for (const token of leftTokens) {
    if (rightTokens.has(token)) overlap += 1;
  }
  return overlap / Math.sqrt(leftTokens.size * rightTokens.size);
}

function findReferenceSentence(content: string, sourceId: string): string | null {
  const normalized = content.replace(/\n+/g, ' ');
  const pattern = new RegExp(`[^。！？.!?]*\\[?${escapeRegExp(sourceId)}\\]?[^。！？.!?]*[。！？.!?]?`);
  const match = normalized.match(pattern);
  return match?.[0]?.replace(new RegExp(`\\[?${escapeRegExp(sourceId)}\\]?`, 'g'), '').trim() || null;
}

function buildHighlightedBlocks(answerContent: string, source: ClauseSource): Set<string> {
  const referenceSentence = findReferenceSentence(answerContent, source.source_id);
  const content = source.content ?? '';
  if (!referenceSentence || !content) return new Set();

  const paragraphs = content
    .split(/\n{2,}/)
    .map((item) => item.trim())
    .filter((item) => item && !item.startsWith('#'));
  const scored = paragraphs
    .map((paragraph) => ({
      paragraph,
      score: textSimilarity(referenceSentence, paragraph),
    }))
    .filter((item) => item.score >= 0.08)
    .sort((left, right) => right.score - left.score)
    .slice(0, 2);
  return new Set(scored.map((item) => normalizeText(item.paragraph)));
}

function sectionPathParts(value: unknown): string[] {
  if (Array.isArray(value)) {
    return value.map((item) => textOf(item).trim()).filter(Boolean);
  }
  return textOf(value)
    .split(/\s*[>/／|]\s*|\s{2,}/)
    .map((item) => item.trim())
    .filter(Boolean);
}

function SectionPath({ value }: { value: unknown }) {
  const parts = sectionPathParts(value);
  if (parts.length === 0) return null;
  return (
    <div className="section-path">
      {parts.map((part, index) => (
        <span key={`${part}-${index}`}>{part}</span>
      ))}
    </div>
  );
}

interface CitationDrawerProps {
  selectedSource: SelectedSource | null;
  onClose: () => void;
}

export function CitationDrawer({ selectedSource, onClose }: CitationDrawerProps) {
  const highlightedBlocks = selectedSource
    ? buildHighlightedBlocks(selectedSource.answerContent, selectedSource.source)
    : new Set<string>();

  return (
    <Drawer open={selectedSource !== null} title="条款引用" width={680} onClose={onClose}>
      {selectedSource ? (
        <div className="clause-source-detail">
          <div className="clause-source-header">
            <FilePdfOutlined />
            <div>
              <h3>{documentName(selectedSource.source)}</h3>
              <dl>
                {selectedSource.source.clause_no ? (
                  <div>
                    <dt>注册号</dt>
                    <dd>{selectedSource.source.clause_no}</dd>
                  </div>
                ) : null}
                {selectedSource.source.section_path ? (
                  <div>
                    <dt>章节</dt>
                    <dd>
                      <SectionPath value={selectedSource.source.section_path} />
                    </dd>
                  </div>
                ) : null}
              </dl>
            </div>
          </div>
          {selectedSource.source.content ? (
            <div className="clause-source-content">
              <MarkdownMessage
                content={selectedSource.source.content}
                shouldHighlightBlock={(text) => highlightedBlocks.has(normalizeText(text))}
              />
            </div>
          ) : null}
        </div>
      ) : null}
    </Drawer>
  );
}
