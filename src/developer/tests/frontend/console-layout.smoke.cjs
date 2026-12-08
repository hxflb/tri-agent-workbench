const assert = require('node:assert/strict');
const path = require('node:path');
const { chromium } = require('../../../browser-runtime/node_modules/playwright');

const account = { id: 'demo', harness_id: 'codex_cli', label: '布局测试' };
const session = { id: 'demo-session', task: '检查布局', workspace: 'C:/demo', topology: 'solo', state: 'DONE' };
const usage = { calls: 12, input_tokens: 5000, output_tokens: 2000, cached_tokens: null, total_tokens: 7000 };
const fixtures = {
  '/api/sessions': [session], '/api/sessions/archived': [session],
  '/api/settings': { accounts: [account], default_workspace: 'C:/demo' },
  ['/api/local-logins/' + account.harness_id]: { logged_in: true, installed: true, source: 'native' }, '/api/models': { models: [] },
  '/api/maintenance': { harnesses: [
    { id: 'codex_cli', version: 'demo', managed: true, registered: true, binary: `C:/tools/${'long-installation-path-'.repeat(5)}/codex.exe` },
    { id: 'qoder', version: 'demo', managed: false }, { id: 'dsh', version: 'demo' }, { id: 'openai_compat' },
  ] },
  '/api/settings/handoff-prompts': { roles: { Top: [
    { id: 'solo', path: ['独立处理', '单 Agent'], category: 'user', label: '单 Agent · 独立处理', text: '场景示例 {task}', variables: ['task'], variable_descriptions: { task: '当前任务正文。' }, read_only: false },
    { id: 'output:json_dispatch', path: ['多 Agent 编排', '分派与接收'], category: 'system', label: 'JSON 分派', text: '固定输出结构', variables: [], read_only: true },
    { id: 'attachment_item', path: ['附件与工具', '附件引用'], category: 'system', label: '附件 · 引用条目', text: '文件：{path}', variables: ['path'], variable_descriptions: { path: '附件的本地文件路径。' }, read_only: false },
  ], Mid: [], Low: [] } },
};

