import { useEffect, useState } from 'react';
import { FileLink } from './ConversationFiles';

const labels = { added: '新增', modified: '修改', deleted: '删除', unknown: '无法核实' };
type Change = { path: string; status: keyof typeof labels };
type Changes = { total: number; report: { files: Change[] } | null };

export function WorkspaceChanges({ id, active, revision, api }: {
  id: string; active: boolean; revision: number; api: (path: string) => Promise<Changes>;
}) {
  const [open, setOpen] = useState(false);
  const [selected, select] = useState(0);
  const [data, setData] = useState<Changes | null>(null);
  const [error, setError] = useState('');
  useEffect(() => {
    if (!open) return;
    let current = true;
    setError(''); setData(null);
    api(`/api/sessions/${id}/changes?number=${selected}`).then(value => {
      if (current) setData(value);
    }).catch(reason => { if (current) setError(String(reason)); });
    return () => { current = false; };
  }, [id, active, selected, revision, api, open]);
  const files = data?.report?.files ?? [];
  return <details className="thread-changes" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>本轮文件变更</summary>
    {open && <section className="change-panel" aria-label="文件变更详情">
      {error ? <p role="alert">{error}</p> : !data ? <p role="status">加载中…</p> : !data.total ? <p>暂无已完成的轮次。</p> : <>
        <label className="change-round">对话轮次 <select value={selected} onChange={event => select(Number(event.target.value))}>
          <option value={0}>最近完成 · 第 {data.total} 轮</option>
          {Array.from({ length: data.total }, (_, index) => data.total - index).map(round =>
            <option key={round} value={round}>第 {round} 轮</option>)}
        </select></label>
        {files.length ? <ul className="change-files" aria-label="变更文件">
          {files.map(file => <li key={file.path}><span>{labels[file.status]}</span>{file.status === 'deleted' ? <span>{file.path}</span>
            : <FileLink target={{path: file.path}}>{file.path}</FileLink>}</li>)}
        </ul> : <p>无已记录的文件变更。</p>}
      </>}
    </section>}
  </details>;
}
