export type ActivityEvent = {
  seq: number;
  slot: string;
  kind: string;
  payload: Record<string, any>;
  created_at: string;
};

export type ActivityRun =
  | { kind: 'thought' | 'progress'; events: ActivityEvent[] }
  | { kind: 'tool'; events: ActivityEvent[]; entries: ActivityEntry[]; group: 'command' | 'tool' };

export function toolCallFailed(payload: ActivityEvent['payload']): boolean {
  return payload.status === 'failed' || payload.status === 'error' || payload.is_error === true ||
    (typeof payload.exit_code === 'number' && payload.exit_code !== 0);
}

export function failedToolCount(events: ActivityEvent[]): number {
  return events.filter(event => event.kind === 'tool_call' && toolCallFailed(event.payload)).length;
}

export type ActivityEntry = { start: ActivityEvent; end?: ActivityEvent };

export function activityPayload({ start, end }: ActivityEntry): ActivityEvent['payload'] {
  const payload = { ...start.payload, ...end?.payload };
  if (end && (!end.payload.type || ['tool_result', 'tool_end'].includes(end.payload.type))) {
    payload.type = start.payload.type ?? end.payload.type;
  }
  return payload;
}

export function toolCallFinished(payload: ActivityEvent['payload']): boolean {
  return payload.phase === 'item.completed' || payload.status === 'completed' ||
    toolCallFailed(payload) || typeof payload.exit_code === 'number';
}

export function isCommandActivity(payload: ActivityEvent['payload']): boolean {
  return (typeof payload.command === 'string' && Boolean(payload.command.trim())) ||
    ['command_execution', 'commandExecution', 'Bash'].includes(payload.type);
}

export function activityState(payload: ActivityEvent['payload'], live: boolean) {
  return toolCallFailed(payload) ? 'failed' : toolCallFinished(payload) ? 'completed' : live ? 'running' : 'unreported';
}

export function activityCounts(entries: ActivityEntry[], live: boolean) {
  const counts = { running: 0, completed: 0, failed: 0, unreported: 0 };
  for (const entry of entries) counts[activityState(activityPayload(entry), live)]++;
  return counts;
}

export function pairActivities(events: ActivityEvent[]): ActivityEntry[] {
  const entries: ActivityEntry[] = [];
  const identified = new Map<string, ActivityEntry>();
  const pending = new Map<string, ActivityEntry[]>();
  for (const event of events) {
    if (event.kind !== 'tool_call') continue;
    const { tool_use_id, callId, type, tool, server, command } = event.payload;
    const id = tool_use_id || callId;
    const finished = toolCallFinished(event.payload);
    if (id) {
      const key = String(id);
      const existing = identified.get(key);
      if (!existing) {
        const entry = { start: event };
        entries.push(entry);
        identified.set(key, entry);
      } else if (finished) {
        existing.end = existing.end ? { ...event, payload: { ...existing.end.payload, ...event.payload } } : event;
      } else if (!toolCallFinished(existing.start.payload)) {
        existing.start = { ...existing.start, payload: { ...existing.start.payload, ...event.payload } };
      }
      continue;
    }
    const key = JSON.stringify([type, tool, server, command]);
    const queue = pending.get(key) || [];
    if (finished && queue.length) {
      queue.shift()!.end = event;
      if (!queue.length) pending.delete(key);
    } else {
      const entry = { start: event };
      entries.push(entry);
      if (event.payload.phase === 'item.started' && !finished) {
        pending.set(key, [...queue, entry]);
      }
    }
  }
  return entries;
}

export function activityOutput(output: unknown): string {
  if (typeof output !== 'string') return '';
  try {
    const metadata = JSON.parse(output);
    if (metadata && typeof metadata.status === 'string' &&
        (typeof metadata.tool === 'string' || typeof metadata.server === 'string') &&
        Object.keys(metadata).every(key => ['status', 'server', 'tool'].includes(key))) return '';
  } catch { return output; }
  return output;
}

export function activityResultPreview(payload: ActivityEvent['payload']): string {
  const error = typeof payload.error === 'string' ? payload.error.trim() : '';
  const result = error || activityOutput(payload.output).trim();
  const firstLine = result.split(/\r?\n/, 1)[0];
  const limit = 100;
  return firstLine.length > limit || firstLine.length < result.length ? `${firstLine.slice(0, limit)}…` : firstLine;
}

export type AgentTurn = {
  id: string;
  slot: string;
  workerId: string;
  turnId: string;
  events: ActivityEvent[];
  completed: boolean;
  intervention: boolean;
  runningSince: number | null;
  startedAt: string;
  finishedAt: string;
  modelOverride?: string;
};

export type TurnPhase = 'thinking' | 'working' | 'responding';