async function checkStreamingTurn(browser, deepSeek = false) {
  const page = await browser.newPage({ timezoneId: 'Asia/Shanghai' });
  const origin = 'http://workbench.test';
  const createdAt = deepSeek ? '2026-12-07T16:05:00Z' : '2026-12-07T12:00:00Z';
  const turnId = 'streaming-turn';
  const imageData = 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jf2sAAAAASUVORK5CYII=';
  const attachedImage = { id: 'sample-image', name: '截图.png', media_type: 'image/png', size: 68 };
  const event = (seq, kind, payload) => ({ seq, kind, payload: { turn_id: turnId, ...payload }, slot: 'Top', created_at: createdAt });
  const detail = { ...session, topology: '2-agent', high_order_mode: 'hierarchical_gate', level: 'L1', created_at: createdAt, active: true, orchestrating: true, pending: [], usage: [], attachments: [],
    slot_models: { Top: { harness: deepSeek ? 'dsh' : 'qoder', model: deepSeek ? 'deepseek-demo' : 'claude-demo', provider: '', routeKind: 'native' } },
    events: [event(1, 'turn_lifecycle', { phase: 'started' }), deepSeek
      ? event(2, 'thought', { text: '推理\n'.repeat(40), delta: true }) : event(2, 'progress', { text: '正在检查项目' })] };
  if (!deepSeek) detail.attachments.push(attachedImage);
  try {
    await page.clock.setFixedTime(new Date('2026-12-08T00:15:00Z'));
    let connect;
    const connected = new Promise(resolve => { connect = resolve; });
    await page.routeWebSocket(url => url.pathname === `/ws/${session.id}`, connect);
    await page.route('**/*', route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === `/api/sessions/${session.id}`) return route.fulfill({ json: detail });
      if (pathname === `/api/sessions/${session.id}/attachments/${attachedImage.id}/image`) {
        assert.equal(route.request().headers().authorization, 'Bearer layout-test');
        return route.fulfill({ contentType: 'image/png', body: Buffer.from(imageData, 'base64') });
      }
      if (pathname === `/api/sessions/${session.id}/run-settings`) {
        assert.equal(route.request().method(), 'PATCH');
        Object.assign(detail, route.request().postDataJSON());
        return route.fulfill({ json: { ok: true } });
      }
      if (pathname === '/api/panel/conversation-file/check') {
        const { paths } = route.request().postDataJSON();
        return route.fulfill({ json: { available: paths.filter(name => name === 'README.md') } });
      }
      if (pathname.startsWith('/api/')) return route.fulfill({ json: fixtures[pathname] ?? { logged_in: false } });
      return route.fulfill({ path: path.join(__dirname, '../../../frontend/dist', pathname === '/' ? 'index.html' : pathname) });
    });
    await page.goto(`${origin}/?token=layout-test`);
    await page.locator('.session-item').getByText(session.task).click();
    const socket = await connected;
    const turn = page.locator('.agent-turn');
    const first = turn.getByText('正在检查项目', { exact: true });
    const second = turn.getByText('已检查项目结构', { exact: true });
    const send = (seq, kind, payload) => socket.send(JSON.stringify({ ...event(seq, kind, payload), type: 'event', session_id: session.id }));
    if (deepSeek) {
      await turn.getByText('正在思考', { exact: true }).click();
      const thought = turn.locator('.deepseek-thought-output');
      const waitForBottom = () => page.waitForFunction(() => {
        const panel = document.querySelector('.deepseek-thought-output');
        return panel.clientHeight > 0 && panel.scrollHeight - panel.clientHeight - panel.scrollTop <= 1;
      });
      await waitForBottom();
      assert.ok(await thought.evaluate(panel => panel.offsetHeight <= 180 && panel.scrollHeight > panel.clientHeight));
      await thought.press('Control+Home');
      await page.waitForFunction(() => document.querySelector('.deepseek-thought-output').scrollTop === 0);
      await thought.evaluate(panel => panel.dispatchEvent(new Event('scroll')));
      send(3, 'thought', { text: '追加推理\n', delta: true });
      await page.waitForFunction(() => document.querySelector('.deepseek-thought-output').textContent.includes('追加推理'));
      assert.equal(await thought.evaluate(panel => panel.scrollTop), 0);
      await thought.press('Control+End');
      await waitForBottom();
      await thought.evaluate(panel => panel.dispatchEvent(new Event('scroll')));
      send(4, 'thought', { text: '后续推理\n'.repeat(6), delta: true });
      await page.waitForFunction(() => document.querySelector('.deepseek-thought-output').textContent.includes('后续推理'));
      await waitForBottom();
      await page.setViewportSize({ width: 390, height: 800 });
      const toolName = 'very_long_tool_name_'.repeat(12);
      const animation = locator => locator.evaluate(node => getComputedStyle(node).animationName);
      send(5, 'tool_call', { type: 'mcpToolCall', tool: toolName, callId: 'tool', phase: 'item.started' });
      const toolGroup = turn.locator('.activity-icon-tool');
      const toolRow = turn.locator('.activity-group-details > details > summary');
      await turn.getByText('正在调用工具 · 1 次', { exact: true }).click();
      await toolRow.waitFor();
      const toolIcon = toolRow.locator('.activity-state-icon');
      assert.equal(await animation(toolGroup.locator('.activity-icon-motion')), 'activity-tool-pulse');
      assert.equal(await animation(toolIcon.locator('.activity-icon-motion')), 'activity-spin');
      assert.ok(await toolRow.locator('.activity-status-label').evaluate(node => {
        const style = getComputedStyle(node);
        return style.whiteSpace === 'nowrap' && style.textOverflow === 'ellipsis' && node.scrollWidth > node.clientWidth;
      }));
      send(6, 'tool_call', { type: 'tool_result', callId: 'tool', phase: 'item.completed', status: 'failed', error: '工具失败' });
      await toolRow.getByText(/调用失败/).waitFor();
      assert.equal(await toolIcon.getAttribute('data-state'), 'failed');
      assert.equal(await toolGroup.getAttribute('data-state'), 'completed');
      assert.equal(await animation(toolGroup.locator('.activity-icon-motion')), 'none');
      send(7, 'tool_call', { type: 'commandExecution', command: 'test command', callId: 'command', phase: 'item.started' });
      const commandGroup = turn.locator('.activity-icon-command');
      await turn.getByText('正在执行 1 个命令', { exact: true }).click();
      assert.equal(await animation(commandGroup.locator('.activity-icon-motion')), 'activity-command-blink');
      send(8, 'tool_call', { type: 'tool_result', callId: 'command', phase: 'item.completed', exit_code: 0 });
      await turn.getByText(/已执行命令（退出码 0）/).waitFor();
      assert.equal(await animation(commandGroup.locator('.activity-icon-motion')), 'none');
      await page.mouse.move(0, 0);
      const textColor = locator => locator.evaluate(node => getComputedStyle(node).color);
      const commandRow = toolRow.filter({ hasText: /已执行命令/ });
      assert.equal(await textColor(toolRow.filter({ hasText: /调用失败/ }).locator('.activity-status-label')), 'rgb(120, 130, 138)');
      assert.equal(await textColor(commandRow.locator('.activity-status-label')), 'rgb(120, 130, 138)');
      assert.equal(await textColor(toolRow.filter({ hasText: /调用失败/ }).locator('.activity-state-icon')), 'rgb(177, 75, 75)');
      assert.equal(await textColor(commandRow.locator('.activity-state-icon')), 'rgb(40, 122, 85)');
      send(9, 'message', { text: '正文开头', delta: true });
      await turn.getByText('正文开头', { exact: true }).waitFor();
      assert.equal(await turn.getAttribute('data-completed'), 'false');
      send(10, 'message', { text: '和后续内容', delta: true });
      await turn.getByText('正文开头和后续内容', { exact: true }).waitFor();
      send(11, 'message', { text: '正文开头和后续内容' });
      await page.locator('.agent-turn[data-completed="true"]').waitFor();
      assert.equal(await turn.locator('.agent-final p').innerText(), '正文开头和后续内容');
      assert.equal(await turn.locator('.event-timestamp').innerText(), '00:05');
      const timer = turn.getByRole('button', { name: /推理用时/ });
      const activity = turn.locator('.reasoning-activity');
      await timer.click();
      await page.mouse.move(0, 0);
      const summary = activity.locator('summary').filter({ hasText: '思考已结束' });
      const status = summary.locator('.activity-status');
      const color = () => status.evaluate(node => getComputedStyle(node).color);
      const lineWidth = locator => locator.evaluate(node => getComputedStyle(node).borderInlineStartWidth);
      assert.equal(await lineWidth(activity), '1px');
      assert.equal(await color(), 'rgb(120, 130, 138)');
      await summary.hover();
      assert.equal(await color(), 'rgb(0, 0, 0)');
      await summary.click();
      assert.ok(await thought.isVisible());
      assert.equal(await lineWidth(thought), '1px');
      await timer.click();
      assert.ok(!await activity.isVisible());
      console.log('PASS: DeepSeek follows thought output and streams the answer before commit');
      return;
    }
    await first.waitFor({ state: 'visible' });
    const attachmentImage = page.getByRole('img', { name: '截图.png', exact: true });
    await attachmentImage.waitFor();
    assert.equal(await attachmentImage.evaluate(node => getComputedStyle(node).maxHeight), '80px');
    const runButton = page.getByRole('button', { name: '运行设置', exact: true });
    assert.equal(await runButton.count(), 0);
    const approvalMode = page.getByRole('combobox', { name: '门禁审批', exact: true });
    await approvalMode.getByText('手动审批', { exact: true }).waitFor();
    await approvalMode.click();
    const approvalOptions = page.getByRole('listbox');
    assert.equal(await approvalOptions.getByRole('option').count(), 2);
    assert.ok(await approvalOptions.getByRole('option', { name: '手动审批', exact: true }).isVisible());
    await approvalOptions.getByRole('option', { name: '自动通过', exact: true }).click();
    await approvalMode.getByText('自动通过', { exact: true }).waitFor();
    assert.equal(detail.plan_approval_mode, 'auto');
    send(3, 'progress', { text: '已检查项目结构' });
    send(4, 'message', { text: '正在生成结果', delta: true });
    await turn.getByText('正在生成结果', { exact: true }).waitFor();
    assert.ok(await first.isVisible() && await second.isVisible(), 'reply deltas must not collapse progress');
    send(5, 'message', { text: `最终结果\n\n排除 \`.runtime/\`、\`developer/artifacts/\`、\`missing.md\` 和 [不可用路径](./ghost.md)。参考 \`README.md:2\`。\n\n![回复插图](data:image/png;base64,${imageData})` });
    await turn.getByText('最终结果', { exact: true }).waitFor();
    assert.equal(await turn.locator('.event-timestamp').innerText(), '2026年12月7日 20:00');
    const final = turn.locator('.agent-final');
    const inlineImage = final.getByRole('img', { name: '回复插图' });
    await inlineImage.waitFor();
    assert.equal(await inlineImage.evaluate(node => getComputedStyle(node).maxHeight), '160px');
    await final.getByRole('button', { name: 'README.md:2' }).waitFor();
    assert.deepEqual(await final.locator('.conversation-file').allTextContents(), ['README.md:2']);
    assert.deepEqual(await final.locator('code').allTextContents(), ['.runtime/', 'developer/artifacts/', 'missing.md', 'README.md:2']);
    assert.match(await final.innerText(), /不可用路径/);
    assert.equal(await turn.getAttribute('data-completed'), 'true');
    assert.ok(!await first.isVisible() && !await second.isVisible(), 'final reply must collapse all progress');
    await turn.getByRole('button', { name: /推理用时/ }).click();
    await first.waitFor({ state: 'visible' });
    await second.waitFor({ state: 'visible' });
    detail.active = false;
    socket.send(JSON.stringify({ type: 'finished' }));
    await runButton.waitFor();
    const difficulty = page.getByRole('combobox', { name: '任务难度' });
    assert.ok(await difficulty.isEnabled());
    assert.ok((await runButton.boundingBox()).x >= (await difficulty.boundingBox()).x + (await difficulty.boundingBox()).width);
    await difficulty.click();
    assert.equal(await page.getByRole('option').count(), 2);
    assert.ok(await page.getByRole('option', { name: '简单', exact: true }).isVisible());
    await page.getByRole('option', { name: '困难', exact: true }).click();
    await difficulty.getByText('困难', { exact: true }).waitFor();
    assert.equal(detail.level, 'L3');
    await runButton.click();
    const runDialog = page.getByRole('dialog', { name: '运行设置' });
    await runDialog.getByRole('combobox', { name: '方案审批模式' }).getByText('自动通过', { exact: true }).waitFor();
    await runDialog.getByRole('combobox', { name: '协作拓扑' }).click();
    await page.getByRole('option', { name: /1-Agent/ }).click();
    await runDialog.getByRole('button', { name: '取消' }).click();
    assert.equal(detail.topology, '2-agent');
    await runButton.click();
    await runDialog.getByRole('combobox', { name: '协作拓扑' }).click();
    await page.getByRole('option', { name: /1-Agent/ }).click();
    await runDialog.getByRole('button', { name: '确定' }).click();
    await runDialog.waitFor({ state: 'hidden' });
    assert.equal(detail.topology, '1-agent');
    const votes = [['propose', '提出方案', 'pending'], ['agree', '支持方案', 'approved'],
      ['disagree', '不支持方案', 'changes_requested'], ['invalid', '未计票', 'pending']];
    for (const [index, [vote, label, tone]] of votes.entries()) {
      const voteTurn = `roundtable-${vote}`;
      send(index + 6, 'message', { turn_id: voteTurn, text: `模拟发言：${vote}`, roundtable_vote: vote });
      const message = page.locator(`.agent-turn[data-turn-id="${voteTurn}"]`);
      await message.locator(`.handoff-verdict.${tone}`).getByText(label, { exact: true }).waitFor();
      assert.match(await message.locator('.agent-final').innerText(), /模拟发言/);
    }
    assert.equal(await page.locator(`.agent-turn[data-turn-id="${turnId}"] .handoff-verdict`).count(), 0);
    console.log('PASS: run settings reopen after completion and apply to the same chat');
    console.log('PASS: Qoder progress stays visible until the final reply');
  } finally { await page.close(); }
}

