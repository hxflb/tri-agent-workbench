import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { runInNewContext } from 'node:vm';
import { activityCounts, activityOutput, activityPayload, activityResultPreview, activityRuns, agentTimeline, combinedMessageText, combinedThoughtText, failedToolCount,
  isCommandActivity, pairActivities, reasoningSeconds, toolCallFailed, turnPhase } from '../../../frontend/src/activity.ts';

function event(seq, kind, text = '') {
  return { seq, slot: 'Top', kind, payload: { text }, created_at: '' };
}

test('keeps original and retried handoffs separate and applies closure in place', () => {
  const timeline = agentTimeline([
    turnEvent(1, 'handoff_prompt', {prompt_id: 'old', prompt: '旧版'}),
    turnEvent(2, 'handoff_prompt_closed', {prompt_id: 'old', status: 'replaced'}),
    turnEvent(3, 'handoff_prompt', {prompt_id: 'new', prompt: '新版', retry_of: 'old'}),
  ]);
  assert.deepEqual(timeline.map(item => [item.kind, item.event.payload.prompt, item.status]),
    [['handoff', '旧版', 'replaced'], ['handoff', '新版', undefined]]);
});

test('keeps a terminal review and its reason distinct from an approval', () => {
  const timeline = agentTimeline([
    turnEvent(1, 'handoff_prompt', {prompt_id: 'field', prompt: 'verify', from_slot: 'Top'}),
    turnEvent(2, 'handoff_prompt_closed', {prompt_id: 'field', status: 'finished'}),
    turnEvent(3, 'handoff_review_ready', {prompt_id: 'field'}),
    turnEvent(4, 'handoff_review', {prompt_id: 'field', reviewer: 'Top', verdict: 'terminated', evaluation: '审批条件失效'}),
  ]);
  assert.deepEqual(timeline.at(-1).review, {reviewer: 'Top', verdict: 'terminated', evaluation: '审批条件失效'});
});

test('attaches an explicit review only to the completed matching handoff', () => {
  const timeline = agentTimeline([
    turnEvent(1, 'handoff_prompt', {prompt_id: 'old', prompt: 'old', from_slot: 'Top'}),
    turnEvent(2, 'handoff_prompt_closed', {prompt_id: 'old', status: 'replaced'}),
    turnEvent(3, 'handoff_prompt', {prompt_id: 'new', prompt: 'new', from_slot: 'Top', retry_of: 'old'}),
    {...turnEvent(4, 'message', {text: '下级结果', final: true}), slot: 'Low'},
    turnEvent(5, 'handoff_prompt_closed', {prompt_id: 'new', status: 'finished'}),
    turnEvent(6, 'handoff_review_ready', {prompt_id: 'new'}),
    turnEvent(7, 'handoff_review', {prompt_id: 'old', reviewer: 'Top', verdict: 'approved', evaluation: 'stale'}),
    turnEvent(8, 'handoff_review', {prompt_id: 'new', reviewer: 'Mid', verdict: 'approved', evaluation: 'wrong reviewer'}),
    turnEvent(9, 'handoff_review', {prompt_id: 'new', reviewer: 'Top', verdict: 'changes_requested', evaluation: 'add tests'}),
  ]);
  assert.deepEqual(timeline.map(item => item.kind), ['handoff', 'handoff', 'turn', 'review']);
  assert.equal(timeline[2].turn.slot, 'Low');
  assert.deepEqual(timeline[3].review, {reviewer: 'Top', verdict: 'changes_requested', evaluation: 'add tests'});
});