export function reasoningSeconds(turn: AgentTurn, phase: TurnPhase | null, now: number): number | null {
  const start = Date.parse(turn.startedAt || turn.events[0]?.created_at);
  if (!Number.isFinite(start)) return null;
  const firstReply = turn.events.find(event => event.kind === 'message');
  const lastEvent = turn.events[turn.events.length - 1];
  const end = firstReply?.created_at || turn.finishedAt || (!phase ? lastEvent?.created_at : '');
  const stop = end ? Date.parse(end) : phase ? now : start;
  return Math.max(0, Math.floor(((Number.isFinite(stop) ? stop : start) - start) / 1000));
}

export function turnPhase(turn: AgentTurn, canAnimate: boolean): TurnPhase | null {
  if (!canAnimate || turn.runningSince === null || turn.completed) return null;
  const latest = latestActivity(turn.events);
  if (latest && latest.seq > turn.runningSince) {
    if (latest.kind === 'message') return 'responding';
    if (latest.kind === 'progress') return 'working';
    if (latest.kind === 'tool_call') {
      const entry = pairActivities(turn.events).find(item => item.start.seq === latest.seq);
      if (!entry || !toolCallFinished(activityPayload(entry))) return 'working';
    }
  }
  return 'thinking';
}

export function latestActivity(events: ActivityEvent[]) {
  const settled = new Set(pairActivities(events).filter(entry => entry.end).map(entry => entry.end!.seq));
  for (let index = events.length - 1; index >= 0; index--) {
    if (!settled.has(events[index].seq)) return events[index];
  }
}

export type HandoffReview = { reviewer: string; verdict: 'approved' | 'changes_requested' | 'terminated'; evaluation: string };

export type AgentTimelineItem =
  | { id: string; kind: 'turn'; turn: AgentTurn }
  | { id: string; kind: 'user'; event: ActivityEvent }
  | { id: string; kind: 'handoff'; event: ActivityEvent; status?: string }
  | { id: string; kind: 'review'; event: ActivityEvent; reviewer: string; review?: HandoffReview }
  | { id: string; kind: 'error'; slot: string; event: ActivityEvent };

export function activityRuns(events: ActivityEvent[]): ActivityRun[] {
  const runs: ActivityRun[] = [];
  const entries = new Map(pairActivities(events).map(entry => [entry.start.seq, entry]));
  for (const event of events) {
    const previous = runs[runs.length - 1];
    if (event.kind === 'tool_call') {
      const entry = entries.get(event.seq);
      if (!entry) continue;
      const payload = entry.start.payload;
      const group = isCommandActivity(payload) ? 'command' : 'tool';
      if (previous?.kind === 'tool' && previous.group === group) {
        previous.events.push(event);
        previous.entries.push(entry);
      } else runs.push({ kind: 'tool', group, entries: [entry], events: [event] });
    } else if (event.kind === 'thought') {
      if (previous?.kind === 'thought' && isDshText(previous.events[0]) === isDshText(event)) previous.events.push(event);
      else runs.push({kind: 'thought', events: [event]});
    } else if (event.kind === 'progress') runs.push({kind: 'progress', events: [event]});
  }
  return runs;
}

export function isDshText(event: ActivityEvent) {
  return event.kind === 'thought' && event.payload.source === 'dsh_text';
}

function settleDshText(events: ActivityEvent[]) {
  const settled = new Map<string, ActivityEvent>();
  for (const event of events) {
    if (isDshText(event) && (event.payload.phase === 'confirmed' || event.payload.phase === 'discarded')) {
      settled.set(event.payload.item_id, event);
    }
  }
  if (!settled.size) return events;
  const emitted = new Set<string>();
  return events.flatMap(event => {
    const id = event.payload.item_id;
    const settlement = isDshText(event) && settled.get(id);
    if (!settlement) return [event];
    if (emitted.has(id) || settlement.payload.phase === 'discarded') return [];
    emitted.add(id);
    return [{ ...event, payload: settlement.payload }];
  });
}

export function combinedThoughtText(events: ActivityEvent[]) {
  let text = '';
  let previousDelta = false;
  for (const event of events) {
    const value = typeof event.payload.text === 'string' ? event.payload.text : '';
    if (event.payload.delta === true) {
      if (text && !previousDelta && !text.endsWith('\n\n')) text += '\n\n';
      text += value;
      previousDelta = true;
      continue;
    }
    const block = value.trim();
    if (!block) continue;
    if (text && !text.endsWith('\n\n')) text += '\n\n';
    text += block;
    previousDelta = false;
  }
  return text;
}

export function combinedMessageText(events: ActivityEvent[]) {
  let text = '';
  for (const event of events) {
    if (event.kind !== 'message' || typeof event.payload.text !== 'string') continue;
    if (event.payload.delta === true) text += event.payload.text;
    else text = event.payload.text;
  }
  return text;
}