async function checkStopMenu(browser, solo = false) {
  const page = await browser.newPage();
  const base = `/api/sessions/${session.id}`;
  const calls = [];
  const detail = { ...session, topology: solo ? '1-agent' : '2-agent', state: 'ORCHESTRATE', active: true, initial_target_slot: null, events: [], pending: [], usage: [], attachments: [] };
  try {
    await page.routeWebSocket(url => url.pathname === `/ws/${session.id}`, () => {});
    await page.route('**/*', route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === base) return route.fulfill({ json: detail });
      if (pathname === `${base}/run-settings`) {
        assert.equal(route.request().method(), 'PATCH');
        calls.push('run-settings');
        Object.assign(detail, route.request().postDataJSON());
        return route.fulfill({ json: { ok: true } });
      }
      if (pathname.startsWith(`${base}/`)) {
        assert.equal(route.request().method(), 'POST');
        const action = pathname.slice(base.length + 1);
        calls.push(action);
        if (action === 'current-call/stop') detail.paused_call = { id: 'first-call', slot: 'Top', ready: true };
        if (action === 'current-call/first-call/retry') detail.paused_call = null;
        if (action === 'abort') {
          Object.assign(detail, { state: 'ABORTED_PAUSED', active: false, paused_call: null });
          detail.events.push({ seq: detail.events.length + 1, kind: 'abort', slot: 'System', payload: { order: ['Top'], errors: [] }, created_at: '2026-12-08T00:00:00Z' });
        }
        return route.fulfill({ json: { ok: true } });
      }
      if (pathname.startsWith('/api/')) return route.fulfill({ json: fixtures[pathname] ?? {} });
      return route.fulfill({ path: path.join(__dirname, '../../../frontend/dist', pathname === '/' ? 'index.html' : pathname) });
    });
    await page.goto('http://workbench.test/?token=layout-test');
    await page.locator('.session-item').getByText(session.task).click();
    const composer = page.locator('textarea:visible');
    const stop = page.getByRole('button', { name: solo ? '停止当前调用' : '停止选项' });
    const single = page.getByRole('menuitem', { name: '停止当前调用' });
    const workflow = page.getByRole('menuitem', { name: '停止整个工作流' });
    const retry = page.getByRole('button', { name: '重发当前调用' });
    const runSettings = page.getByRole('button', { name: '运行设置', exact: true });
    await composer.fill('未发送的草稿');
    assert.equal(await runSettings.count(), 0);
    if (solo) assert.equal(await stop.getAttribute('aria-haspopup'), null);
    await stop.click();
    if (solo) {
      await stop.waitFor({ state: 'hidden' });
      await page.getByText('请求已停止', { exact: true }).waitFor();
      assert.equal(await page.getByRole('menu', { name: '停止范围' }).count(), 0);
      assert.equal(await retry.count(), 0);
      assert.equal(await composer.inputValue(), '未发送的草稿');
      await runSettings.click();
      const dialog = page.getByRole('dialog', { name: '运行设置' });
      await dialog.getByRole('combobox', { name: '协作拓扑' }).click();
      await page.getByRole('option', { name: /2-Agent/ }).click();
      await dialog.getByRole('button', { name: '确定' }).click();
      await dialog.waitFor({ state: 'hidden' });
      assert.deepEqual(calls, ['abort', 'run-settings']);
      assert.equal(detail.topology, '2-agent');
      assert.equal(await composer.inputValue(), '未发送的草稿');
      assert.ok(await runSettings.isEnabled());
      console.log('PASS: single-Agent stop restores run settings and preserves the draft');
      return;
    }
    await workflow.waitFor();
    await single.click();
    await retry.waitFor();
    assert.deepEqual(calls, ['current-call/stop']);
    assert.equal(await composer.inputValue(), '未发送的草稿');
    await retry.click();
    await retry.waitFor({ state: 'hidden' });
    await stop.click();
    await workflow.click();
    await stop.waitFor({ state: 'hidden' });
    assert.deepEqual(calls, ['current-call/stop', 'current-call/first-call/retry', 'abort']);
    console.log('PASS: stopping and retrying a call preserves the session and draft; full stop uses abort');
  } finally { await page.close(); }
}

