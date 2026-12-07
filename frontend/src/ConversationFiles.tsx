import {createContext, useContext, useEffect, useLayoutEffect, useRef, useState, type ReactNode} from 'react';
import { normalizeWebUrl, webLinks } from './webLinks';
import {createPortal} from 'react-dom';
import {fileMentions, parseFileReference, type LocalFileReference} from './fileReferences';

type FileTarget = LocalFileReference | {attachment_id: string};
type FileAction = (target: FileTarget, action: 'open' | 'reveal') => void;
export const ConversationFileAction = createContext<FileAction | null>(null);
export const ConversationFileCheck = createContext<((path: string) => Promise<boolean>) | null>(null);

export function batchConversationFileChecks(check: (paths: string[]) => Promise<string[]>) {
  const pending = new Map<string, Array<(available: boolean) => void>>();
  return (path: string) => new Promise<boolean>(resolve => {
    if (pending.size === 0) window.setTimeout(() => {
      const batch = Array.from(pending);
      pending.clear();
      for (let offset = 0; offset < batch.length; offset += 64) {
        const chunk = batch.slice(offset, offset + 64);
        const finish = (available: string[]) => {
          const confirmed = new Set(available);
          for (const [name, listeners] of chunk) for (const listener of listeners) listener(confirmed.has(name));
        };
        void check(chunk.map(([name]) => name)).then(finish, () => finish([]));
      }
    }, 80);
    const listeners = pending.get(path) ?? [];
    listeners.push(resolve);
    pending.set(path, listeners);
  });
}

export function FileMention({target, children, omitMissing = false}: {target: LocalFileReference; children: ReactNode; omitMissing?: boolean}) {
  const check = useContext(ConversationFileCheck);
  const path = target.path;
  const [confirmed, setConfirmed] = useState<{check: typeof check; path: string} | null>(null);
  useEffect(() => {
    if (!check) return;
    let active = true;
    void check(path).then(available => {
      if (active) setConfirmed(available ? {check, path} : null);
    });
    return () => { active = false; };
  }, [check, path]);
  return confirmed?.check === check && confirmed?.path === path
    ? <FileLink target={target}>{children}</FileLink> : omitMissing ? null : <>{children}</>;
}

export function FileLink({target, children, className = ''}: {target: FileTarget; children: ReactNode; className?: string}) {
  const action = useContext(ConversationFileAction);
  const [anchor, setAnchor] = useState<{x: number; y: number} | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menu = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const item = menu.current;
    if (!anchor || !item) return;
    item.style.left = `${Math.max(6, Math.min(anchor.x, window.innerWidth - item.offsetWidth - 6))}px`;
    item.style.top = `${Math.max(6, Math.min(anchor.y, window.innerHeight - item.offsetHeight - 6))}px`;
    item.focus({preventScroll: true});
    const close = () => setAnchor(null);
    const dismiss = (event: PointerEvent) => { if (!item.contains(event.target as Node)) close(); };
    document.addEventListener('pointerdown', dismiss, true);
    document.addEventListener('scroll', close, true);
    window.addEventListener('blur', close);
    window.addEventListener('resize', close);
    return () => {
      document.removeEventListener('pointerdown', dismiss, true);
      document.removeEventListener('scroll', close, true);
      window.removeEventListener('blur', close);
      window.removeEventListener('resize', close);
    };
  }, [anchor]);
  if (!action) return <span className={className}>{children}</span>;
  const close = () => { setAnchor(null); trigger.current?.focus({preventScroll: true}); };
  return <><button ref={trigger} type="button" className={`conversation-file ${className}`} aria-haspopup="menu" aria-expanded={!!anchor}
    title={'path' in target ? `${target.path}${target.line ? `:${target.line}${target.column ? `:${target.column}` : ''}` : ''}` : '在右栏打开附件'} onClick={() => action(target, 'open')}
    onContextMenu={event => {
      event.preventDefault(); event.stopPropagation();
      const rect = event.currentTarget.getBoundingClientRect();
      setAnchor({x: event.clientX || rect.left, y: event.clientY || rect.bottom});
    }} onKeyDown={event => {
      if (event.key !== 'ContextMenu' && !(event.shiftKey && event.key === 'F10')) return;
      event.preventDefault();
      const rect = event.currentTarget.getBoundingClientRect();
      setAnchor({x: rect.left, y: rect.bottom});
    }}>{children}</button>
    {anchor && createPortal(<div role="menu" aria-label="文件操作"><button type="button" role="menuitem" ref={menu}
      className="file-context-menu" onContextMenu={event => event.preventDefault()}
      onKeyDown={event => { if (event.key === 'Escape' || event.key === 'Tab') { event.preventDefault(); close(); } }}
      onClick={() => { close(); action(target, 'reveal'); }}>在文件资源管理器中显示</button></div>, document.body)}</>;
}

export function FileText({text}: {text: string}) {
  let offset = 0;
  return <>{fileMentions(text).map(({label, start, end, ...target}) => {
    const prefix = text.slice(offset, start);
    offset = end;
    return <span key={start}>{prefix}<FileMention target={target}>{label}</FileMention></span>;
  })}{text.slice(offset)}</>;
}

type MarkdownNode = {type: string; tagName?: string; properties?: Record<string, unknown>; value?: string; children?: MarkdownNode[];
  position?: {start: {offset?: number}}};

export function linkMarkdownFiles() {
  const anchor = (label: string, href = label, children: MarkdownNode[] = [{type: 'text', value: label}]): MarkdownNode =>
    ({type: 'element', tagName: 'a', properties: {href}, children});
  function linkText(value: string, includeFiles: boolean) {
    const links = webLinks(value);
    const mentions = includeFiles ? fileMentions(value).filter(file => !links.some(link => file.start < link.end && link.start < file.end)) : [];
    const parts: MarkdownNode[] = [];
    let offset = 0;
    for (const link of [...links, ...mentions].sort((first, second) => first.start - second.start)) {
      parts.push({type: 'text', value: value.slice(offset, link.start)}, anchor(link.label, 'url' in link ? link.url : link.label));
      offset = link.end;
    }
    return parts.length ? [...parts, {type: 'text', value: value.slice(offset)}] : [{type: 'text', value}];
  }
  const visit = (node: MarkdownNode, source: string) => {
    if (node.tagName === 'a' || node.tagName === 'pre') return;
    node.children = node.children?.flatMap(child => {
      if (child.tagName === 'a') {
        const value = child.children?.length === 1 ? child.children[0].value : undefined;
        const href = child.properties?.href;
        const start = child.position?.start.offset;
        const explicit = start !== undefined && ['[', '<'].includes(source[start]);
        const normalized = typeof href === 'string' ? normalizeWebUrl(href) : null;
        if (!explicit && normalized && value && (normalized === normalizeWebUrl(value) || normalized === normalizeWebUrl(`http://${value}`))) {
          return linkText(value, false);
        }
        return [child];
      }
      if (child.tagName === 'code') {
        const value = child.children?.[0]?.value;
        if (value && webLinks(value).length) return [{...child, children: linkText(value, false)}];
        return value && parseFileReference(value) ? [anchor(value, value, [child])] : [child];
      }
      const value = child.value;
      if (child.type !== 'text' || !value) { visit(child, source); return [child]; }
      return linkText(value, true);
    });
  };
  return (tree: MarkdownNode, file: {value: unknown}) => visit(tree, String(file.value));
}
