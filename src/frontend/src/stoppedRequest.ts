import type { ActivityEvent } from './activity';
import type { SendTarget, Slot } from './settings';

type StoppedRequest = { text: string; target: SendTarget; seq: number | null; hasAttachments: boolean };

export function stoppedRequest(session: {
  active: boolean; archived_at: string | null; state: string; task: string;
  initial_target_slot?: Slot | null; events: ActivityEvent[]; attachments: unknown[];
}): StoppedRequest | null {
  if (session.active || session.archived_at || session.state !== 'ABORTED_PAUSED') return null;

  let abortSeq = -1;
  let message: ActivityEvent | undefined;
  for (const event of session.events) {
    if (event.kind === 'abort') abortSeq = Math.max(abortSeq, event.seq);
    if (event.kind === 'user_message' && (!message || event.seq > message.seq)) message = event;
  }
  if (abortSeq < 0) return null;
  if (message) {
    const {text, target_slot: target, attachments} = message.payload;
    if (message.seq >= abortSeq || typeof text !== 'string' || !text.trim() ||
        (target !== null && target !== 'Top' && target !== 'Mid' && target !== 'Low')) return null;
    return {text, target: target ?? 'main', seq: message.seq, hasAttachments: Array.isArray(attachments) && attachments.length > 0};
  }
  if (session.initial_target_slot === undefined || !session.task.trim()) return null;
  return {text: session.task, target: session.initial_target_slot ?? 'main', seq: null, hasAttachments: !!session.attachments?.length};
}
