export type LocalAttachmentData = {
  getData(type: string): string;
  files?: ArrayLike<object>;
  types?: ArrayLike<string>;
  items?: ArrayLike<{kind: string}>;
};

function pathKey(path: string) {
  return /^(?:[a-zA-Z]:[\\/]|\\\\)/.test(path) ? path.replace(/\//g, '\\').toLowerCase() : path;
}

export function mergeAttachmentRefs<File extends {path: string}>(existing: File[], incoming: File[]) {
  const seen = new Set(existing.map(file => pathKey(file.path)));
  const unique = incoming.filter(file => {
    const key = pathKey(file.path);
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
  return unique.length ? [...existing, ...unique] : existing;
}

export function hasFileTransfer(data: LocalAttachmentData) {
  return !!data.files?.length || Array.from(data.types ?? []).includes('Files') ||
    Array.from(data.items ?? []).some(item => item.kind === 'file');
}

function absolutePath(value: string) {
  return /^(?:[a-zA-Z]:[\\/]|\\\\|\/)/.test(value);
}

function unquote(value: string) {
  const trimmed = value.trim();
  return trimmed.length >= 2 && ((trimmed.startsWith('"') && trimmed.endsWith('"')) ||
    (trimmed.startsWith("'") && trimmed.endsWith("'"))) ? trimmed.slice(1, -1) : trimmed;
}

function fileUrlPath(value: string) {
  if (!/^file:\/\//i.test(value)) return '';
  try {
    const url = new URL(value);
    const pathname = decodeURIComponent(url.pathname);
    if (url.host && url.host.toLowerCase() !== 'localhost') {
      return `\\\\${url.host}${pathname.replace(/\//g, '\\')}`;
    }
    return /^\/[a-zA-Z]:\//.test(pathname) ? pathname.slice(1) : pathname;
  } catch {
    return '';
  }
}

function textPaths(text: string, uriList = false) {
  const lines = text.split(/\r?\n/).map(line => line.trim()).filter(line => line && (!uriList || !line.startsWith('#')));
  if (!lines.length) return [];
  const paths = lines.map(line => {
    const value = unquote(line);
    return fileUrlPath(value) || (absolutePath(value) ? value : '');
  });
  return paths.every(Boolean) ? paths : [];
}

export function localAttachmentPaths(data: LocalAttachmentData, source: 'drop' | 'paste' = 'drop') {
  const paths: string[] = [];
  const files = data.files ? Array.from(data.files) : [];
  for (const file of files) {
    const path = (file as { path?: unknown }).path;
    if (typeof path === 'string' && absolutePath(path.trim())) paths.push(path.trim());
  }
  if (source === 'drop') {
    paths.push(...textPaths(data.getData('text/uri-list'), true), ...textPaths(data.getData('text/plain')));
  }
  const seen = new Set<string>();
  return {
    paths: paths.filter(path => {
      const key = pathKey(path);
      if (seen.has(key)) return false;
      seen.add(key);
      return true;
    }),
    fileCount: files.length,
  };
}

export function clipboardAttachmentTransfer(data: LocalAttachmentData) {
  const hasFiles = hasFileTransfer(data);
  if (!hasFiles && (data.types?.length || data.getData('text/plain') || data.getData('text/uri-list'))) return null;
  return { paths: localAttachmentPaths(data, 'paste').paths, hasFiles };
}