test('DSH keeps thought between grouped commands and updates the original MCP call before final', () => {
  const low = (seq, kind, payload) => ({ ...turnEvent(seq, kind, payload), slot: 'Low' });
  const stream = [
    low(1, 'turn_lifecycle', { phase: 'started' }),
    low(2, 'tool_call', { tool_use_id: 'one', type: 'command_execution', command: 'git status', phase: 'item.started' }),
    low(3, 'tool_call', { tool_use_id: 'one', type: 'tool_result', phase: 'item.completed', output: 'clean' }),
    low(4, 'tool_call', { tool_use_id: 'two', type: 'command_execution', command: 'git diff', phase: 'item.started' }),
    low(5, 'tool_call', { tool_use_id: 'two', type: 'tool_result', phase: 'item.completed', exit_code: 0 }),
    low(6, 'thought', { text: '再看网页', delta: true }),
    low(7, 'tool_call', { tool_use_id: 'three', type: 'mcpToolCall', server: 'panel', tool: 'workbench_browser_open', phase: 'item.started' }),
    low(8, 'tool_call', { tool_use_id: 'three', type: 'tool_result', phase: 'item.completed', output: '{"status":"completed","server":"panel","tool":"workbench_browser_open"}' }),
  ];
  const first = activityRuns(agentTimeline(stream.slice(0, 3))[0].turn.events);
  assert.equal(first[0].entries.length, 1);
  const turn = agentTimeline(stream)[0].turn;
  const runs = activityRuns(turn.events);
  assert.equal(turn.completed, false);
  assert.equal(combinedMessageText(turn.events), '');
  assert.deepEqual(runs.map(run => run.kind), ['tool', 'thought', 'tool']);
  assert.equal(activityCounts(runs[0].entries, true).completed, 2);
  assert.equal(activityResultPreview(activityPayload(runs[0].entries[0])), 'clean');
  assert.equal(combinedThoughtText(runs[1].events), '再看网页');
  const mcp = activityPayload(runs[2].entries[0]);
  assert.deepEqual([mcp.tool, mcp.type, activityOutput(mcp.output)], ['workbench_browser_open', 'mcpToolCall', '']);
  assert.equal(activityCounts(runs[2].entries, true).completed, 1);
  const finished = agentTimeline([...stream, low(9, 'message', {text: '已完成', final: true})])[0].turn;
  assert.equal(finished.completed, true);
  assert.equal(combinedMessageText(finished.events), '已完成');
});

test('hides legacy lifecycle markers without replacing real progress or command activity', () => {
  const marker = { ...event(2, 'progress', 'turn_start'), payload: { text: 'turn_start', phase: 'turn_start', turn_id: 'shared-turn' } };
  const started = turnEvent(1, 'turn_lifecycle', { phase: 'started' });
  const progress = turnEvent(3, 'progress', { text: 'Preparing workspace', phase: 'step_start' });
  const command = turnEvent(4, 'tool_call', { type: 'Bash', command: 'node --version', phase: 'item.started' });
  const waiting = agentTimeline([started, marker])[0].turn;
  assert.equal(turnPhase(waiting, true), 'thinking');
  assert.deepEqual(agentTimeline([started, marker, progress, command])[0].turn.events, [progress, command]);
  assert.equal(isCommandActivity(command.payload), true);
  assert.equal(isCommandActivity({ type: 'commandExecution' }), true);
  assert.equal(isCommandActivity({ type: 'mcpToolCall', tool: 'workbench_browser_open' }), false);
});

test('reports structured MCP failures without an exit code, not ordinary completions', () => {
  assert.equal(toolCallFailed({ phase: 'item.completed', type: 'mcpToolCall', status: 'failed' }), true);
  assert.equal(toolCallFailed({ phase: 'item.completed', status: 'completed', exit_code: 0 }), false);
  assert.equal(toolCallFailed({ phase: 'item.completed', exit_code: 1 }), true);
  assert.equal(toolCallFailed({ phase: 'item.started', status: 'inProgress' }), false);
  assert.equal(toolCallFailed({ is_error: true }), true);
  assert.equal(failedToolCount([
    { ...event(1, 'tool_call'), payload: { phase: 'item.started' } },
    { ...event(2, 'tool_call'), payload: { phase: 'item.completed', status: 'failed' } },
    { ...event(3, 'message'), payload: { status: 'failed' } },
  ]), 1);
});

test('updates the original tool row even when calls finish out of order or thinking intervenes', () => {
  const tool = (seq, id, phase, extra = {}) => ({ ...event(seq, 'tool_call'), payload: { tool_use_id: id, phase, ...extra } });
  const entries = pairActivities([
    tool(1, 'open', 'item.started', { type: 'mcpToolCall', command: 'provided only on start' }),
    tool(2, 'read', 'item.started'),
    event(3, 'thought', 'Waiting for calls'),
    tool(4, 'read', 'item.completed', { status: 'failed' }),
    tool(5, 'open', 'item.completed', { status: 'completed' }),
    tool(6, 'legacy', 'item.completed'),
  ]);
  assert.deepEqual(entries.map(({start, end}) => [start.seq, end?.seq]), [[1, 5], [2, 4], [6, undefined]]);
});

