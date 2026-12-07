import { useEffect, useState } from 'react';
import { slotDisplayName } from './settings';

type Action = {kind:'rewind'; label:string; slot?:string; native?:string};
const actionLabel = (action: Action) => action.slot
  ? action.label.replace(` · ${action.slot} /`, ` · ${slotDisplayName(action.slot)} /`)
  : action.label;
export function NativeActions({ session, state, active, api }: {session:string;state:string;active:boolean;api:(path:string, options?:RequestInit)=>Promise<any>}) {
  const [actions, setActions] = useState<Action[]>([]);
  const [notice, setNotice] = useState('');
  const [busy, setBusy] = useState(false);
  const path = `/api/sessions/${session}/native-actions`;
  useEffect(()=>{
    let live=true;
    setActions([]); setNotice('');
    api(path).then(value=>{if(live)setActions(value.actions.filter((action: {kind: string}) => action.kind === 'rewind'))}).catch(error=>{if(live)setNotice(String(error))});
    return ()=>{live=false};
  },[path,state,active,api]);
  async function open(action:Action) {
    const note = '在恢复的 Qoder 会话中输入 /rewind，核对文件检查点后再决定是否恢复。无检查点则不恢复。';
    if(!window.confirm(`${actionLabel(action)}？\n${note}`))return;
    setBusy(true);
    try { await api(path,{method:'POST',body:JSON.stringify({confirm:true,action})}); setNotice('已请求启动原生界面。'+note); }
    catch(error){setNotice(String(error))} finally {setBusy(false)}
  }
  if (!actions.length && !notice) return null;
  return <section className="guardrails" aria-label="Qoder 检查点"><strong>Qoder 检查点</strong>
    {actions.map(action=><button key={action.label} disabled={busy || active} onClick={()=>open(action)}>{actionLabel(action)}</button>)}
    {notice && <p role="status">{notice}</p>}
  </section>;
}