async function checkDesktopConversation(browser) {
  const page = await browser.newPage({ viewport: { width: 1280, height: 800 } });
  try {
    await page.addInitScript(() => {
      window.chrome.webview = {
        postMessage() {},
        addEventListener: (...args) => window.addEventListener(...args),
        removeEventListener: (...args) => window.removeEventListener(...args),
      };
    });
    await page.route('**/*', route => {
      const { pathname } = new URL(route.request().url());
      if (pathname === `/api/sessions/${session.id}`) return route.fulfill({ json: { ...session, active: false, events: [], pending: [], usage: [], attachments: [] } });
      if (pathname.startsWith('/api/')) return route.fulfill({ json: fixtures[pathname] ?? { logged_in: false } });
      return route.fulfill({ path: path.join(__dirname, '../../../frontend/dist', pathname === '/' ? 'index.html' : pathname) });
    });
    for (const width of [1280, 390]) for (const colorScheme of ['light', 'dark']) {
      await page.setViewportSize({ width, height: 800 });
      await page.emulateMedia({ colorScheme });
      await page.goto('http://workbench.test/?token=layout-test');
      await page.locator('.desktop-workbench > .new-view').waitFor();
      const shell = page.locator('.desktop-workbench');
      const conversation = shell.locator('> .main-panel');
      const header = conversation.locator('> .topbar');
      assert.equal((await header.boundingBox()).height, 48);
      assert.equal(await conversation.evaluate(node => getComputedStyle(node).borderRadius), '14px 0px 0px 14px');
      assert.ok(await shell.evaluate(node => getComputedStyle(node).backgroundColor === getComputedStyle(node.querySelector('.sidebar')).backgroundColor));
      const sidebar = page.getByRole('complementary', { name: '历史会话' });
      assert.equal((await sidebar.boundingBox()).width, width === 390 ? 144 : 252);
      assert.equal(await page.getByRole('button', { name: /历史会话栏/ }).count(), 0);
      const brandIcon = sidebar.locator('.brand-app-icon');
      assert.equal(await brandIcon.getAttribute('src'), '/workbench-icon.svg');
      await page.waitForFunction(() => document.querySelector('.brand-app-icon')?.naturalWidth > 0);
      const firstSession = sidebar.locator('.session-item').first();
      await firstSession.waitFor();
      await sidebar.getByRole('button', { name: /新建任务/ }).focus();
      await page.keyboard.press('Tab');
      assert.ok(await firstSession.evaluate(button => {
        const style = getComputedStyle(button);
        return document.activeElement === button && button.matches(':focus-visible') &&
          style.outlineStyle === 'solid' && parseFloat(style.outlineWidth) + parseFloat(style.outlineOffset) <= 0;
      }), 'The keyboard focus ring must stay inside the first history item, away from scroll clipping');
      await page.locator('.session-item').getByText(session.task).click();
      await page.locator('.desktop-workbench > .thread-view').waitFor();
      assert.equal(await conversation.evaluate(node => getComputedStyle(node).borderRadius), '14px 0px 0px 14px');
      assert.equal(await conversation.evaluate(node => node.getBoundingClientRect().bottom), 800);
      assert.equal((await sidebar.boundingBox()).width, width === 390 ? 144 : 252);
      for (const expanded of [true, false]) {
        await page.evaluate(expanded => window.dispatchEvent(new MessageEvent('message', { data: { type: 'panel-visibility', expanded } })), expanded);
        await page.waitForFunction(expanded => document.querySelector('.desktop-workbench').classList.contains('right-pane-expanded') === expanded, expanded);
        assert.equal(await header.getByRole('button', { name: /右栏/ }).count(), expanded ? 0 : 1);
        assert.equal(await header.getByRole('button', { name: '收起右栏' }).count(), 0);
        assert.equal((await header.boundingBox()).height, 48);
        assert.deepEqual(await conversation.evaluate(node => {
          const style = getComputedStyle(node);
          const { right, bottom } = node.getBoundingClientRect();
          return [right, bottom, style.borderRadius, style.borderRightWidth];
        }), [width, 800, '14px 0px 0px 14px', expanded ? '0px' : '1px']);
      }
    }
    await page.setViewportSize({ width: 1280, height: 800 });
    const sidebar = page.getByRole('complementary', { name: '历史会话' });
    const handle = page.getByRole('separator', { name: '调整历史会话栏宽度' });
    await page.waitForFunction(() => document.querySelector('.sidebar').offsetWidth === 252);
    const dragSidebar = async delta => {
      const bounds = await handle.boundingBox();
      const startX = bounds.x + bounds.width / 2;
      const startY = bounds.y + bounds.height / 2;
      await page.mouse.move(startX, startY);
      await page.mouse.down();
      await page.mouse.move(startX + delta, startY, { steps: 4 });
      await page.mouse.up();
    };
    await dragSidebar(-160);
    const manualMinimum = (await sidebar.boundingBox()).width;
    assert.equal(manualMinimum, 144);
    await dragSidebar(184);
    assert.equal((await sidebar.boundingBox()).width, 328);
    await handle.press('ArrowLeft');
    assert.equal((await sidebar.boundingBox()).width, 312);
    await page.setViewportSize({ width: 800, height: 800 });
    await page.waitForFunction(width => document.querySelector('.sidebar').offsetWidth === width, manualMinimum);
    const rightToggle = page.getByRole('button', { name: '打开右栏' });
    assert.ok(await rightToggle.isEnabled());
    await rightToggle.hover();
    const paneHint = page.locator('.pane-toggle-hint');
    await page.waitForFunction(() => {
      const hint = document.querySelector('.pane-toggle-hint');
      return hint && getComputedStyle(hint).opacity === '1';
    });
    assert.equal(await paneHint.textContent(), '打开右栏');
    assert.equal(await rightToggle.getAttribute('title'), null);
    assert.equal(await paneHint.evaluate(node => getComputedStyle(node).borderRadius), '8px');
    const rightToggleHover = await rightToggle.evaluate(node => ({
      button: getComputedStyle(node).backgroundColor,
      inset: getComputedStyle(node, '::before').content,
    }));
    assert.notEqual(rightToggleHover.button, 'rgba(0, 0, 0, 0)');
    assert.equal(rightToggleHover.inset, 'none');
    await page.mouse.down();
    const rightTogglePressed = await rightToggle.evaluate(node => ({
      button: getComputedStyle(node).backgroundColor,
      inset: getComputedStyle(node, '::before').content,
    }));
    assert.notEqual(rightTogglePressed.button, 'rgba(0, 0, 0, 0)');
    assert.notEqual(rightTogglePressed.button, rightToggleHover.button);
    assert.equal(rightTogglePressed.inset, 'none');
    await page.mouse.up();
    assert.equal(await rightToggle.evaluate(node => getComputedStyle(node).backgroundColor), rightToggleHover.button);
    await page.mouse.move(0, 0);
    await paneHint.waitFor({ state: 'detached' });
    const setNativeSidebar = expanded => page.evaluate(expanded => window.dispatchEvent(new MessageEvent('message', { data: { type: 'sidebar-visibility', expanded } })), expanded);
    await setNativeSidebar(false);
    await sidebar.waitFor({ state: 'hidden' });
    const bottomLeftRadius = () => page.locator('.desktop-workbench > .main-panel').evaluate(node => getComputedStyle(node).borderBottomLeftRadius);
    assert.equal(await bottomLeftRadius(), '0px');
    await page.setViewportSize({ width: 1280, height: 800 });
    assert.equal(await sidebar.count(), 0);
    await setNativeSidebar(true);
    await sidebar.waitFor();
    assert.equal(await bottomLeftRadius(), '14px');
    assert.equal((await sidebar.boundingBox()).width, 312);
    await page.getByRole('button', { name: /新建任务/ }).click();
    assert.equal((await sidebar.boundingBox()).width, 312);
    await page.locator('.settings-nav').click();
    await page.getByRole('button', { name: '返回工作台' }).click();
    assert.equal((await sidebar.boundingBox()).width, 312);
    console.log('PASS: sidebar drag and keyboard resizing, narrow-width clamp, and manual visibility');
    console.log('PASS: desktop conversation card and shared sidebar backdrop at both widths and themes');
  } finally { await page.close(); }
}