test('pairs persisted DSH calls by callId and keeps the original tool name', () => {
  const name = 'mcp__panel__workbench_browser_open';
  const call = (seq, payload) => ({ ...event(seq, 'tool_call'), payload: { tool_use_id: '', ...payload } });
  const entries = pairActivities([
    call(1, { callId: 'one', type: name, tool: name, phase: 'item.started' }),
    call(2, { callId: 'two', type: name, phase: 'item.started' }),
    call(3, { callId: 'two', type: 'tool_result', phase: 'item.completed', status: 'error' }),
    call(4, { callId: 'one', type: 'tool_result', phase: 'item.completed', status: 'completed', output: 'Opened' }),
  ]);
  assert.deepEqual(entries.map(({ start, end }) => [start.seq, end?.seq]), [[1, 4], [2, 3]]);
  assert.equal(activityPayload(entries[0]).tool, name);
  assert.equal(activityPayload(entries[1]).type, name);
  assert.equal(activityPayload(entries[0]).output, 'Opened');
  assert.equal(toolCallFailed(activityPayload(entries[1])), true);
});

test('replayed tool start and result events update a single row per call ID', () => {
  const tool = (seq, callId, payload) => ({ ...event(seq, 'tool_call'), payload: { callId, ...payload } });
  const entries = pairActivities([
    tool(1, 'same', { type: 'Read', phase: 'item.started' }),
    tool(2, 'same', { phase: 'item.started', subject: 'notes.md' }),
    tool(3, 'other', { type: 'Read', phase: 'item.started' }),
    tool(4, 'same', { phase: 'item.completed', output: 'Result' }),
    tool(5, 'same', { phase: 'item.started' }),
    tool(6, 'same', { phase: 'item.completed', status: 'completed' }),
  ]);
  assert.deepEqual(entries.map(({ start, end }) => [start.seq, end?.seq]), [[1, 6], [3, undefined]]);
  assert.equal(activityPayload(entries[0]).output, 'Result');
  assert.equal(activityPayload(entries[0]).subject, 'notes.md');
});

test('hides status-only tool JSON without hiding substantive output', () => {
  assert.equal(activityOutput('{"status":"completed","server":"panel","tool":"workbench_browser_open"}'), '');
  const evidence = '{"status":"completed","tool":"workbench_browser_open","title":"Example"}';
  assert.equal(activityOutput(evidence), evidence);
  assert.equal(activityOutput('Access refused'), 'Access refused');
});

test('counts reasoning from the turn start and freezes at the first reply or lifecycle finish', () => {
  const timed = (seq, seconds, kind, payload) => ({ ...turnEvent(seq, kind, payload), created_at: new Date(seconds * 1000).toISOString() });
  const started = timed(1, 10, 'turn_lifecycle', { phase: 'started' });
  const thought = timed(2, 12, 'thought', { text: 'reasoning' });
  const reply = timed(3, 17, 'message', { text: 'partial', delta: true });
  const finish = timed(4, 20, 'turn_lifecycle', { phase: 'finished' });
  const turn = (...events) => agentTimeline(events)[0].turn;
  assert.equal(reasoningSeconds(turn(started, thought), 'thinking', 15000), 5);
  assert.equal(reasoningSeconds(turn(started, thought, reply), 'responding', 19000), 7);
  assert.equal(reasoningSeconds(turn(started, thought, reply, finish), null, 30000), 7);
  assert.equal(reasoningSeconds(turn(started, thought, finish), null, 30000), 10);
});

test('merges adjacent thought events into one bubble and preserves their order', () => {
  const runs = activityRuns([event(1, 'thought', '先分析问题。'), event(2, 'thought', '再检查实现。')]);
  assert.equal(runs.length, 1);
  assert.equal(runs[0].kind, 'thought');
  assert.equal(combinedThoughtText(runs[0].events), '先分析问题。\n\n再检查实现。');
});

test('keeps execution progress visible in its original position', () => {
  const runs = activityRuns([
    event(1, 'thought', '推理'),
    event(2, 'progress', '我将读取文件。'),
    event(3, 'tool_call', '读取结果'),
    event(4, 'progress', '读取完成，继续检查。'),
  ]);
  assert.deepEqual(runs.map(run => run.kind), ['thought', 'progress', 'tool', 'progress']);
  assert.equal(runs[1].events[0].payload.text, '我将读取文件。');
  assert.equal(runs[3].events[0].payload.text, '读取完成，继续检查。');
});

