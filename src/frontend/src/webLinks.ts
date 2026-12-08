const webPrefix = /^https?:\/\//i;
const barePrefix = /^www\./i;

export function normalizeWebUrl(value: string) {
  const input = barePrefix.test(value) ? `https://${value}` : value;
  if (!webPrefix.test(input) || /[\s\\\x00-\x1f\x7f]/.test(input) || input.length > 4096 ||
      !/^[^:]+:\/\/[^/?#]+/.test(input) || /^[^:]+:\/\/[^/?#]*@/.test(input)) return null;
  try {
    const url = new URL(input);
    return url.hostname && !url.username && !url.password && url.port !== '0' && url.href.length <= 4096 ? url.href : null;
  } catch { return null; }
}

export function webLinks(text: string) {
  return Array.from(text.matchAll(/(?<![a-z0-9_.@/-])www\.[^\s<>"'`\\，。；：！？、（）【】《》「」『』]+|https?:\/\/[^\s<>"'`\\，。；：！？、（）【】《》「」『』]+/gi)).flatMap(match => {
    let label = match[0];
    while (/[.,;:!?]$/.test(label) ||
      ['()', '[]', '{}'].some(pair => label.endsWith(pair[1]) && label.split(pair[1]).length > label.split(pair[0]).length)) {
      label = label.slice(0, -1);
    }
    const url = normalizeWebUrl(label);
    return url ? [{url, label, start: match.index, end: match.index + label.length}] : [];
  });
}
