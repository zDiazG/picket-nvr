import ts from 'typescript';
import { describe, expect, it } from 'vitest';

/**
 * Visible English typed directly in JSX under src/pages and src/components. Such text must come
 * from the message catalogs (`t(key)`). It checks text children, string children in braces, and
 * every string attribute a reader or a screen reader sees (label, title, hint, aria-label...).
 */

/** Exact texts that stay as they are in every language: brand names, units and acronyms. */
const ALLOWED = new Set([
  'Picket', 'Picket NVR', 'ONVIF', 'PTZ', 'RTSP', 'HLS', 'MP4', 'WebM', 'JPEG', 'MSE', 'TLS', 'mTLS', 'UTC', 'IANA', 'URL',
  'JSON', 'CSV', 'ID', 'fps', 'px', 'ms', 'min', 's', 'h', 'KB', 'MB', 'GB', 'TB', 'Wi-Fi',
  // Unit and example values that a reader does not translate.
  '5m', 'x', 'Europe/Madrid',
]);

/** String attributes that carry no text: names, types, classes, roles, links, media and SVG keys. */
const TECHNICAL = new Set([
  'className', 'name', 'type', 'id', 'htmlFor', 'to', 'href', 'src', 'rel', 'target', 'role', 'key', 'value',
  'autoComplete', 'autoCapitalize', 'autoCorrect', 'autoFocus', 'autoPlay', 'inputMode', 'pattern', 'accept', 'tabIndex',
  'variant', 'tone', 'size', 'color', 'kind', 'icon', 'mode', 'method', 'action', 'encType', 'path', 'element', 'as',
  'viewBox', 'd', 'fill', 'stroke', 'xmlns', 'preserveAspectRatio', 'lang', 'dir', 'shape', 'preload', 'loading',
  'decoding', 'crossOrigin', 'referrerPolicy', 'poster', 'controlsList', 'sandbox', 'allow', 'fetchPriority', 'srcSet',
  'sizes', 'draggable', 'spellCheck', 'enterKeyHint', 'align', 'fit', 'strokeLinecap', 'strokeLinejoin', 'strokeWidth',
  'strokeDasharray', 'fillRule', 'clipRule', 'opacity', 'transform', 'points', 'x', 'y', 'cx', 'cy', 'r', 'rx', 'ry',
  'x1', 'x2', 'y1', 'y2', 'offset', 'stopColor', 'stopOpacity', 'fontSize', 'fontWeight', 'textAnchor',
  'dominantBaseline', 'gradientUnits', 'pathLength', 'vectorEffect',
  'aria-live', 'aria-atomic', 'aria-controls', 'aria-describedby', 'aria-labelledby', 'aria-haspopup', 'aria-expanded',
  'aria-selected', 'aria-checked', 'aria-pressed', 'aria-current', 'aria-hidden', 'aria-invalid', 'aria-modal',
  'aria-orientation', 'aria-valuemin', 'aria-valuemax', 'aria-valuenow', 'aria-busy', 'aria-sort', 'aria-owns',
  'aria-rowindex', 'aria-colindex', 'aria-setsize', 'aria-posinset', 'aria-level', 'aria-multiselectable',
]);

const isTechnical = (name: string) => TECHNICAL.has(name) || name.startsWith('data-');

/** The string texts an expression can show: literals, template text, and both branches of ?: and &&, ||, ??. */
function shownTexts(e: ts.Expression | undefined, out: string[] = []): string[] {
  if (!e) return out;
  if (ts.isStringLiteral(e) || ts.isNoSubstitutionTemplateLiteral(e)) out.push(e.text);
  else if (ts.isTemplateExpression(e)) out.push([e.head.text, ...e.templateSpans.map((s) => s.literal.text)].join(' '));
  else if (ts.isConditionalExpression(e)) {
    shownTexts(e.whenTrue, out);
    shownTexts(e.whenFalse, out);
  } else if (ts.isBinaryExpression(e) && [ts.SyntaxKind.AmpersandAmpersandToken, ts.SyntaxKind.BarBarToken, ts.SyntaxKind.QuestionQuestionToken].includes(e.operatorToken.kind)) {
    shownTexts(e.left, out);
    shownTexts(e.right, out);
  } else if (ts.isParenthesizedExpression(e)) shownTexts(e.expression, out);
  return out;
}

export interface Untranslated {
  line: number;
  text: string;
}

/** Every visible English text in the JSX of one TSX source. */
export function untranslatedText(fileName: string, source: string): Untranslated[] {
  const file = ts.createSourceFile(fileName, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX);
  const found: Untranslated[] = [];
  const report = (node: ts.Node, raw: string) => {
    // Character references such as &lsaquo; are symbols, not words: they are removed before the check.
    const text = raw.replace(/&[#\w]+;/g, ' ').replace(/\s+/g, ' ').trim();
    if (!text || !/\p{L}/u.test(text) || ALLOWED.has(text)) return;
    found.push({ line: file.getLineAndCharacterOfPosition(node.getStart(file)).line + 1, text });
  };
  const visit = (node: ts.Node): void => {
    if (ts.isJsxText(node)) report(node, node.text);
    if (ts.isJsxExpression(node) && (ts.isJsxElement(node.parent) || ts.isJsxFragment(node.parent))) {
      for (const text of shownTexts(node.expression)) report(node, text);
    }
    if (ts.isJsxAttribute(node) && ts.isIdentifier(node.name) && !isTechnical(node.name.text) && node.initializer) {
      const value = node.initializer;
      if (ts.isStringLiteral(value)) report(value, value.text);
      else if (ts.isJsxExpression(value)) for (const text of shownTexts(value.expression)) report(value, text);
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
  return found;
}

// Vitest runs from the web package root.
// Every page and component source, read by Vite as text (test files excluded).
const SOURCES = import.meta.glob<string>(['../pages/**/*.tsx', '../components/**/*.tsx', '!../**/*.test.tsx'], {
  query: '?raw',
  import: 'default',
  eager: true,
});

describe('visible text in pages and components', () => {
  it('flags English text typed in JSX: children, braces, and label, title or hint attributes', () => {
    const sample = `export const A = () => (
  <p title="Planted title" className="x" aria-label={busy ? 'Please wait' : 'Save camera'}>
    Planted English {n} <span>{'Quoted'}</span>
  </p>
);`;
    expect(untranslatedText('Sample.tsx', sample).map((f) => f.text)).toEqual([
      'Planted title', 'Please wait', 'Save camera', 'Planted English', 'Quoted',
    ]);
  });

  it('allows brand names, units, punctuation and technical attributes', () => {
    const sample = `export const B = () => (
  <svg viewBox="0 0 24 24" stroke="currentColor"><circle cx="12" r="3" /></svg>
  <span data-kind="x" className="text-xs">{t('a.key')}</span><span>5m</span><span>ONVIF</span><span>{s}x</span>
);`;
    expect(untranslatedText('Sample.tsx', sample)).toEqual([]);
  });

  it('finds no visible English text in the pages and components', () => {
    const files = Object.entries(SOURCES);
    expect(files.length).toBeGreaterThan(20);
    const offenders = files.flatMap(([file, source]) =>
      untranslatedText(file, source).map((f) => `${file}:${f.line} "${f.text}"`),
    );
    expect(offenders).toEqual([]);
  });
});