test('does not merge thought bubbles across another activity', () => {
  const runs = activityRuns([
    event(1, 'thought', '第一段'),
    event(2, 'tool_call'),
    event(3, 'thought', '第二段'),
  ]);
  assert.deepEqual(runs.map(run => run.kind), ['thought', 'tool', 'thought']);
  assert.equal(runs[0].events[0].seq, 1);
  assert.equal(runs[2].events[0].seq, 3);
});

test('appending a thought keeps the existing group identity and prior text', () => {
  const initial = activityRuns([event(8, 'thought', '不变的开头')]);
  const appended = activityRuns([...initial[0].events, event(9, 'thought', '后续内容')]);
  assert.equal(appended.length, 1);
  assert.equal(appended[0].events[0].seq, 8);
  assert.ok(combinedThoughtText(appended[0].events).startsWith('不变的开头'));
});

test('grows one command group with streamed starts and results without double counting', () => {
  const events = Array.from({length: 8}, (_, index) => ['item.started', 'item.completed'].map((phase, stage) =>
    turnEvent(index * 2 + stage + 1, 'tool_call', {type: 'commandExecution', command: `command ${index}`, callId: `call-${index}`, phase}))).flat();
  for (let index = 0; index < 8; index++) {
    const [running] = activityRuns(events.slice(0, index * 2 + 1));
    const finished = activityRuns(events.slice(0, index * 2 + 2));
    assert.equal(running.entries.length, index + 1);
    assert.equal(running.events[0].seq, 1);
    assert.deepEqual(activityCounts(running.entries, true), {running: 1, completed: index, failed: 0, unreported: 0});
    assert.equal(finished.length, 1);
    assert.equal(activityCounts(finished[0].entries, true).completed, index + 1);
  }
});

test('merges consecutive tools by category even when the names differ', () => {
  const call = (seq, type, tool) => turnEvent(seq, 'tool_call', {type, tool, status: 'completed'});
  const runs = activityRuns([
    call(1, 'Bash'), call(2, 'command_execution'), call(3, 'mcpToolCall', 'read'), call(4, 'mcpToolCall', 'read'),
    call(5, 'mcpToolCall', 'write'), event(6, 'thought', '继续检查'), call(7, 'Bash'),
  ]);
  assert.deepEqual(runs.map(run => run.events.map(item => item.seq)), [[1, 2], [3, 4, 5], [6], [7]]);
});

test('DSH groups create_goal and the browser call without losing individual tool names', () => {
  const calls = [
    turnEvent(1, 'tool_call', {type: 'create_goal', tool: 'create_goal', callId: 'goal', phase: 'item.started'}),
    turnEvent(2, 'tool_call', {type: 'tool_result', callId: 'goal', phase: 'item.completed', output: 'goal details'}),
    turnEvent(3, 'tool_call', {type: 'mcpToolCall', server: 'panel', tool: 'workbench_browser_open', callId: 'browser', phase: 'item.started'}),
    turnEvent(4, 'tool_call', {type: 'tool_result', callId: 'browser', phase: 'item.completed'}),
  ];
  const [running] = activityRuns(calls.slice(0, 3));
  assert.deepEqual(activityCounts(running.entries, true), {running: 1, completed: 1, failed: 0, unreported: 0});
  const groups = activityRuns(calls);
  assert.equal(groups.length, 1);
  assert.equal(activityCounts(groups[0].entries, true).completed, 2);
  assert.deepEqual(groups[0].entries.map(entry => activityPayload(entry).tool), ['create_goal', 'workbench_browser_open']);
});

test('a late tool receipt does not interrupt live thought or discard whitespace deltas', () => {
  const events = [
    turnEvent(1, 'turn_lifecycle', {phase: 'started'}),
    turnEvent(2, 'tool_call', {tool: 'example', callId: 'one', phase: 'item.started'}),
    turnEvent(3, 'thought', {text: '正在', delta: true}),
    turnEvent(4, 'tool_call', {callId: 'one', phase: 'item.completed'}),
    turnEvent(5, 'thought', {text: '\n', delta: true}),
    turnEvent(6, 'thought', {text: '继续思考', delta: true}),
  ];
  assert.equal(turnPhase(agentTimeline(events.slice(0, 4))[0].turn, true), 'thinking');
  const {turn} = agentTimeline(events)[0];
  assert.equal(combinedThoughtText(activityRuns(turn.events)[1].events), '正在\n继续思考');
});

