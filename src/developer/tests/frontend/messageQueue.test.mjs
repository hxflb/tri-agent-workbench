import test from 'node:test';
import assert from 'node:assert/strict';
import {moveQueuedMessage, queuedHead, removeQueuedMessage, shouldEnqueue} from '../../../frontend/src/queueState.ts';

const first = {id: 'first', task: '第一个问题', target: 'Top', attachments: []};
const second = {id: 'second', task: '带附件的后续问题', target: 'Low', attachments: [{name: 'report.txt', path: 'C:/work/report.txt'}]};
const third = {id: 'third', task: '最后一个问题', target: 'Top', attachments: []};
const queue = {messages: [first, second, third]};
const idle = {active: false, archived_at: null, pending: [], state: 'DONE'};

test('a fresh manual task bypasses the stopped queue without resuming it', () => {
  const stopped = {...idle, state: 'ABORTED_PAUSED'};
  const paused = {...queue, paused: true};
  assert.equal(shouldEnqueue(paused, stopped), false);
  assert.equal(queuedHead(paused, stopped), undefined);
  assert.equal(shouldEnqueue(paused, {...stopped, active: true}), true);
});

test('sends only the head and waits for the whole request and its approvals', () => {
  assert.equal(queuedHead(queue, idle), first);
  assert.equal(queuedHead(queue, {...idle, active: true}), undefined);
  assert.equal(queuedHead(queue, {...idle, pending: [{id: 'gate'}]}), undefined);
  assert.equal(queuedHead(queue, {...idle, state: 'ABORTING'}), undefined);
  assert.equal(queuedHead(queue, {...idle, archived_at: 'archived'}), undefined);
  assert.equal(queuedHead({...queue, sending: first.id}, idle), undefined);
  assert.equal(queuedHead({messages: [second, third]}, idle), second);
});

test('reordering sets the next head without losing text, target or attachments', () => {
  const reordered = moveQueuedMessage(queue, second.id, first.id);
  assert.deepEqual(reordered.messages, [second, first, third]);
  assert.equal(queuedHead(reordered, idle), second);
  assert.deepEqual(moveQueuedMessage(reordered, second.id, third.id).messages, [first, third, second]);
  assert.deepEqual(queue.messages, [first, second, third]);
});

test('deletion or withdrawal removes only the requested message and cannot affect a sending head', () => {
  const locked = {...queue, sending: first.id};
  assert.equal(removeQueuedMessage(locked, first.id), locked);
  assert.equal(moveQueuedMessage(locked, second.id, first.id), locked);
  assert.deepEqual(removeQueuedMessage(locked, second.id).messages, [first, third]);
});

test('stop and send errors retain the queue until resume, retry, or removal of the failed head', () => {
  const paused = {...queue, paused: true};
  assert.equal(queuedHead(paused, idle), undefined);
  assert.equal(queuedHead({...paused, paused: false}, {...idle, state: 'ABORTED_PAUSED'}), first);
  const failed = {...queue, error: 'network error'};
  assert.equal(queuedHead(failed, idle), undefined);
  assert.equal(queuedHead(removeQueuedMessage(failed, second.id), idle), undefined);
  assert.equal(queuedHead({...failed, error: undefined}, idle), first);
  assert.equal(queuedHead(removeQueuedMessage(failed, first.id), idle), second);
});
