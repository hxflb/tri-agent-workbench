function write(event) {
  process.stdout.write(`${JSON.stringify(event)}\n`);
}

const finalMarker = '[[WORKBENCH_FINAL]]';
const finalBoundary = /^[ \t]*\[\[WORKBENCH_FINAL\]\][ \t]*\r?\n/m;

function writeTextDelta(draft, text) {
  const emit = (type, value) => {
    if (value) write({ type, attemptId: draft.id, text: value });
  };
  if (draft.finalStarted) {
    emit('workbench.answer_delta', text);
    return;
  }
  const value = draft.pending + text;
  const prefix = draft.lineStart ? '' : 'x';
  const boundary = (prefix + value).match(finalBoundary);
  if (boundary) {
    draft.finalStarted = true;
    const index = boundary.index - prefix.length;
    emit('workbench.text_delta', value.slice(0, index));
    emit('workbench.answer_delta', value.slice(index + boundary[0].length));
    return;
  }
  const lineOffset = value.lastIndexOf('\n') + 1;
  const tail = value.slice(lineOffset);
  const candidate = tail.trimStart();
  const incomplete = (lineOffset > 0 || draft.lineStart) && tail.length < 128 &&
    (finalMarker.startsWith(candidate) || candidate.trimEnd() === finalMarker);
  draft.pending = incomplete ? tail : '';
  const visible = incomplete ? value.slice(0, lineOffset) : value;
  if (visible) draft.lineStart = visible.endsWith('\n');
  emit('workbench.text_delta', visible);
}

export function apply(ctx) {
  let rootAgent;
  let draft;
  ctx.on('agent/inbox/claimed', ({ agent }) => {
    rootAgent ??= agent;
  }, { global: true });
  ctx.on('agent/assistant-stream', ({ agent, frame }) => {
    if (!agent) return;
    rootAgent ??= agent;
    if (agent !== rootAgent) return;
    if (frame.type === 'end' && draft && draft.id === frame.attemptId) {
      if (draft.visible) write({ type: 'workbench.text_settled', attemptId: draft.id });
      draft = undefined;
    }
    if (frame.type !== 'chunk') return;
    const chunk = frame.chunk;
    if (chunk.type === 'text-delta' && chunk.text && frame.attemptId) {
      if (draft?.id !== frame.attemptId) {
        draft = { id: frame.attemptId, prefix: '', pending: '', lineStart: true, visible: false };
      }
      if (draft.hidden) return;
      const text = draft.visible ? chunk.text : draft.prefix + chunk.text;
      if (!draft.visible) {
        const trimmed = text.trimStart();
        if (!trimmed || trimmed === '`' || trimmed === '``' || finalMarker.startsWith(trimmed)) {
          draft.prefix = text.slice(-4096);
          return;
        }
        const startsWithFinal = trimmed.trimEnd() === finalMarker || trimmed.match(finalBoundary)?.index === 0;
        draft.hidden = !startsWithFinal && /^(?:\{|\[|```|<)/.test(trimmed);
        if (draft.hidden) return;
        draft.visible = true;
      }
      writeTextDelta(draft, text);
      return;
    }
    const starting = chunk.type === 'block-start' && chunk.blockType === 'reasoning';
    if (!starting && (chunk.type !== 'reasoning-delta' || !chunk.text)) return;
    write({
      type: starting ? 'workbench.thought_start' : 'workbench.live_delta',
      kind: 'thought',
      text: chunk.text,
      attemptId: frame.attemptId,
      revision: frame.revision,
    });
  }, { global: true });
  ctx.on('session/event', (session, event) => {
    if (session !== rootAgent?.session || event.type !== 'assistant/message') return;
    const blocks = event.data.message.content;
    const text = blocks.some((block) => block.type === 'tool-call')
      ? blocks.filter((block) => block.type === 'text' && block.text?.trim()).map((block) => block.text).join('\n\n')
      : '';
    if (draft?.visible) {
      write({ type: 'workbench.text_settled', attemptId: draft.id, text });
    } else if (text) {
      write({ type: 'workbench.tool_preamble', text });
    }
    draft = undefined;
  }, { global: true });
}