test('DSH opens a live thought after a tool and keeps its disclosure identity', () => {
  const events = [
    turnEvent(1, 'turn_lifecycle', {phase: 'started'}),
    turnEvent(2, 'tool_call', {tool: 'example', tool_use_id: 'one', phase: 'item.started'}),
    turnEvent(3, 'tool_call', {tool_use_id: 'one', phase: 'item.completed'}),
    turnEvent(4, 'thought', {phase: 'started'}),
  ];
  const snapshot = () => {
    const {turn} = agentTimeline(events)[0];
    const [tool, thought] = activityRuns(turn.events);
    assert.equal(tool.entries[0].end.seq, 3);
    assert.equal(thought.events[0].seq, 4);
    return [turnPhase(turn, true), combinedThoughtText(thought.events)];
  };
  assert.deepEqual(snapshot(), ['thinking', '']);
  events.push(turnEvent(5, 'thought', {text: '先看', delta: true}));
  assert.deepEqual(snapshot(), ['thinking', '先看']);
  events.push(turnEvent(6, 'thought', {text: '工具结果', delta: true}));
  assert.deepEqual(snapshot(), ['thinking', '先看工具结果']);
  events.push(turnEvent(7, 'message', {text: '结束', final: true}));
  assert.deepEqual(snapshot(), [null, '先看工具结果']);
});

test('streams DSH tool preambles once and removes the provisional final answer', () => {
  const draft = (seq, item_id, payload) => turnEvent(seq, 'thought', {source: 'dsh_text', item_id, ...payload});
  const events = [turnEvent(1, 'turn_lifecycle', {phase: 'started'})];
  const snapshot = () => agentTimeline(events)[0].turn;
  const runs = () => activityRuns(snapshot().events);
  events.push(draft(2, 'tool-step', {text: '先看', delta: true}));
  assert.equal(turnPhase(snapshot(), true), 'thinking');
  assert.equal(combinedThoughtText(runs()[0].events), '先看');
  events.push(draft(3, 'tool-step', {text: '文件', delta: true}));
  assert.equal(combinedThoughtText(runs()[0].events), '先看文件');
  events.push(draft(4, 'tool-step', {text: '先看文件', phase: 'confirmed'}));
  events.push(turnEvent(5, 'tool_call', {tool: 'Read', tool_use_id: 'one', phase: 'item.started'}));
  events.push(turnEvent(6, 'tool_call', {tool_use_id: 'one', phase: 'item.completed'}));
  assert.equal(runs()[0].events[0].seq, 2);
  assert.equal(combinedThoughtText(runs()[0].events), '先看文件');
  assert.equal(turnPhase(snapshot(), true), 'thinking');
  events.push(draft(7, 'final-step', {text: '正式答复', delta: true}));
  assert.equal(combinedThoughtText(runs()[2].events), '正式答复');
  events.push(draft(8, 'final-step', {text: '', phase: 'discarded'}));
  events.push(turnEvent(9, 'message', {text: '正式答复', final: true}));
  assert.deepEqual(runs().map(run => run.kind), ['thought', 'tool']);
  assert.equal(combinedMessageText(snapshot().events), '正式答复');
});

