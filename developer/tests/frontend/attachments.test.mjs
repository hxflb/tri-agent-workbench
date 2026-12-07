import test from 'node:test';
import assert from 'node:assert/strict';
import { clipboardAttachmentTransfer, hasFileTransfer, localAttachmentPaths, mergeAttachmentRefs } from '../../../frontend/src/attachments.ts';
import { fileMentions, fileReference, parseFileReference } from '../../../frontend/src/fileReferences.ts';

function transfer({ text = '', uri = '', files = [] } = {}) {
  return { getData: type => type === 'text/uri-list' ? uri : type === 'text/plain' ? text : '', files };
}

test('extracts quoted Windows paths and file URLs without reading file content', () => {
  const result = localAttachmentPaths(transfer({
    text: '"D:\\work notes\\需求.txt"\nD:\\work\\reference.bin',
    uri: '# local files\nfile:///D:/work%20notes/%E9%9C%80%E6%B1%82.txt',
  }));
  assert.deepEqual(result.paths, ['D:/work notes/需求.txt', 'D:\\work\\reference.bin']);
  assert.equal(result.fileCount, 0);
});

test('leaves plain-text paths available for normal paste', () => {
  for (const text of [String.raw`D:/Project/agent_projects/tri-agent-workbench`,
    '"D:\\work notes\\需求.txt"', 'D:\\work\\a.txt\nD:\\work\\b.txt', '/home/user/reference.txt',
    'file:///D:/work/a.txt', '请分析这个任务', 'https://example.com/file']) {
    assert.equal(clipboardAttachmentTransfer({ ...transfer({ text }), types: ['text/plain'] }), null);
    assert.equal(clipboardAttachmentTransfer({ ...transfer({ text }), types: [] }), null);
  }
  assert.equal(clipboardAttachmentTransfer({ ...transfer({ uri: 'file:///D:/work/a.txt' }), types: ['text/uri-list'] }), null);
});

test('recognizes file paste and keeps the native fallback for missing clipboard formats', () => {
  const path = 'D:\\references\\known.txt';
  const text = 'D:\\references\\not-a-file';
  assert.deepEqual(clipboardAttachmentTransfer({ ...transfer({ text, files: [{ path }] }), types: ['Files', 'text/plain'] }),
    { paths: [path], hasFiles: true });
  assert.deepEqual(clipboardAttachmentTransfer({ ...transfer({ text }), types: ['Files', 'text/plain'] }),
    { paths: [], hasFiles: true });
  assert.deepEqual(clipboardAttachmentTransfer({ ...transfer(), types: [] }), { paths: [], hasFiles: false });
});

test('uses a host-provided absolute File.path but never guesses from a file name', () => {
  const result = localAttachmentPaths(transfer({ files: [
    { name: 'known.txt', path: 'D:\\references\\known.txt' },
    { name: 'unavailable.txt' },
    { name: 'relative.txt', path: 'references\\relative.txt' },
  ] }));
  assert.deepEqual(result.paths, ['D:\\references\\known.txt']);
  assert.equal(result.fileCount, 3);
});

test('supports UNC and POSIX absolute references', () => {
  assert.deepEqual(localAttachmentPaths(transfer({ uri: 'file://server/share/a%20b.txt' })).paths,
    ['\\\\server\\share\\a b.txt']);
  assert.deepEqual(localAttachmentPaths(transfer({ text: '/home/user/reference.txt' })).paths,
    ['/home/user/reference.txt']);
});

test('recognizes clipboard file types and items even when the FileList is empty', () => {
  assert.equal(hasFileTransfer({...transfer(), types: ['Files']}), true);
  assert.equal(hasFileTransfer({...transfer(), items: [{kind: 'file'}]}), true);
  assert.equal(hasFileTransfer({...transfer(), types: ['text/plain'], items: [{kind: 'string'}]}), false);
});

test('merges repeated attachment batches by path without losing same-name files in other directories', () => {
  const original = {id: 'first', path: 'D:\\references\\需求.txt'};
  const duplicate = {id: 'second', path: 'd:/References/需求.txt'};
  const other = {id: 'third', path: 'D:\\another\\需求.txt'};
  const previous = mergeAttachmentRefs([], [original, duplicate]);
  assert.deepEqual(previous, [original]);
  assert.deepEqual(mergeAttachmentRefs(previous, [duplicate, other, other]), [original, other]);
  assert.equal(mergeAttachmentRefs(previous, [duplicate]), previous);
});

test('recognizes message paths, file URLs, quoted spaces and code references', () => {
  const text = '修改 `src/App.tsx:12:3` 和 "D:\\资料 目录\\需求.pdf"。另见 file:///D:/docs/a.md 与 README.md。';
  const files = fileMentions(text);
  assert.deepEqual(files.map(file => file.path), ['src/App.tsx', 'D:\\资料 目录\\需求.pdf', 'file:///D:/docs/a.md', 'README.md']);
  for (const file of files) assert.equal(text.slice(file.start, file.end), file.label);
  assert.equal(fileReference('/C:/Users/ExampleUser/my%20file.md#L12-L18'), 'C:/Users/ExampleUser/my file.md');
  assert.equal(fileReference('\\\\server\\share\\notes.txt'), '\\\\server\\share\\notes.txt');
});

test('does not reinterpret web links or script schemes as local files', () => {
  assert.deepEqual(fileMentions('https://example.com/src/a.ts 2026/12/07'), []);
  for (const value of ['javascript:alert(1)', 'mailto:a@example.com', '//example.org/index.md', 'http%3A%2F%2Fexample.org/a.md']) {
    assert.equal(fileReference(value), '');
  }
});

test('leaves slash-separated prose plain in messages, drafts, and inline code', () => {
  const fragment = '是否遇到登录/验证码/风控/错误';
  assert.deepEqual(fileMentions(`返回页面标题、最终网址、可见内容摘要、${fragment}，以及热搜排名与目标页面是否匹配。`), []);
  assert.deepEqual(fileMentions(`\`${fragment}\`、"通过/失败"、HTTP/HTTPS、2026/12/07`), []);
  assert.equal(parseFileReference(fragment, true), null);
});

test('preserves Harness file link locations, extensionless paths and percent-encoded names', () => {
  assert.deepEqual(parseFileReference('/C:/workspace/my%20file.ts#L12C4-L18', true), {path: 'C:/workspace/my file.ts', line: 12, column: 4});
  assert.deepEqual(parseFileReference('file:///D:/docs/guide.md#L21', true), {path: 'file:///D:/docs/guide.md', line: 21});
  assert.deepEqual(parseFileReference('./bin/launch', true), {path: './bin/launch'});
  assert.deepEqual(parseFileReference('relative%20file.ts', true), {path: 'relative file.ts'});
  assert.deepEqual(fileMentions('`src/App.tsx:12:3` `README.md:7` `config/.env`').map(({path, line, column}) => [path, line, column]),
    [['src/App.tsx', 12, 3], ['README.md', 7, undefined], ['config/.env', undefined, undefined]]);
  for (const value of ['file:///D:/docs/', 'file:///D:/docs/a.md?x=1', 'file://user@host/share/a.md', 'javascript:123', 'https://example.com/a.md#L12']) {
    assert.equal(parseFileReference(value, true), null);
  }
});
