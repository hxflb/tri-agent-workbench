import { useState } from 'react';
import { type MessageQueueState } from './queueState';
import { slotName, type SendTarget } from './settings';
import { FileLink, FileText } from './ConversationFiles';

export type QueuedMessage<File extends {name: string; path: string}> = {id: string; task: string; target: SendTarget; attachments: File[]};

export function MessageQueue<File extends {name: string; path: string}>({queue, onMove, onEdit, onDelete, onResume, editingDisabled}: {
  queue: MessageQueueState<QueuedMessage<File>>;
  onMove: (id: string, destination: string) => void;
  onEdit: (message: QueuedMessage<File>) => void;
  onDelete: (id: string) => void;
  onResume: () => void;
  editingDisabled: boolean;
}) {
  const [dragging, setDragging] = useState<string | null>(null);
  const [over, setOver] = useState<string | null>(null);
  const clearDrag = () => { setDragging(null); setOver(null); };
  const dragIndex = queue.messages.findIndex(message => message.id === dragging);
  return <section className="message-queue" aria-label="消息队列">
    <header><strong>消息队列 <span>· {queue.messages.length}</span></strong>
      {(queue.error || queue.paused) && <button type="button" onClick={onResume}>{queue.error ? '重试发送' : '继续发送'}</button>}
    </header>
    {queue.error ? <p role="alert">发送失败：{queue.error}</p> : queue.paused && <p>队列已暂停。</p>}
    <ol>{queue.messages.map((message, index) => {
      const sending = queue.sending === message.id;
      const previous = queue.messages[index - 1];
      const next = queue.messages[index + 1];
      return <li key={message.id} data-drop={over === message.id && dragIndex >= 0 && dragIndex !== index ? (dragIndex < index ? 'after' : 'before') : undefined}
        onDragOver={event => {
          if (!dragging || sending || queue.sending === dragging) return;
          event.preventDefault(); event.dataTransfer.dropEffect = 'move'; setOver(message.id);
        }} onDrop={event => {
          if (!dragging) return;
          event.preventDefault(); onMove(dragging, message.id); clearDrag();
        }}>
        <span className="queue-grip" aria-hidden="true" draggable={!sending && queue.messages.length > 1}
          onDragStart={event => {
            event.dataTransfer.effectAllowed = 'move';
            event.dataTransfer.setData('text/plain', message.id);
            setDragging(message.id);
          }} onDragEnd={clearDrag}>⠿</span>
        <div className="queue-content"><div title={message.task}><FileText text={message.task} /></div>
          <small title={message.attachments.map(file => file.name).join('、')}>
            {message.target === 'main' ? '主流程' : `@${slotName[message.target]}`}{message.attachments.length ? ` · ${message.attachments.length} 个附件` : ''}{sending ? ' · 正在发送' : ''}
          </small>
          {!!message.attachments.length && <div className="queue-file-links">{message.attachments.map(file =>
            <FileLink key={file.path} target={{path: file.path}}>{file.name}</FileLink>)}</div>}
        </div>
        {!sending && <div className="queue-actions">
          {queue.messages.length > 1 && <>
            <button type="button" aria-label={`上移第 ${index + 1} 条消息`} title="上移" disabled={!previous || previous.id === queue.sending} onClick={() => onMove(message.id, previous.id)}>↑</button>
            <button type="button" aria-label={`下移第 ${index + 1} 条消息`} title="下移" disabled={!next || next.id === queue.sending} onClick={() => onMove(message.id, next.id)}>↓</button>
          </>}
          <button type="button" aria-label={`撤回编辑第 ${index + 1} 条消息`} disabled={editingDisabled} onClick={() => onEdit(message)}>撤回编辑</button>
          <button type="button" aria-label={`删除第 ${index + 1} 条消息`} onClick={() => onDelete(message.id)}>删除</button>
        </div>}
      </li>;
    })}</ol>
  </section>;
}