test('DSH hook receives scoped reasoning increments before the assistant commits', () => {
  const listeners = new Map();
  const stdout = [];
  const source = readFileSync(new URL('../../../backend/app/adapters/dsh_live_stream.js', import.meta.url), 'utf8');
  const apply = runInNewContext(source.replace('export function apply', 'function apply') + '\napply', {
    process: {stdout: {write: line => stdout.push(JSON.parse(line))}},
  });
  apply({on(name, callback, options) { if (options?.global) listeners.set(name, callback); }});
  const parent = {session: {}};
  const subagent = {session: {}};
  listeners.get('agent/inbox/claimed')({agent: parent});
  const start = (agent, blockType) => listeners.get('agent/assistant-stream')({agent, frame: {
    type: 'chunk', chunk: {type: 'block-start', blockType}, attemptId: 3, revision: 0,
  }});
  const emit = (agent, text, revision) => listeners.get('agent/assistant-stream')({agent, frame: {
    type: 'chunk', chunk: {type: 'reasoning-delta', text}, attemptId: 3, revision,
  }});
  start(subagent, 'reasoning');
  start(parent, 'text');
  start(parent, 'reasoning');
  assert.deepEqual(stdout.map(event => event.type), ['workbench.thought_start']);
  stdout.length = 0;
  emit(parent, '先分析', 1);
  assert.deepEqual(stdout.map(event => event.text), ['先分析']);
  emit(subagent, '不是当前模型', 2);
  emit(parent, '再核对', 2);
  assert.deepEqual(stdout.map(event => [event.kind, event.text, event.revision]), [['thought', '先分析', 1], ['thought', '再核对', 2]]);
  stdout.length = 0;
  const text = (attemptId, value) => listeners.get('agent/assistant-stream')({agent: parent, frame: {
    type: 'chunk', attemptId, chunk: {type: 'text-delta', text: value},
  }});
  const commit = (...content) => listeners.get('session/event')(parent.session, {
    type: 'assistant/message', data: {message: {content}},
  });
  text('tool', 'First');
  assert.deepEqual(stdout, [{type: 'workbench.text_delta', attemptId: 'tool', text: 'First'}]);
  text('tool', ' step');
  commit({type: 'text', text: 'First step'}, {type: 'tool-call'});
  text('final', 'Done');
  commit({type: 'text', text: 'Done'});
  text('protocol', '`');
  text('protocol', '``json');
  commit({type: 'text', text: '```json'});
  text('marked', 'Confirmed.\n\n[[');
  text('marked', 'WORKBENCH_FINAL');
  text('marked', ']]\n## Result');
  text('marked', '\nAnswer');
  commit({type: 'text', text: 'Confirmed.\n\n[[WORKBENCH_FINAL]]\n## Result\nAnswer'});
  text('direct', '[[WORK');
  text('direct', 'BENCH_FINAL]]\r');
  text('direct', '\n第一段');
  text('direct', '\n\n');
  text('direct', '第二段');
  commit({type: 'text', text: '[[WORKBENCH_FINAL]]\r\n第一段\n\n第二段'});
  assert.deepEqual(stdout.slice(1), [
    {type: 'workbench.text_delta', attemptId: 'tool', text: ' step'},
    {type: 'workbench.text_settled', attemptId: 'tool', text: 'First step'},
    {type: 'workbench.text_delta', attemptId: 'final', text: 'Done'},
    {type: 'workbench.text_settled', attemptId: 'final', text: ''},
    {type: 'workbench.text_delta', attemptId: 'marked', text: 'Confirmed.\n\n'},
    {type: 'workbench.answer_delta', attemptId: 'marked', text: '## Result'},
    {type: 'workbench.answer_delta', attemptId: 'marked', text: '\nAnswer'},
    {type: 'workbench.text_settled', attemptId: 'marked', text: ''},
    {type: 'workbench.answer_delta', attemptId: 'direct', text: '第一段'},
    {type: 'workbench.answer_delta', attemptId: 'direct', text: '\n\n'},
    {type: 'workbench.answer_delta', attemptId: 'direct', text: '第二段'},
    {type: 'workbench.text_settled', attemptId: 'direct', text: ''},
  ]);
});

test('shows only a short result preview before opening an individual execution', () => {
  assert.equal(activityResultPreview({output: '测试通过\n完整日志'}), '测试通过…');
  assert.equal(activityResultPreview({output: '日志', error: '命令失败'}), '命令失败');
  assert.equal(activityResultPreview({output: 'x'.repeat(120)}), `${'x'.repeat(100)}…`);
  assert.equal(activityResultPreview({output: '{"status":"completed","tool":"open"}'}), '');
});

test('native thought deltas concatenate byte-for-byte without injected spacing', () => {
  const first = event(1, 'thought', '先分析 ');
  const second = event(2, 'thought', '\n再验证');
  first.payload.delta = true;
  second.payload.delta = true;
  assert.equal(combinedThoughtText([first, second]), '先分析 \n再验证');
});

test('one agent turn contains process and authoritative final in a single bubble', () => {
  const thought = event(1, 'thought', '分析');
  const progress = event(2, 'progress', '正在读取');
  const tool = event(3, 'tool_call');
  tool.payload = { type: 'Read', turn_id: 'turn-a' };
  const final = event(4, 'message', '完整结论');
  for (const item of [thought, progress, final]) item.payload.turn_id = 'turn-a';
  const items = agentTimeline([thought, progress, tool, final]);
  assert.equal(items.length, 1);
  assert.equal(items[0].kind, 'turn');
  assert.equal(items[0].turn.events.length, 4);
  assert.equal(items[0].turn.completed, true);
  assert.equal(combinedMessageText(items[0].turn.events), '完整结论');
});

