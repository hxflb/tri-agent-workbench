import { useLayoutEffect, useRef, type DragEvent } from 'react';

function TextPart({ text, index, label, change }: {
  text: string; index: number; label: string; change: (text: string) => void;
}) {
  const ref = useRef<HTMLSpanElement>(null);
  useLayoutEffect(() => {
    if (ref.current && ref.current.innerText !== text) ref.current.textContent = text;
  }, [text]);
  return <span ref={ref} className="prompt-text-part" data-part={index} contentEditable="plaintext-only"
    role="textbox" aria-multiline="true" aria-label={`${label} · 文字段 ${index / 2 + 1}`}
    onInput={event => change(event.currentTarget.innerText)} />;
}

export function PromptTokenEditor({ value, variables, label, change }: {
  value: string; variables: string[]; label: string; change: (value: string) => void;
}) {
  const dragged = useRef<number | null>(null);
  const marker = useRef<HTMLSpanElement>(null);
  const parts: string[] = [];
  let start = 0;
  for (const match of value.matchAll(/\{([A-Za-z_][A-Za-z_0-9]*)\}/g)) {
    if (!variables.includes(match[1])) continue;
    parts.push(value.slice(start, match.index), match[0]);
    start = match.index + match[0].length;
  }
  parts.push(value.slice(start));

  function landing(event: DragEvent<HTMLDivElement>) {
    const source = dragged.current;
    if (source === null) return;
    const editor = event.currentTarget;
    const caret = document.caretRangeFromPoint(event.clientX, event.clientY);
    const hit = caret?.startContainer;
    const near = hit instanceof Element ? hit : hit?.parentElement;
    const target = (event.target as HTMLElement).closest<HTMLElement>('[data-part]') ?? near?.closest<HTMLElement>('[data-part]');
    let index = target && editor.contains(target) ? Number(target.dataset.part) : parts.length - 1;
    let offset = parts[index].length;
    if (index === source) return;
    let rect: DOMRect;
    let right = false;
    if (index % 2 && target && editor.contains(target)) {
      const bounds = target.getBoundingClientRect();
      const before = event.clientX < bounds.left + bounds.width / 2;
      index += before ? -1 : 1;
      offset = before ? parts[index].length : 0;
      rect = bounds;
      right = !before;
    } else {
      const segment = editor.querySelector<HTMLElement>(`[data-part="${index}"]`)!;
      const range = document.createRange();
      range.selectNodeContents(segment);
      range.collapse(false);
      if (caret && segment.contains(caret.startContainer)) {
        const prefix = caret.cloneRange();
        prefix.setStart(segment, 0);
        offset = prefix.toString().length;
        range.setStart(caret.startContainer, caret.startOffset);
        range.collapse(true);
      }
      rect = range.getClientRects()[0] ?? segment.getBoundingClientRect();
    }
    return { index, offset, x: right ? rect.right : rect.left, y: rect.top, height: rect.height || 16 };
  }

  function drop(event: DragEvent<HTMLDivElement>) {
    event.preventDefault();
    const position = landing(event);
    const source = dragged.current;
    dragged.current = null;
    if (marker.current) marker.current.hidden = true;
    if (!position || source === null) return;
    const { index, offset } = position;
    parts[index] = parts[index].slice(0, offset) + parts[source] + parts[index].slice(offset);
    parts[source] = '';
    change(parts.join(''));
  }

  return <div role="group" aria-label={label} className="persona-input prompt-token-editor"
    onDragOver={event => {
      if (dragged.current === null || !marker.current) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = 'move';
      const point = landing(event);
      marker.current.hidden = !point;
      if (point) {
        const editor = event.currentTarget;
        const bounds = editor.getBoundingClientRect();
        Object.assign(marker.current.style, { left: `${point.x - bounds.left - editor.clientLeft + editor.scrollLeft}px`,
          top: `${point.y - bounds.top - editor.clientTop + editor.scrollTop}px`, height: `${point.height}px` });
      }
    }}
    onDragLeave={event => { if (!event.currentTarget.contains(event.relatedTarget as Node | null) && marker.current) marker.current.hidden = true; }}
    onDrop={drop}>
    {parts.map((text, index) => index % 2 ? <span key={index} data-part={index} className="prompt-token-card"
      draggable onDragStart={event => { dragged.current = index; event.dataTransfer.effectAllowed = 'move'; event.dataTransfer.setData('text/plain', text); }}
      onDragEnd={() => { dragged.current = null; if (marker.current) marker.current.hidden = true; }}>{text}</span> :
      <TextPart key={index} text={text} index={index} label={label} change={next => {
        parts[index] = next.slice(0, Math.max(0, 8000 - value.length + text.length));
        change(parts.join(''));
      }} />)}
    <span ref={marker} hidden aria-hidden="true" className="prompt-drop-caret" />
  </div>;
}
