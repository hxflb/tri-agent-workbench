import { useEffect, useState } from 'react';
import { FileLink } from './ConversationFiles';
import { ConsoleGlyph } from './ConsoleGlyph';

export function TurnPanelSummary({ title, icon }: { title: string; icon?: 'changes' | 'check' }) {
  return <summary className="turn-panel-summary">
    {icon && <span className="turn-panel-icon" data-icon={icon}><ConsoleGlyph name={icon} /></span>}
    <span className="turn-panel-title">{title}</span>
    <span className="turn-panel-arrow"><ConsoleGlyph name="next" /></span>
  </summary>;
}

const labels = { added: '新增', modified: '修改', deleted: '删除', unknown: '无法核实' };
type Change = { path: string; status: keyof typeof labels };
type Changes = { total: number; report: { files: Change[] } | null };

export function WorkspaceChanges({ id, api }: {
  id: string; api: (path: string) => Promise<Changes>;
}) {
  const [open, setOpen] = useState(false);
  const [selected, select] = useState(0);
  const [latest, setLatest] = useState<Changes | null>(null);
  const [data, setData] = useState<Changes | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    let current = true;
    api(`/api/sessions/${id}/changes?number=0`).then(value => {
      if (current) setLatest(value);
    }).catch(() => { if (current) setLatest(null); });
    return () => { current = false; };
  }, [id, api]);
  useEffect(() => {
    if (!open || !selected) return;
    let current = true;
    setError(''); setData(null);
    api(`/api/sessions/${id}/changes?number=${selected}`).then(value => {
      if (current) setData(value);
    }).catch(reason => { if (current) setError(String(reason)); });
    return () => { current = false; };
  }, [id, selected, api, open]);
  if (!latest?.report?.files.length) return null;
  const files = (selected ? data : latest)?.report?.files ?? [];
  return <details className="thread-changes" onToggle={event => setOpen(event.currentTarget.open)}>
    <TurnPanelSummary title="本轮文件变更" icon="changes" />
    {open && <section className="change-panel" aria-label="文件变更详情">
        <label className="change-round">对话轮次 <select value={selected} onChange={event => select(Number(event.target.value))}>
          <option value={0}>最近完成 · 第 {latest.total} 轮</option>
          {Array.from({ length: latest.total }, (_, index) => latest.total - index).map(round =>
            <option key={round} value={round}>第 {round} 轮</option>)}
        </select></label>
        {selected && error ? <p role="alert">{error}</p> : selected && !data ? <p role="status">加载中…</p> : files.length ? <ul className="change-files" aria-label="变更文件">
          {files.map(file => <li key={file.path}><span className="change-status" data-status={file.status}>{labels[file.status]}</span>{file.status === 'deleted' ? <span>{file.path}</span>
            : <FileLink target={{path: file.path}}>{file.path}</FileLink>}</li>)}
        </ul> : <p>无已记录的文件变更。</p>}
    </section>}
  </details>;
}
