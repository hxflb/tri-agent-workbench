import { createContext, useContext, useMemo, type ReactNode } from 'react';
import { common, createLowlight } from 'lowlight';
import { normalizeWebUrl, webLinks } from './webLinks';

export const OpenConversationUrl = createContext<((url: string) => void) | null>(null);

export function ConversationWebLink({url, children}: {url: string; children: ReactNode}) {
  const open = useContext(OpenConversationUrl);
  const href = normalizeWebUrl(url);
  if (!href) return <>{children}</>;
  return <a className="conversation-web-link" href={href} target="_blank" rel="noopener noreferrer"
    onClick={open ? event => { event.preventDefault(); open(href); } : undefined}>{children}</a>;
}

const highlighter = createLowlight(common);

type TokenNode = {type: 'text'; value: string} | {type: 'element'; properties: {className?: unknown}; children: TokenNode[]};

export function CodeLines({source, language}: {source: string; language: string}) {
  const lines = useMemo(() => {
    type Run = {text: string; classes: string};
    const rows: Run[][] = [[]];
    function append(text: string, classes: string) {
      text.split('\n').forEach((part, line) => {
        if (line) rows.push([]);
        if (part) rows[rows.length - 1].push({text: part, classes});
      });
    }
    function flatten(node: TokenNode, classes = '') {
      if (node.type === 'text') append(node.value, classes);
      else {
        const own = node.properties.className;
        const combined = Array.isArray(own) ? `${classes} ${own.join(' ')}` : classes;
        node.children.forEach(child => flatten(child, combined));
      }
    }
    try {
      if (source.length <= 50_000 && highlighter.registered(language)) {
        const tree = highlighter.highlight(language, source);
        (tree.children as TokenNode[]).forEach(node => flatten(node));
        return rows;
      }
    } catch {
      return source.split('\n').map(text => [{text, classes: ''}]);
    }
    return source.split('\n').map(text => [{text, classes: ''}]);
  }, [source, language]);

  return <>{lines.map((runs, line) => {
    const text = runs.map(run => run.text).join('');
    let runIndex = 0, offset = 0;
    function renderUntil(end: number) {
      const parts: ReactNode[] = [];
      while (offset < end) {
        const run = runs[runIndex];
        const count = Math.min(end - offset, run.text.length - inRun);
        parts.push(<span key={offset} className={run.classes}>{run.text.slice(inRun, inRun + count)}</span>);
        offset += count;
        inRun += count;
        if (inRun === run.text.length) { runIndex++; inRun = 0; }
      }
      return parts;
    }
    let inRun = 0;
    const content: ReactNode[] = [];
    for (const link of webLinks(text)) {
      content.push(...renderUntil(link.start), <ConversationWebLink key={`url-${link.start}`} url={link.url}>{renderUntil(link.end)}</ConversationWebLink>);
    }
    content.push(...renderUntil(text.length));
    return <span className="code-line" key={line}><span className="code-line-number" aria-hidden="true" /><span>{content}</span>{line < lines.length - 1 ? '\n' : ''}</span>;
  })}</>;
}
