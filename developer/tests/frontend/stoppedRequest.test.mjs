import test from 'node:test';
import assert from 'node:assert/strict';
import { stoppedRequest } from '../../../frontend/src/stoppedRequest.ts';

const abort = seq => ({kind: 'abort', seq, payload: {}});
const message = (seq, text, target_slot, attachments = []) => ({kind: 'user_message', seq, payload: {text, target_slot, attachments}});
const stopped = {active: false, archived_at: null, state: 'ABORTED_PAUSED', task: '原始任务',
  initial_target_slot: null, events: [abort(1)], attachments: []};

test('only offers editing once the request is stopped, idle and not archived', () => {
  assert.equal(stoppedRequest({...stopped, active: true}), null);
  assert.equal(stoppedRequest({...stopped, state: 'DONE'}), null);
  assert.equal(stoppedRequest({...stopped, events: []}), null);
  assert.equal(stoppedRequest({...stopped, archived_at: 'archived'}), null);
});

test('preserves the initial target instead of treating an initial direct request as the main workflow', () => {
  assert.deepEqual(stoppedRequest(stopped), {text: '原始任务', target: 'main', seq: null, hasAttachments: false});
  assert.equal(stoppedRequest({...stopped, initial_target_slot: 'Low'}).target, 'Low');
  assert.equal(stoppedRequest({...stopped, initial_target_slot: undefined}), null);
});

test('edits the most recent stopped direct request, not the initial task or an older request', () => {
  const events = [abort(7), message(6, '第二条', 'Top', [{name: 'ref.md'}]), message(2, '第一条', 'Low'), abort(3)];
  assert.deepEqual(stoppedRequest({...stopped, events}), {text: '第二条', target: 'Top', seq: 6, hasAttachments: true});
  assert.equal(stoppedRequest({...stopped, events: [...events, message(8, '尚未停止', 'Low')]}), null);
});

test('editing a stopped main-flow resend uses the latest text and keeps the main target', () => {
  assert.deepEqual(stoppedRequest({...stopped, events: [abort(1), message(2, '重发的任务', null), abort(3)]}),
    {text: '重发的任务', target: 'main', seq: 2, hasAttachments: false});
});