function hasActivityContent(event: ActivityEvent) {
  if (event.kind === 'thought' || event.kind === 'progress') {
    if (event.kind === 'thought' && (event.payload.phase === 'started' || isDshText(event))) return true;
    if (event.kind === 'thought' && event.payload.delta === true && typeof event.payload.text === 'string') {
      return event.payload.text.length > 0;
    }
    const text = typeof event.payload.text === 'string' ? event.payload.text.trim() : '';
    return Boolean(text) && (event.kind !== 'progress' ||
      (text !== event.payload.phase && !['turn_start', 'turn_end', 'step_start', 'step_end'].includes(text)));
  }
  const payload = event.payload;
  return Boolean(payload.tool || payload.tool_use_id || payload.command || payload.output || payload.text || payload.changes || payload.images?.length ||
    (payload.type && payload.type !== 'error'));
}

export function agentTimeline(events: ActivityEvent[]): AgentTimelineItem[] {
  const items: AgentTimelineItem[] = [];
  const turns = new Map<string, AgentTurn>();
  const handoffs = new Map<string, Extract<AgentTimelineItem, {kind: 'handoff'}>>();
  const reviews = new Map<string, Extract<AgentTimelineItem, {kind: 'review'}>>();
  for (const event of events) {
    if (event.kind === 'handoff_prompt' && typeof event.payload.prompt_id === 'string' && typeof event.payload.prompt === 'string') {
      const item = {id: `handoff-${event.payload.prompt_id}`, kind: 'handoff' as const, event};
      handoffs.set(event.payload.prompt_id, item);
      items.push(item);
      continue;
    }
    if (event.kind === 'handoff_prompt_closed') {
      const handoff = handoffs.get(event.payload.prompt_id);
      if (handoff) handoff.status = event.payload.status;
      continue;
    }
    if (event.kind === 'handoff_review_ready' || event.kind === 'handoff_review') {
      const {prompt_id, reviewer, verdict, evaluation} = event.payload;
      const handoff = handoffs.get(prompt_id);
      if (handoff?.status === 'finished') {
        const current = reviews.get(prompt_id);
        if (event.kind === 'handoff_review_ready' && !current) {
          const item = {id: `review-${prompt_id}`, kind: 'review' as const, event, reviewer: handoff.event.payload.from_slot};
          reviews.set(prompt_id, item);
          items.push(item);
        } else if (event.kind === 'handoff_review' && current && !current.review && reviewer === current.reviewer &&
            (verdict === 'approved' || verdict === 'changes_requested' || verdict === 'terminated') && typeof evaluation === 'string' && evaluation.trim()) {
          current.review = {reviewer, verdict, evaluation};
          current.event = event;
        }
      }
      continue;
    }
    if (event.kind === 'user_message' && event.slot === 'User' && typeof event.payload.text === 'string') {
      items.push({ id: `user-${event.seq}`, kind: 'user', event });
      continue;
    }
    if (event.kind === 'error') {
      items.push({ id: String(event.seq), kind: 'error', slot: 'System', event });
      continue;
    }
    const isMessage = event.kind === 'message';
    const isActivity = event.kind === 'thought' || event.kind === 'progress' || event.kind === 'tool_call';
    const isLifecycle = event.kind === 'turn_lifecycle' && typeof event.payload.turn_id === 'string' &&
      Boolean(event.payload.turn_id) && (event.payload.phase === 'started' || event.payload.phase === 'finished');
    if ((!isMessage && !isActivity && !isLifecycle) || (isActivity && !hasActivityContent(event)) ||
        (isMessage && typeof event.payload.text !== 'string')) continue;
    const workerId = typeof event.payload.worker_id === 'string' ? event.payload.worker_id : '';
    const turnId = typeof event.payload.turn_id === 'string' ? event.payload.turn_id : '';
    const key = turnId ? `${event.slot}\0${workerId}\0${turnId}` : '';
    let turn = key ? turns.get(key) : undefined;
    if (!turn && !key) {
      const previous = items[items.length - 1];
      if (previous?.kind === 'turn' && previous.turn.slot === event.slot &&
          previous.turn.workerId === workerId && !previous.turn.completed) turn = previous.turn;
    }
    if (!turn) {
      turn = {
        id: turnId || `legacy-${event.seq}`, slot: event.slot, workerId, turnId,
        events: [], completed: false, intervention: false, runningSince: null, startedAt: '', finishedAt: '',
      };
      items.push({ id: key || turn.id, kind: 'turn', turn });
      if (key) turns.set(key, turn);
    }
    if (event.payload.intervention === true) turn.intervention = true;
    if (isLifecycle) {
      if (event.payload.phase === 'started') {
        turn.runningSince = event.seq;
        turn.startedAt ||= event.created_at;
        if (typeof event.payload.model_override === 'string') turn.modelOverride = event.payload.model_override;
      } else {
        turn.runningSince = null;
        turn.finishedAt = event.created_at;
      }
      continue;
    }
    turn.events.push(event);
    if (isMessage && event.payload.delta !== true) turn.completed = true;
  }
  for (const turn of turns.values()) turn.events = settleDshText(turn.events);
  return items.filter(item => item.kind !== 'turn' || item.turn.runningSince !== null || item.turn.events.length > 0);
}
