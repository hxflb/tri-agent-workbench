function cleanProse(text: string) {
  return text
    .replace(/<\s*｜DSML｜\s*(calls|invoke|parameter)\b[^>]*>[\s\S]*?<\s*\/\s*｜DSML｜\s*\1\s*>/gi, '')
    .replace(/<\s*｜DSML｜\s*(?:calls|invoke|parameter)\b[^>]*>[\s\S]*$/i, '')
    .replace(/<\s*\/?\s*｜DSML｜[^>]*>/gi, '')
    .replace(/<\s*call\b[^>]*\/\s*>/gi, '')
    .replace(/<\s*call\b[^>]*>[\s\S]*?<\s*\/\s*call\s*>/gi, '')
    .replace(/<\s*call\b[^>]*>[\s\S]*$/i, '')
    .replace(/<\s*\/?\s*call\b[^>]*>/gi, '')
    .replace(/[ \t]+\n/g, '\n')
    .replace(/\n{3,}/g, '\n\n');
}

const fenceStart = /^(?: {0,3}>[ \t]?)*[ \t]*(`{3,}(?!`)[^`\r\n]*|~{3,}[^\r\n]*)\r?$/m;

export function hasCodeFence(text: string) { return fenceStart.test(text); }

export function visibleText(text: string) {
  let remaining = text.trim();
  let result = '';
  for (let opening = fenceStart.exec(remaining); opening; opening = fenceStart.exec(remaining)) {
    const fence = opening[1].match(/^(`+|~+)/)![0];
    const codeStart = opening.index;
    const bodyStart = codeStart + opening[0].length + 1;
    const body = remaining.slice(bodyStart);
    const closing = new RegExp(`^(?: {0,3}>[ \\t]?)*[ \\t]*${fence[0]}{${fence.length},}[ \\t]*\\r?$`, 'm').exec(body);
    result += cleanProse(remaining.slice(0, codeStart));
    if (!closing) return result.trimStart() + remaining.slice(codeStart) + text.slice(text.trimEnd().length);
    const end = bodyStart + closing.index + closing[0].length;
    result += remaining.slice(codeStart, end);
    remaining = remaining.slice(end);
  }
  return (result + cleanProse(remaining)).trim();
}
