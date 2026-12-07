import { useEffect, useState } from 'react';

const labels: Record<string, string> = {codex_cli: 'Codex 桌面', qoder: 'Qoder CN 桌面'};
type TaskSource = { task: string; workspace: string; harnesses: string[]; hasAttachments: boolean };
type Props = {
  api: (path: string, options?: RequestInit) => Promise<any>;
  defaultWorkspace: string; blocked: boolean; original?: TaskSource;
} & TaskSource;

export function NativeTask({api, defaultWorkspace, blocked, original, ...draft}: Props) {
  const [installed, setInstalled] = useState<string[]>([]);
  const [selection, setSelection] = useState('');
  const [source, setSource] = useState(draft.task.trim() || !original ? 'draft' : 'original');
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState('');
  const [lookup, setLookup] = useState('正在检查本机桌面入口…');
  useEffect(() => {
    let live = true;
    api('/api/native-tasks').then(result => {
      if (live) { setInstalled(result.harnesses); setLookup(''); }
    }).catch(error => { if (live) setLookup(String(error)); });
    return () => { live = false; };
  }, [api]);
  const {harnesses, workspace, task, hasAttachments} = source === 'original' && original ? original : draft;
  const choices = installed.filter(name => harnesses.includes(name));
  const harness = choices.includes(selection) ? selection : choices[0];
  const effectiveWorkspace = workspace.trim() || defaultWorkspace;
  const disabled = !harness || !effectiveWorkspace || !task.trim() || blocked || busy || hasAttachments;
  async function launch(mode: 'browser'|'computer') {
    if (disabled) return;
    const note = harness === 'qoder' ? '请先在 Qoder CN 中打开目标工作区的空白聊天；任务将插入当前草稿，不会切换项目。' : '将在该工作区打开独立的 Codex 聊天草稿。';
    if (!window.confirm(`${labels[harness]} · ${mode === 'browser' ? '内置浏览器' : '电脑控制'}\n${note}\n工作区：${effectiveWorkspace}\n\n${task}\n\n只转交任务和路径，使用桌面自己的模型与权限；请在原生界面核对后发送。`)) return;
    setBusy(true); setNotice('');
    try {
      await api('/api/native-tasks', {method: 'POST', body: JSON.stringify({confirm:true, harness, mode, task, workspace})});
      setNotice(`已请求打开${labels[harness]}草稿。请核对工作区并发送；操作、授权与结果均在原生界面。`);
    } catch (error) { setNotice(String(error)); } finally { setBusy(false); }
  }
  return <details className="guardrails path-settings"><summary>Harness 桌面交接</summary>
    {original && <div className="composer-options">
      <select aria-label="交接内容" value={source} disabled={busy} onChange={event => {setSource(event.target.value); setNotice('');}}>
        <option value="original">会话原任务</option>
        <option value="draft">当前输入框草稿</option>
      </select>
    </div>}
    {harness ? <div className="composer-options">
      <select aria-label="原生桌面应用" value={harness} onChange={event => {setSelection(event.target.value); setNotice('');}}>{choices.map(name => <option key={name} value={name}>{labels[name]}</option>)}</select>
      <button type="button" disabled={disabled} onClick={() => launch('browser')}>用内置浏览器</button>
      <button type="button" disabled={disabled} onClick={() => launch('computer')}>操作本机应用</button>
    </div> : <p>{lookup || '当前目标没有已接入的原生桌面入口。'}</p>}
    {harness && <p>{hasAttachments ? '含附件的内容不能直接交接；请改用不带附件的草稿。' : '只在桌面打开草稿，不会自动发送或在工作台同时执行。'}</p>}
    {notice && <p role="status">{notice}</p>}
  </details>;
}