test('authoritative final replaces message deltas instead of duplicating them', () => {
  const first = event(1, 'message', '你');
  const second = event(2, 'message', '好');
  const final = event(3, 'message', '你好');
  first.payload = { text: '你', delta: true, turn_id: 'turn-a' };
  second.payload = { text: '好', delta: true, turn_id: 'turn-a' };
  final.payload = { text: '你好', final: true, turn_id: 'turn-a' };
  const items = agentTimeline([first, second, final]);
  assert.equal(items.length, 1);
  assert.equal(combinedMessageText(items[0].turn.events), '你好');
  assert.equal(items[0].turn.completed, true);
});

test('keeps appended direct user messages in timeline order with safe attachment metadata', () => {
  const first = event(1, 'message', '第一轮');
  first.payload = { text: '第一轮', turn_id: 'direct-1', intervention: true, target_slot: 'Top' };
  const user = { seq: 2, slot: 'User', kind: 'user_message', created_at: '', payload: {
    text: '继续修正', target_slot: 'Top', intervention: true,
    attachments: [{ name: '需求.txt', size: 41 }],
  } };
  const second = event(3, 'message', '第二轮');
  second.payload = { text: '第二轮', turn_id: 'direct-2', intervention: true, target_slot: 'Top' };
  const items = agentTimeline([first, user, second]);
  assert.deepEqual(items.map(item => item.kind), ['turn', 'user', 'turn']);
  assert.equal(items[1].event.payload.text, '继续修正');
  assert.equal(items[1].event.payload.attachments[0].name, '需求.txt');
  assert.equal(items[0].turn.intervention, true);
  assert.equal(items[2].turn.intervention, true);
});

test('parallel workers on the same slot stay in separate turns', () => {
  const first = event(1, 'progress', 'worker one');
  const second = event(2, 'progress', 'worker two');
  first.payload = { text: 'worker one', turn_id: 'turn-1', worker_id: 'Top-T1' };
  second.payload = { text: 'worker two', turn_id: 'turn-2', worker_id: 'Top-T2' };
  const items = agentTimeline([first, second]);
  assert.equal(items.length, 2);
  assert.deepEqual(items.map(item => item.turn.workerId), ['Top-T1', 'Top-T2']);
});

function turnEvent(seq, kind, payload, worker_id = '') {
  return { ...event(seq, kind), payload: { turn_id: 'shared-turn', worker_id, ...payload } };
}

test('animates before the first delta, follows current activity, and stops on final or finish', () => {
  const events = [turnEvent(1, 'turn_lifecycle', { phase: 'started' })];
  const phase = (active = true) => turnPhase(agentTimeline(events)[0].turn, active);
  assert.equal(phase(), 'thinking');
  assert.equal(phase(false), null);
  events.push(turnEvent(2, 'tool_call', { type: 'Read' }));
  assert.equal(phase(), 'working');
  events.push(turnEvent(3, 'thought', { text: '检查结果', delta: true }));
  assert.equal(phase(), 'thinking');
  events.push(turnEvent(4, 'message', { text: '回复', delta: true }));
  assert.equal(phase(), 'responding');
  events.push(turnEvent(5, 'turn_lifecycle', { phase: 'finished' }));
  assert.equal(phase(), null);
  events.push(turnEvent(6, 'turn_lifecycle', { phase: 'started' }));
  assert.equal(phase(), 'thinking');
  events.push(turnEvent(7, 'message', { text: '回复完成', final: true }));
  assert.equal(phase(), null);
});

test('ending one parallel worker does not affect another and removes empty history', () => {
  const started = [turnEvent(1, 'turn_lifecycle', { phase: 'started' }, 'one'),
    turnEvent(2, 'turn_lifecycle', { phase: 'started' }, 'two')];
  const items = agentTimeline(started);
  assert.notEqual(items[0].id, items[1].id);
  assert.deepEqual(items.map(item => turnPhase(item.turn, true)), ['thinking', 'thinking']);
  const remaining = agentTimeline([...started, turnEvent(3, 'turn_lifecycle', { phase: 'finished' }, 'one')]);
  assert.deepEqual(remaining.map(item => item.turn.workerId), ['two']);
});

