import test from 'node:test';
import assert from 'node:assert/strict';
import { normalizeWebUrl, webLinks } from '../../../frontend/src/webLinks.ts';

test('stops at Chinese punctuation and keeps paths, fragments and queries', () => {
  const text = '访问 https://example.test/a_(b)?wd=北京时间#结果。也可打开www.example.test/help！';
  const links = webLinks(text);
  assert.deepEqual(links.map(({url}) => url), [new URL('https://example.test/a_(b)?wd=北京时间#结果').href, 'https://www.example.test/help']);
  assert.deepEqual(links.map(({start, end}) => text.slice(start, end)), links.map(({label}) => label));
});

test('excludes surrounding ASCII punctuation without truncating balanced parts', () => {
  assert.deepEqual(webLinks('(https://example.test/a_(b)?x=1&y=2), `https://[::1]:8080/docs`').map(({url}) => url),
    ['https://example.test/a_(b)?x=1&y=2', 'https://[::1]:8080/docs']);
});

test('normalization rejects unsafe schemes, credentials and malformed destinations', () => {
  for (const value of ['javascript:alert(1)', 'https://user@example.test', 'https:///example.test', 'https://example.test:0', 'https://example.test\\file']) {
    assert.equal(normalizeWebUrl(value), null, value);
  }
  assert.equal(normalizeWebUrl('https://example.test/file.'), 'https://example.test/file.');
});
