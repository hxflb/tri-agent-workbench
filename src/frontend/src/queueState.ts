export type MessageQueueState<Message extends {id: string}> = {
  messages: Message[];
  sending?: string;
  paused?: boolean;
  error?: string;
};

export function moveQueuedMessage<Message extends {id: string}>(queue: MessageQueueState<Message>, id: string, destination: string) {
  const from = queue.messages.findIndex(message => message.id === id);
  const to = queue.messages.findIndex(message => message.id === destination);
  if (from < 0 || to < 0 || from === to || queue.sending === id || queue.sending === destination) return queue;
  const messages = [...queue.messages];
  messages.splice(to, 0, ...messages.splice(from, 1));
  return {...queue, messages, error: from === 0 || to === 0 ? undefined : queue.error};
}

export function removeQueuedMessage<Message extends {id: string}>(queue: MessageQueueState<Message>, id: string) {
  if (queue.sending === id) return queue;
  return {...queue, messages: queue.messages.filter(message => message.id !== id),
    error: queue.messages[0]?.id === id ? undefined : queue.error};
}

export function queuedHead<Message extends {id: string}>(queue: MessageQueueState<Message> | undefined,
  session: {active: boolean; archived_at: string | null; pending: unknown[]; state: string}) {
  if (!queue || queue.paused || queue.error || queue.sending || session.active || session.archived_at ||
      session.pending.length || session.state === 'ABORTING' || session.state === 'WAIT_PERMISSION') return undefined;
  return queue.messages[0];
}

export function shouldEnqueue<Message extends {id: string}>(queue: MessageQueueState<Message> | undefined,
  session: {active: boolean; state: string}) {
  return session.active || Boolean(queue?.messages.length && !(queue.paused && session.state === 'ABORTED_PAUSED'));
}