async function checkTurnPanels(browser) {
  const page = await browser.newPage({ viewport: { width: 390, height: 700 } });
  const plans = ['gate1', 'gate2'].map((name, index) => ({ id: name, name, kind: 'plan', payload: { plan: `方案正文 ${index + 1}` } }));
  const sessionPath = `/api/sessions/${session.id}`;
  let selectedRound;
  let approvedPlans = plans;
  let active;
  let hasChanges;
  let socket;
  let reads = 0;
  async function checkPanelHover(title) {
    const summary = title.locator('..');
    await summary.hover();
    assert.ok(await summary.evaluate(node => {
      const row = getComputedStyle(node);
      const fill = getComputedStyle(node, '::before');
      return row.backgroundColor === 'rgba(0, 0, 0, 0)' && fill.backgroundColor !== row.backgroundColor &&
        ['top', 'right', 'bottom', 'left'].every(edge => parseFloat(fill[edge]) > 0) &&
        parseFloat(fill.borderRadius) > 0;
    }), 'Hover fill should be rounded and inset from the title row edges');
  }
  try {
    await page.routeWebSocket('**/ws/**', connection => { socket = connection; });
    await page.route('**/*', route => {
      const { pathname, searchParams } = new URL(route.request().url());
      if (pathname === sessionPath) return route.fulfill({ json: { ...session, active, orchestrating: active, auto_approved_plans: approvedPlans, events: [], pending: [], usage: [], attachments: [] } });
      if (pathname === `${sessionPath}/changes`) {
        reads += 1;
        selectedRound = searchParams.get('number');
        const files = hasChanges ? ['added', 'modified', 'deleted'].map(status => ({ path: `${status}/${'long-file-name-'.repeat(8)}.txt`, status })) : [];
        return route.fulfill({ json: { total: 2, report: { files } } });
      }
      if (pathname.startsWith('/api/')) return route.fulfill({ json: fixtures[pathname] ?? { logged_in: false } });
      return route.fulfill({ path: path.join(__dirname, '../../../frontend/dist', pathname === '/' ? 'index.html' : pathname) });
    });
    active = false;
    hasChanges = false;
    await page.goto('http://workbench.test/?token=layout-test');
    const emptyReport = page.waitForResponse(response => response.url().includes(`${sessionPath}/changes?number=0`));
    await page.locator('.session-item').getByText(session.task).click();
    assert.deepEqual((await (await emptyReport).json()).report.files, []);
    assert.equal(await page.locator('.thread-changes').count(), 0);
    for (const [theme, width, shownPlans] of [['light', 390, plans], ['dark', 1100, plans.slice(0, 1)]]) {
      approvedPlans = shownPlans;
      active = true;
      hasChanges = true;
      socket = undefined;
      const initialReads = reads;
      await page.emulateMedia({ colorScheme: theme });
      await page.setViewportSize({ width, height: 700 });
      await page.goto('http://workbench.test/?token=layout-test');
      await page.locator('.session-item').getByText(session.task).click();
      const changes = page.locator('summary').getByText('本轮文件变更', { exact: true });
      const approval = page.locator('summary').getByText(/方案审批已自动通过/);
      await approval.click();
      await checkPanelHover(approval);
      if (shownPlans.length > 1) {
        await page.locator('summary').getByText('第一道门禁方案').click();
        assert.ok(await page.getByText('方案正文 1').isVisible());
        await page.locator('summary').getByText('第二道门禁方案').click();
        assert.ok(!(await page.getByText('方案正文 1').isVisible()));
        assert.ok(await page.getByText('方案正文 2').isVisible());
      } else assert.ok(await page.getByText('方案正文 1').isVisible());
      assert.equal(await changes.count(), 0);
      assert.equal(reads, initialReads);
      assert.ok(socket, 'The active turn should have a WebSocket connection');
      active = false;
      socket.send(JSON.stringify({ type: 'finished', session_id: session.id }));
      await checkPanelHover(changes);
      await changes.locator('..').press('Enter');
      const files = page.getByRole('list', { name: '变更文件' });
      await files.waitFor();
      assert.equal(reads, initialReads + 1);
      assert.deepEqual(await files.locator('.change-status').allTextContents(), ['新增', '修改', '删除']);
      assert.ok(await files.evaluate(list => list.scrollWidth <= list.clientWidth));
      await page.getByLabel('对话轮次').selectOption('1');
      await files.waitFor();
      assert.equal(selectedRound, '1');
      await checkPanelHover(changes);
    }
    console.log('PASS: turn panels in light/dark themes, round selection, and approval disclosures');
  } finally { await page.close(); }
}

async function checkHistoryPagination(browser) {
  const page = await browser.newPage({ viewport: { width: 1000, height: 620 } });
  const first = { ...session, id: 'slow-history', task: 'Slow history' };
  const second = { ...session, id: 'paged-history', task: 'Paged history' };
  const short = { ...session, id: 'short-history', task: 'Short history' };
  const snapshot = entry => ({ ...entry, active: false, events: [], pending: [], usage: [], attachments: [] });
  const message = (seq, label) => ({ seq, slot: 'User', kind: 'user_message', created_at: session.created_at,
    payload: { text: `${label}\n\n${'A complete history message. '.repeat(45)}` } });
  let releaseSlow;
  const slow = new Promise(resolve => { releaseSlow = resolve; });
  let slowRequest;
  const requested = new Promise(resolve => { slowRequest = resolve; });
  const cursors = [];
  const details = [];
  try {
    await page.routeWebSocket('**/ws/**', () => {});
    await page.route('**/*', async route => {
      const { pathname, searchParams } = new URL(route.request().url());
      if (pathname === '/api/sessions') return route.fulfill({ json: [first, second, short] });
      if (pathname === `/api/sessions/${first.id}`) {
        slowRequest(); await slow;
        return route.fulfill({ json: snapshot(first) }).catch(() => {});
      }
      if (pathname === `/api/sessions/${second.id}`) {
        details.push(second.id);
        assert.equal(searchParams.get('recent'), 'true');
        return route.fulfill({ json: { ...snapshot(second), history_before: 10,
          events: [message(10, 'Latest A'), message(11, 'Latest B'), message(12, 'Latest C')] } });
      }
      if (pathname === `/api/sessions/${short.id}`) {
        details.push(short.id);
        return route.fulfill({ json: { ...snapshot(short), history_before: null, events: [message(2, 'Short answer')] } });
      }
      if (pathname === `/api/sessions/${second.id}/history`) {
        const before = searchParams.get('before');
        cursors.push(before);
        return route.fulfill({ json: before === '10'
          ? { history_before: 5, events: [message(5, 'Older A'), message(6, 'Older B')] }
          : { history_before: null, events: [message(1, 'Oldest A')] } });
      }
      if (pathname.startsWith('/api/')) return route.fulfill({ json: fixtures[pathname] ?? { logged_in: false } });
      return route.fulfill({ path: path.join(__dirname, '../../../frontend/dist', pathname === '/' ? 'index.html' : pathname) });
    });
    await page.goto('http://workbench.test/?token=history-test');
    await page.locator('.session-item').getByText(first.task).click();
    await requested;
    await page.locator('.history-opening').getByRole('status').waitFor();
    assert.equal(await page.locator('.conversation-title strong').textContent(), first.task);
    assert.equal(await page.locator('.session-item.selected strong').textContent(), first.task);
    await page.locator('.session-item').getByText(second.task).click();
    const timeline = page.locator('.timeline');
    await timeline.getByText(/Latest A/).waitFor({ state: 'attached' });
    releaseSlow();
    assert.equal(await page.locator('.conversation-title strong').textContent(), second.task);
    assert.deepEqual(cursors, []);
    const olderButton = page.getByRole('button', { name: '加载更早记录' });
    const anchor = timeline.getByText(/Latest A/);
    const oldTop = await timeline.evaluate(node => {
      const anchor = [...node.querySelectorAll('.event.user-event')].find(event => event.textContent.includes('Latest A'));
      node.scrollTop = node.scrollTop + anchor.getBoundingClientRect().top - node.getBoundingClientRect().top - 60;
      return anchor.getBoundingClientRect().top;
    });
    await olderButton.evaluate(button => button.click());
    await timeline.getByText(/Older A/).waitFor({ state: 'attached' });
    assert.ok(Math.abs(await anchor.evaluate(node => node.closest('.event').getBoundingClientRect().top) - oldTop) <= 2);
    assert.deepEqual(cursors, ['10']);
    await timeline.evaluate(node => { node.scrollTop = 0; });
    await timeline.getByText(/Oldest A/).waitFor({ state: 'attached' });
    assert.deepEqual(cursors, ['10', '5']);
    assert.equal(await olderButton.count(), 0);
    assert.equal(await timeline.getByText(/Latest A/).count(), 1);
    await page.locator('.session-item').getByText(short.task).click();
    await timeline.getByText(/Short answer/).waitFor({ state: 'attached' });
    assert.equal(await olderButton.count(), 0);
    await page.locator('.session-item').getByText(second.task).click();
    await timeline.getByText(/Oldest A/).waitFor({ state: 'attached' });
    await page.locator('.session-item').getByText(short.task).click();
    await timeline.getByText(/Short answer/).waitFor({ state: 'attached' });
    assert.deepEqual(details, [second.id, short.id]);
    assert.deepEqual(cursors, ['10', '5']);
    console.log('PASS: history opens immediately, restores the scroll anchor, and loads earlier rounds once');
  } finally { releaseSlow(); await page.close(); }
}

