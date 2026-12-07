import test from 'node:test';
import assert from 'node:assert/strict';
import { hasCodeFence, visibleText } from '../../../frontend/src/visibleText.ts';

test('removes complete generic calls while preserving surrounding prose', () => {
  assert.equal(
    visibleText('前文\n<call><name>Read</name><parameter>file.txt</parameter></call>\n后文'),
    '前文\n\n后文',
  );
});

test('removes unclosed generic calls and DSML fragments', () => {
  assert.equal(visibleText('可见正文\n<call><name>Bash</name><command>dir'), '可见正文');
  assert.equal(visibleText('可见正文\n<｜DSML｜ invoke name="Read">'), '可见正文');
});

test('keeps ordinary text and angle-bracket examples', () => {
  assert.equal(visibleText('请比较 1 < 2，并保留 <example> 标签。'), '请比较 1 < 2，并保留 <example> 标签。');
});

test('preserves literal code and whitespace inside multiple fences, but not pseudo calls in prose', () => {
  const markup = '```xml\n  <call>literal</call>  \n\n\n</example>\n```';
  const markdown = '~~~~md\n~~~\n<｜DSML｜call>\n~~~~';
  assert.equal(visibleText(`示例\n${markup}\n${markdown}\n<call>tool</call>\n结束`), `示例\n${markup}\n${markdown}\n\n结束`);
  assert.equal(hasCodeFence(markup), true);
  assert.equal(hasCodeFence('这是行内的 `code`。'), false);
});

test('preserves the end of an open fence while the message is streaming', () => {
  const input = '结果：\n```python\n  print("hello")  \n\n';
  assert.equal(visibleText(input), input);
});
