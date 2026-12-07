const bareFile = /^(?:Dockerfile|Makefile|AGENTS\.md|(?:\.?[\p{L}\p{N}_-][\p{L}\p{N}_.-]*)\.(?:md|markdown|pdf|txt|log|json|jsonl|yaml|yml|toml|ini|csv|tsv|xml|html|css|scss|js|jsx|mjs|cjs|ts|tsx|py|ps1|bat|cmd|sh|c|cpp|h|hpp|cs|java|go|rs|sql|vue|svelte|png|jpe?g|gif|webp|svg|zip|docx|xlsx|pptx))$/iu;

export type LocalFileReference = {path: string; line?: number; column?: number};

const namedFile = /^(?:README|LICENSE|NOTICE|COPYING|CHANGELOG|Dockerfile(?:\.[\w-]+)?|Makefile|Gemfile|Rakefile|\.env(?:\.[\w-]+)?|\.gitignore|\.gitattributes|\.editorconfig|\.npmrc)$/i;
const filenameExtension = /[\p{L}\p{N}_.-]+\.[a-z][a-z\d]{0,11}$/iu;
const maxLocation = 2147483647;

export function parseFileReference(value: string, explicit = false): LocalFileReference | null {
  let path = value.trim();
  if (!path || /[\u0000-\u001f]/.test(path)) return null;
  const isFileUrl = /^file:\/\//i.test(path);
  const fragment = path.match(/#L([1-9]\d*)(?:C([1-9]\d*))?(?:-L[1-9]\d*(?:C[1-9]\d*)?)?$/i);
  if (fragment) path = path.slice(0, fragment.index);
  if (isFileUrl) {
    try {
      const uri = new URL(path);
      if (uri.protocol !== 'file:' || uri.search || uri.hash || !uri.pathname || /[\\/]$/.test(uri.pathname) ||
          /[\u0000-\u001f]/.test(decodeURIComponent(uri.pathname))) return null;
    } catch { return null; }
  } else {
    try { path = decodeURIComponent(path); } catch {}
    path = path.replace(/^\/(?=[a-z]:[\\/])/i, '');
  }
  const suffix = !isFileUrl && !fragment ? path.match(/:([1-9]\d*)(?::([1-9]\d*))?$/) : null;
  if (suffix) path = path.slice(0, suffix.index);
  const location = fragment || suffix;
  const line = location ? Number(location[1]) : undefined;
  const column = location?.[2] ? Number(location[2]) : undefined;
  if ((line && line > maxLocation) || (column && column > maxLocation)) return null;
  if (!isFileUrl) {
    if (/[<>"|?*#\u0000-\u001f]/.test(path) || /[\\/]$/.test(path) || path.startsWith('//') ||
        /^[\\/]{2}[?.][\\/]/.test(path) || path.replace(/^[a-z]:/i, '').includes(':')) return null;
    const basename = path.split(/[\\/]/).pop() ?? '';
    if (!basename || basename === '.' || basename === '..') return null;
    const windowsAbsolute = /^(?:[a-z]:[\\/]|\\\\[^\\]+\\[^\\]+\\)/i.test(path);
    if (!windowsAbsolute && !bareFile.test(basename) && !namedFile.test(basename) &&
        !((explicit || /[\\/]/.test(path)) && filenameExtension.test(basename)) &&
        !(explicit && /^(?:\.{1,2}[\\/]|~[\\/]|\/)/.test(path))) return null;
  }
  return {path, ...(line ? {line} : {}), ...(column ? {column} : {})};
}

export function fileReference(value: string) {
  return parseFileReference(value)?.path ?? '';
}

const references = /`[^`\r\n]+`|"[^"\r\n]+"|'[^'\r\n]+'|(?:https?|file):\/\/[^\s<>"'`]+|[\p{L}\p{N}_.~:@/\\%-]+(?:#L\d+(?:C\d+)?(?:-L\d+(?:C\d+)?)?)?/giu;

export function fileMentions(text: string) {
  return Array.from(text.matchAll(references)).flatMap(match => {
    let label = match[0];
    let start = match.index ?? 0;
    if (/^[`"']/.test(label)) { label = label.slice(1, -1); start++; }
    else label = label.replace(/[.,;!?]+$/, '');
    const target = parseFileReference(label);
    return target ? [{label, ...target, start, end: start + label.length}] : [];
  });
}