async function run() {
  const browser = await chromium.launch({ channel: 'msedge', headless: true });
  try {
    await checkTurnPanels(browser);
    if (process.argv.includes('--turn-panels')) return;
    await checkDesktopConversation(browser);
    await checkHistoryPagination(browser);
    await checkStreamingTurn(browser);
    await checkStreamingTurn(browser, true);
    await checkStopMenu(browser);
    await checkStopMenu(browser, true);
    for (const width of [1280, 390]) for (const theme of ['light', 'dark']) {
      const page = await browser.newPage({ viewport: { width, height: 800 }, colorScheme: theme,
        reducedMotion: theme === 'dark' ? 'reduce' : 'no-preference' });
      const errors = [];
      const usageQueries = [];
      const accountWrites = [];
      const maintenanceWrites = [];
      let finishMaintenance;
      let finishLoginCheck;
      let delayLoginCheck = false;
      let codexSource = 'native';
      const revealRequests = [];
      const loginRequests = [];
      const fileChecks = [];
      const startupHarnesses = ['codex_cli', 'qoder', 'dsh'];
      let savedAccount = { ...account };
      page.on('pageerror', error => errors.push(error.message));
      const origin = 'http://workbench.test';
      await page.route('**/*', async route => {
        const url = new URL(route.request().url());
        assert.equal(url.origin, origin);
        if (url.pathname === '/api/settings') {
          if (route.request().method() === 'PUT') {
            const body = route.request().postDataJSON();
            accountWrites.push(body);
            if (accountWrites.length === 1) return route.fulfill({ status: 400, json: { detail: '模拟保存失败' } });
            savedAccount = { ...savedAccount, ...body.account_preferences[account.id] };
          }
          return route.fulfill({ json: { ...fixtures['/api/settings'], accounts: [savedAccount] } });
        }
        if (url.pathname === '/api/usage') {
          const params = url.searchParams;
          usageQueries.push(params);
          if (params.get('group_by') === 'record') {
            assert.equal(params.get('provider_id'), 'relay.test');
            assert.equal(params.get('model_id'), 'gpt-demo');
            const older = params.has('before');
            return route.fulfill({ json: { records: [{ ...usage, seq: older ? 7 : 8, slot: older ? 'Mid' : 'Top',
              created_at: '2026-12-07T12:00:00Z' }], next_before: older ? null : 8 } });
          }
          if (params.get('group_by') === 'model') {
            assert.equal(params.get('provider_id'), 'relay.test');
            return route.fulfill({ json: { models: ['gpt-demo', 'deepseek-demo', ''].map(model_id => ({ ...usage, model_id })) } });
          }
          return route.fulfill({ json: { providers: ['relay.test', 'other.test'].map(provider_id => ({ ...usage, provider_id })) } });
        }
        if (url.pathname.startsWith('/api/local-logins/')) {
          assert.equal(route.request().method(), 'GET');
          loginRequests.push(url.pathname.split('/').at(-1));
          if (url.pathname.endsWith('/codex_cli') && delayLoginCheck) {
            await new Promise(resolve => { finishLoginCheck = resolve; });
          }
          if (url.pathname.endsWith('/codex_cli')) return route.fulfill({ json: { logged_in: true, installed: true, source: codexSource } });
          if (url.pathname.endsWith('/dsh')) return route.fulfill({ json: { logged_in: true, installed: true, source: 'ccswitch' } });
          if (url.pathname.endsWith('/qoder')) return theme === 'dark'
            ? route.fulfill({ status: 500, json: { detail: '模拟检测失败' } })
            : route.fulfill({ json: { logged_in: false, installed: true, source: 'native' } });
        }
        if (url.pathname.startsWith('/api/maintenance/')) {
          if (url.pathname.endsWith('/reveal-cli')) {
            assert.equal(route.request().method(), 'POST');
            assert.equal(route.request().postData(), null);
            revealRequests.push(url.pathname.split('/').at(-2));
            return theme === 'dark' ? route.fulfill({ status: 400, json: { detail: '模拟定位失败' } }) : route.fulfill({ json: { ok: true } });
          }
          if (url.pathname.startsWith('/api/maintenance/progress/')) {
            return route.fulfill({ json: { progress: { stage: 'downloading', downloaded: 25, total: 100 } } });
          }
          assert.equal(route.request().method(), 'POST');
          const body = route.request().postDataJSON();
          assert.equal(body.confirm, true);
          if (url.pathname.endsWith('/install')) assert.match(body.operation_id, /^[a-f0-9]{32}$/);
          maintenanceWrites.push(url.pathname);
          if (url.pathname.endsWith('/check')) return route.fulfill({ status: 400, json: { detail: '模拟握手失败' } });
          await new Promise(resolve => { finishMaintenance = resolve; });
          const harnesses = fixtures['/api/maintenance'].harnesses.map(row => row.id === 'codex_cli' ? { ...row, managed: true } : row);
          return route.fulfill({ json: { harnesses } });
        }
        if (url.pathname.startsWith('/api/')) {
          if (url.pathname === '/api/panel/conversation-file/check') {
            const { paths } = route.request().postDataJSON();
            fileChecks.push(...paths);
            return route.fulfill({ json: { available: paths.filter(name => name === 'README.md') } });
          }
          assert.ok(Object.hasOwn(fixtures, url.pathname), url.pathname);
          return route.fulfill({ json: fixtures[url.pathname] });
        }
        return route.fulfill({ path: path.join(__dirname, '../../../frontend/dist', url.pathname === '/' ? 'index.html' : url.pathname) });
      });
      const startupResponses = Promise.all(startupHarnesses.map(harness => page.waitForResponse(response =>
        new URL(response.url()).pathname === `/api/local-logins/${harness}`)));
      await page.goto(`${origin}/?token=layout-test`);
      await page.locator('.welcome').waitFor();
      await startupResponses;
      assert.deepEqual(loginRequests.toSorted(), startupHarnesses.toSorted());
      assert.equal(await page.locator('html').getAttribute('data-theme'), theme);
      const composer = page.locator('.composer');
      const taskInput = composer.locator('textarea');
      await taskInput.fill('参考 README.md、developer/artifacts 和 missing.md');
      await composer.getByRole('button', { name: 'README.md', exact: true }).waitFor();
      assert.ok(fileChecks.includes('missing.md'));
      assert.deepEqual(await composer.locator('.draft-file-links button').allTextContents(), ['README.md']);
      await taskInput.fill('');
      const composerFrame = () => composer.evaluate(node => {
        const { borderColor, boxShadow } = getComputedStyle(node);
        return { borderColor, boxShadow };
      });
      await taskInput.blur();
      const restingFrame = await composerFrame();
      await taskInput.click();
      assert.ok(await taskInput.evaluate(node => node === document.activeElement));
      await composer.evaluate(node => Promise.all(node.getAnimations().map(animation => animation.finished)));
      assert.deepEqual(await composerFrame(), restingFrame, 'typing focus must not change the composer frame');
      const { background, bottomClearance } = await composer.evaluate(node => {
        const wrap = node.closest('.composer-wrap');
        return {
          background: getComputedStyle(wrap).backgroundImage,
          bottomClearance: wrap.getBoundingClientRect().bottom - node.getBoundingClientRect().bottom,
        };
      });
      assert.equal(background, 'none', 'composer footer must not paint a separate background');
      assert.ok(bottomClearance >= 20, 'composer shadow must have room to fade before the footer edge');
      await page.locator('.composer-run-settings').click();
      await page.getByRole('dialog').waitFor();
      await page.keyboard.press('Escape');
      const quickRow = page.locator('.role-quick-row').first();
      const quickMenu = quickRow.locator('.menu-trigger').first();
      const rowBackground = await quickRow.evaluate(node => getComputedStyle(node).backgroundColor);
      const menuBackground = await quickMenu.evaluate(node => getComputedStyle(node).backgroundColor);
      await quickMenu.hover();
      await page.waitForFunction(background => getComputedStyle(document.querySelector('.role-quick-row .menu-trigger')).backgroundColor !== background, menuBackground);
      assert.equal(await quickRow.evaluate(node => getComputedStyle(node).backgroundColor), rowBackground);
      await page.locator('.settings-nav').click();
      const tabs = page.getByRole('tab');
      assert.equal(await tabs.count(), 6);
      assert.equal(await page.getByRole('tablist').getAttribute('aria-orientation'), width < 760 ? 'horizontal' : 'vertical');
      for (const tab of await tabs.all()) {
        await tab.click();
        const panel = page.getByRole('tabpanel');
        assert.ok((await panel.innerText()).trim());
        if (await tab.getAttribute('id') === 'settings-tab-accounts') {
          const accountItem = panel.locator('.account-list-item');
          assert.equal(await accountItem.locator('strong').innerText(), account.label);
          assert.match(await accountItem.locator('small').innerText(), /^Codex CLI · /);
          await accountItem.click();
          const accountHeading = panel.locator('.account-settings-detail .settings-role-head');
          assert.equal(await accountHeading.locator('strong').innerText(), 'Codex CLI');
          assert.equal(await accountHeading.locator('span').innerText(), account.label);
          const name = panel.getByLabel('账户名称', { exact: true });
          const save = panel.getByRole('button', { name: '保存', exact: true });
          assert.ok(await save.isDisabled());
          await name.fill('放弃的名称');
          await panel.getByText('有未保存修改', { exact: true }).waitFor();
          await new Promise(resolve => setTimeout(resolve, 650));
          assert.equal(accountWrites.length, 0);
          await panel.getByRole('button', { name: '取消', exact: true }).click();
          await accountItem.click();
          assert.equal(await name.inputValue(), account.label);
          await name.fill('手动保存名称');
          await save.click();
          await panel.getByRole('alert').filter({ hasText: '模拟保存失败' }).waitFor();
          assert.equal(await name.inputValue(), '手动保存名称');
          await save.click();
          await panel.getByText('账户配置已保存。', { exact: true }).waitFor();
          assert.deepEqual(accountWrites, Array(2).fill({ account_preferences: { [account.id]: { label: '手动保存名称', enabled_models: [], models_disabled: false } } }));
          await panel.getByRole('button', { name: /返回账户列表/ }).click();
          assert.equal(await accountItem.locator('strong').innerText(), '手动保存名称');
        }
        if (await tab.getAttribute('id') === 'settings-tab-personas') {
          const scenario = panel.getByRole('combobox', { name: '高级模型 运行模式' });
          const prompt = panel.getByRole('textbox', { name: '高级模型 用户提示词', exact: true });
          const general = await prompt.inputValue();
          await scenario.click();
          assert.equal(await page.getByRole('option').count(), 5);
          await page.getByRole('option', { name: '单 Agent', exact: true }).click();
          const item = panel.getByRole('combobox', { name: '高级模型 提示词条目' });
          await item.click();
          assert.equal(await page.getByRole('option').count(), 2);
          await page.getByRole('option', { name: '单 Agent · 独立处理' }).click();
          const editor = panel.getByRole('group', { name: '高级模型 用户提示词' });
          assert.equal(await editor.textContent(), '场景示例 {task}');
          assert.equal(await editor.locator('.prompt-token-card').evaluate(node => node.isContentEditable), false);
          await panel.getByRole('button', { name: /\{task\}/ }).hover();
          await page.getByRole('tooltip').getByText('当前任务正文。', { exact: true }).waitFor();
          assert.equal(await panel.getByRole('button', { name: /返回提示词设置/ }).count(), 0);
          const words = editor.getByRole('textbox').first();
          await words.fill('未保存的场景草稿');
          await editor.evaluate(node => node.addEventListener('dragover', () => requestAnimationFrame(() => {
            const marker = node.querySelector('.prompt-drop-caret');
            if (marker && !marker.hidden && marker.getBoundingClientRect().width) node.dataset.sawCaret = 'yes';
          })));
          await editor.locator('.prompt-token-card').dragTo(words, { targetPosition: { x: 1, y: 4 } });
          assert.equal(await editor.getAttribute('data-saw-caret'), 'yes');
          assert.equal(await editor.locator('.prompt-drop-caret').isVisible(), false);
          assert.equal(await editor.textContent(), '{task}未保存的场景草稿');
          await scenario.click();
          await page.getByRole('option', { name: '2 Agent · 双门禁' }).click();
          assert.equal(await prompt.inputValue(), general);
          await scenario.click();
          await page.getByRole('option', { name: '单 Agent', exact: true }).click();
          await item.click();
          await page.getByRole('option', { name: '单 Agent · 独立处理' }).click();
          assert.equal(await editor.textContent(), '{task}未保存的场景草稿');
          await panel.getByRole('button', { name: /查看.*系统提示词/ }).first().click();
          await panel.locator('.system-prompt-settings').waitFor();
          const contract = panel.getByRole('textbox', { name: '系统提示词', exact: true });
          await panel.getByRole('combobox', { name: '高级模型 运行模式' }).click();
          await page.getByRole('option', { name: '3 Agent · 双门禁' }).click();
          assert.equal(await contract.inputValue(), '固定输出结构');
          assert.equal(await contract.isEditable(), false);
          assert.equal(await panel.getByRole('button', { name: '保存系统提示词' }).count(), 0);
          await panel.getByRole('combobox', { name: '提示词条目', exact: true }).click();
          assert.equal(await page.getByRole('option').count(), 2);
          assert.equal(await page.getByRole('option', { name: 'JSON 分派' }).count(), 1);
          await page.getByRole('option', { name: '附件 · 引用条目' }).click();
          assert.equal(await panel.getByRole('textbox', { name: '高级模型 系统提示词 · 文字段 1' }).isEditable(), true);
          await panel.getByRole('button', { name: /\{path\}/ }).hover();
          await page.getByRole('tooltip').getByText('附件的本地文件路径。', { exact: true }).waitFor();
        }
        if (await tab.getAttribute('id') === 'settings-tab-tools') {
          await panel.getByRole('combobox', { name: '使用浏览器的槽位' }).click();
          await page.getByRole('listbox').waitFor();
          await page.keyboard.press('Escape');
          await panel.locator('.provider-usage-list .usage-card').first().waitFor();
          assert.deepEqual(await panel.locator('.usage-provider-heading strong').allTextContents(), ['relay.test', 'other.test']);
          assert.equal(usageQueries.some(params => params.has('group_by')), false);
          const provider = panel.locator('.usage-provider-card').filter({ hasText: 'relay.test' });
          assert.equal(await panel.getByText('按模型查看', { exact: true }).count(), 0);
          const modelToggle = provider.locator('summary.usage-provider-heading');
          assert.equal(await modelToggle.evaluate(node => getComputedStyle(node).userSelect), 'none');
          const idle = await provider.evaluate(node => getComputedStyle(node).backgroundColor);
          await modelToggle.hover();
          assert.notEqual(await provider.evaluate(node => getComputedStyle(node).backgroundColor), idle);
          assert.equal(await provider.locator('.usage-model-details').count(), 0);
          await modelToggle.press('Enter');
          const details = provider.locator('.usage-model-details');
          await details.getByText('gpt-demo', { exact: true }).waitFor();
          assert.deepEqual(await details.locator('.usage-model-row strong').allTextContents(), ['gpt-demo', 'deepseek-demo', '未知模型']);
          assert.deepEqual(await details.locator('img').evaluateAll(images => images.map(img => img.getAttribute('src'))),
            ['/provider-icons/openai.svg', '/provider-icons/deepseek-color.svg']);
          await page.waitForFunction(() => [...document.querySelectorAll('.usage-model-details img')].every(img => img.naturalWidth > 0));
          await details.locator('.usage-model-icon svg').waitFor();
          assert.ok(await details.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
          assert.equal(usageQueries.some(params => params.get('group_by') === 'record'), false);
          const model = details.locator('.usage-model-row').filter({ hasText: 'gpt-demo' });
          await model.locator('summary').hover();
          assert.notEqual(await model.evaluate(node => getComputedStyle(node).backgroundColor), 'rgba(0, 0, 0, 0)');
          await model.locator('summary').click();
          const recordDetails = details.locator('.usage-record-details');
          await recordDetails.getByText('Top', { exact: true }).waitFor();
          assert.ok(await recordDetails.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
          await recordDetails.getByRole('button', { name: '下一页' }).click();
          await recordDetails.getByText('Mid', { exact: true }).waitFor();
          await recordDetails.getByRole('button', { name: '上一页' }).click();
          await recordDetails.getByText('Top', { exact: true }).waitFor();
          await panel.locator('input[type=datetime-local]').fill('2026-12-01T10:00');
          const providerRefresh = page.waitForResponse(response => /\/api\/usage\?since=/.test(response.url()));
          const modelRefresh = page.waitForResponse(response => /\/api\/usage\?group_by=model&since=/.test(response.url()));
          await panel.getByRole('button', { name: '查询', exact: true }).click();
          const [providerResponse, modelResponse] = await Promise.all([providerRefresh, modelRefresh]);
          assert.equal(new URL(providerResponse.url()).searchParams.get('since'), new URL(modelResponse.url()).searchParams.get('since'));
          await modelToggle.click();
          await details.waitFor({ state: 'detached' });
        }
        if (await tab.getAttribute('id') === 'settings-tab-maintenance') {
          const images = panel.locator('.maintenance-icon img');
          await images.first().waitFor();
          assert.equal(await images.count(), 3);
          await page.waitForFunction(() => [...document.querySelectorAll('.maintenance-icon img')].every(img => img.naturalWidth > 0));
          const rows = panel.locator('.maintenance-row');
          for (const row of await rows.all()) {
            const hasPath = await row.locator('.maintenance-cli-path').count();
            if (!hasPath) {
              const rowHeight = await row.evaluate(node => node.getBoundingClientRect().height);
              const hasLoginBadge = await row.getByRole('status').count();
              const maxHeight = width === 390 ? (hasLoginBadge ? 116 : 94) : 64;
              assert.ok(rowHeight <= maxHeight, `maintenance row height: ${rowHeight}`);
            }
            assert.ok(await row.evaluate(node => node.scrollWidth <= node.clientWidth + 1), 'maintenance row overflow');
          }
          const loginButton = name => panel.getByRole('button', { name: `${name}：重新检测本机登录` });
          const loginResult = name => panel.getByRole('status', { name: `${name} 登录状态` });
          assert.equal(await panel.getByRole('button', { name: /重新检测本机登录/ }).count(), 3);
          await loginResult('Codex').getByText('原生登录', { exact: true }).waitFor();
          await loginResult('DeepSeek Harness').getByText('CC Switch', { exact: true }).waitFor();
          await loginResult('Qoder CN').getByText(theme === 'dark' ? '检测失败' : '未登录', { exact: true }).waitFor();
          for (const badges of await panel.locator('.maintenance-badges').all()) {
            const boxes = await badges.locator('.status-badge').evaluateAll(nodes => nodes.map(node => {
              const { y, width, height } = node.getBoundingClientRect();
              return { y, width, height };
            }));
            if (boxes.length === 2) assert.deepEqual(boxes[0], boxes[1], 'MCP and login badges must be the same size and vertically aligned');
          }
          assert.deepEqual(loginRequests.toSorted(), startupHarnesses.toSorted());
          delayLoginCheck = true;
          codexSource = 'ccswitch';
          const loginRequest = page.waitForRequest(request => new URL(request.url()).pathname === `/api/local-logins/${account.harness_id}`);
          await loginButton('Codex').click();
          await loginRequest;
          await loginResult('Codex').getByText('检测中…').waitFor();
          assert.ok(await loginButton('Codex').isDisabled());
          finishLoginCheck();
          delayLoginCheck = false;
          await loginResult('Codex').getByText('CC Switch', { exact: true }).waitFor();
          assert.ok(await loginButton('Codex').isEnabled());
          await tabs.first().click();
          await tab.click();
          await loginResult('Codex').getByText('CC Switch', { exact: true }).waitFor();
          assert.ok(await panel.getByRole('button', { name: 'Qoder CN：卸载托管 CLI' }).isDisabled());
          const cliPath = panel.getByRole('button', { name: fixtures['/api/maintenance'].harnesses[0].binary, exact: true });
          const revealResponse = page.waitForResponse(response => new URL(response.url()).pathname.endsWith('/reveal-cli'));
          await cliPath.click();
          await revealResponse;
          assert.deepEqual(revealRequests, [account.harness_id]);
          assert.deepEqual(loginRequests.toSorted(), [...startupHarnesses, 'codex_cli'].sort());
          if (theme === 'dark') await panel.getByRole('alert').getByText('模拟定位失败').waitFor();
          const install = panel.getByRole('button', { name: 'Codex：安装 / 修复托管 CLI' });
          const confirm = page.getByRole('dialog', { name: /确认安装/ });
          await install.click();
          assert.ok(await confirm.evaluate(node => node.classList.contains('session-delete-dialog')));
          assert.ok(await confirm.getByRole('button', { name: '取消' }).evaluate(node => document.activeElement === node));
          await page.keyboard.press('Escape');
          await confirm.waitFor({ state: 'detached' });
          assert.deepEqual(maintenanceWrites, []);
          await install.click();
          await confirm.getByRole('button', { name: '确认执行' }).click();
          const activity = panel.locator('.maintenance-notice');
          await activity.getByText('执行中', { exact: true }).waitFor();
          await activity.getByRole('progressbar', { name: '正在下载安装包' }).waitFor();
          assert.equal(await activity.getByRole('progressbar').getAttribute('aria-valuenow'), '25');
          await activity.getByText('25%', { exact: true }).waitFor();
          assert.ok(await install.isDisabled());
          await activity.getByText(/^已用 (?!0:00)\d+:\d{2}$/).waitFor();
          finishMaintenance();
          await activity.getByText('已完成', { exact: true }).waitFor();
          await activity.waitFor({ state: 'detached', timeout: 5500 });
          assert.deepEqual(loginRequests.toSorted(), [...startupHarnesses, 'codex_cli', 'codex_cli'].sort());
          assert.deepEqual(maintenanceWrites, ['/api/maintenance/codex_cli/install']);
          assert.ok(await install.isEnabled());
          await panel.getByRole('button', { name: 'Codex：检查 MCP 连通性' }).click();
          await activity.getByRole('alert').getByText('模拟握手失败').waitFor();
        }
        for (const area of [panel, page.locator('.settings-scroll'), page.locator('html')]) {
          assert.ok(await area.evaluate(node => node.scrollWidth <= node.clientWidth + 1), `${width}px: overflow at ${await tab.innerText()}`);
        }
      }
      await tabs.last().press('Home');
      assert.equal(await tabs.first().getAttribute('aria-selected'), 'true');
      await page.locator('.settings-back').click();
      await page.locator('.welcome').waitFor();
      assert.deepEqual(errors, []);
      console.log(`PASS: ${width}px ${theme}, all settings tabs and nested views`);
      await page.close();
    }
  } finally { await browser.close(); }
}
run().catch(error => { console.error(error); process.exitCode = 1; });
