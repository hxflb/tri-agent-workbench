import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react';
import { ConsoleGlyph } from './ConsoleGlyph';
import { ComposerTooltips } from './ComposerTooltips';

type Harness = {id:string;binary:string|null;managed:boolean;version:string|null;registered:boolean};
export type LocalLogin = { logged_in: boolean; installed: boolean; source: string; failed?: boolean };
type Props = {
  api: (path: string, options?: RequestInit) => Promise<any>;
  logins: Record<string, LocalLogin | undefined>;
  checkLogin: (harness: string) => Promise<void>;
};
const names:Record<string,string>={codex_cli:'Codex',qoder:'Qoder CN',dsh:'DeepSeek Harness',openai_compat:'OpenAI 兼容 HTTP'};
const icons:Record<string,string>={codex_cli:'openai',qoder:'qoder',dsh:'deepseek-color'};
export const localLoginHarnesses = Object.keys(icons);
function loginLabel(status: LocalLogin | undefined) {
  if (!status) return '检测中…';
  if (status.failed) return '检测失败';
  const { installed, logged_in, source } = status;
  if (!installed) return '未检测到 CLI';
  if (!logged_in) return '未登录';
  if (source === 'native') return '原生登录';
  if (source === 'ccswitch') return 'CC Switch';
  return '已登录 · 来源未知';
}
const actions={install:'安装 / 修复托管 CLI',uninstall:'卸载托管 CLI',register:'注册项目 MCP',unregister:'注销项目 MCP',check:'检查 MCP 连通性'};
type Action = keyof typeof actions;
type Operation = { id: string; action: Action };
type InstallProgress = { stage: 'preparing' | 'downloading' | 'installing' | 'verifying' | 'applying'; downloaded: number; total: number | null };
type Activity = { phase: 'running'; operation: Operation; started: number; progressId?: string }
  | { phase: 'success' | 'error'; operation: Operation; message: string };
const installStages = { preparing: '正在解析安装包', downloading: '正在下载安装包', installing: '正在解包安装', verifying: '正在校验 CLI 版本', applying: '正在替换托管安装' };
const operationTitle = ({ id, action }: Operation) => `${names[id] || id} · ${actions[action]}`;
const actionHelp: Record<Action, string> = {
  install: '下载并自检固定版本的 CLI，自检通过后才替换托管安装。下载时间取决于网络。',
  uninstall: '移除工作台管理的 CLI 安装。',
  register: '检查 MCP 服务并为工作台发起的回合启用项目 MCP。',
  unregister: '为工作台发起的回合停用项目 MCP。',
  check: '检查 MCP 服务握手和工具发现，不会运行模型。',
};

function MaintenanceConfirm({ operation, onCancel, onConfirm }: { operation: Operation; onCancel: () => void; onConfirm: () => void }) {
  const id = useId();
  const dialogRef = useRef<HTMLDialogElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const dialog = dialogRef.current!;
    dialog.showModal();
    cancelRef.current?.focus();
    return () => dialog.close();
  }, []);
  return <dialog ref={dialogRef} className="session-delete-dialog" aria-labelledby={`${id}-title`}
    aria-describedby={`${id}-scope ${id}-description`} onCancel={event => { event.preventDefault(); onCancel(); }}>
    <h2 id={`${id}-title`}>确认{actions[operation.action]}？</h2>
    <p id={`${id}-scope`} className="session-delete-title">{names[operation.id] || operation.id}</p>
    <p id={`${id}-description`}>{actionHelp[operation.action]}不会删除外部安装、账号或会话，也不会更改全局 MCP 配置。</p>
    <div className="session-delete-actions">
      <button type="button" ref={cancelRef} onClick={onCancel}>取消</button>
      <button type="button" className={operation.action === 'uninstall' ? 'danger-button' : 'primary'} onClick={onConfirm}>确认执行</button>
    </div>
  </dialog>;
}

function ElapsedTime({ started }: { started: number }) {
  const [seconds, setSeconds] = useState(0);
  useEffect(() => {
    const timer = window.setInterval(() => setSeconds(Math.floor((performance.now() - started) / 1000)), 1000);
    return () => window.clearInterval(timer);
  }, [started]);
  return <span className="maintenance-elapsed">已用 {Math.floor(seconds / 60)}:{String(seconds % 60).padStart(2, '0')}</span>;
}

function MaintenanceProgress({ api, activity }: { api: Props['api']; activity: Extract<Activity, { phase: 'running' }> }) {
  const [progress, setProgress] = useState<InstallProgress | null>(null);
  const progressId = activity.progressId;
  useEffect(() => {
    if (!progressId) return;
    let active = true;
    let timer: number;
    async function poll() {
      const controller = new AbortController();
      request = controller;
      try {
        const response = await api(`/api/maintenance/progress/${progressId}`, { signal: controller.signal });
        if (active && response.progress) setProgress(response.progress);
      } catch {
        if (active) setProgress(null);
      } finally {
        if (active) timer = window.setTimeout(() => void poll(), 250);
      }
    }
    let request: AbortController;
    void poll();
    return () => { active = false; request.abort(); window.clearTimeout(timer); };
  }, [api, progressId]);
  const stage = progress?.stage ?? (progressId ? 'preparing' : undefined);
  const percentage = stage === 'downloading' && progress?.total ? Math.min(100, progress.downloaded * 100 / progress.total) : undefined;
  return <div className="maintenance-progress">
    {stage && <div className="maintenance-progress-label"><span>{installStages[stage]}</span>
      {percentage !== undefined && <strong>{Math.floor(percentage)}%</strong>}
      {stage === 'downloading' && percentage === undefined && progress && <span>已下载 {(progress.downloaded / 1048576).toFixed(1)} MiB</span>}
    </div>}
    <div className="maintenance-progress-track">
      <div className={`maintenance-progress-bar ${percentage === undefined ? 'indeterminate' : 'determinate'}`}
        role="progressbar" aria-label={stage ? installStages[stage] : `${operationTitle(activity.operation)}执行进度`}
        aria-valuenow={percentage === undefined ? undefined : Math.floor(percentage)}>
        <span style={percentage === undefined ? undefined : { transform: `scaleX(${percentage / 100})` }} />
      </div>
      <ElapsedTime started={activity.started} />
    </div>
  </div>;
}

export function Maintenance({api, logins, checkLogin}:Props){
  const [rows, setRows] = useState<Harness[] | null>(null);
  const [loadError, setLoadError] = useState('');
  const [pending, setPending] = useState<Operation | null>(null);
  const [activity, setActivity] = useState<Activity | null>(null);
  const [revealErrors, setRevealErrors] = useState<Partial<Record<string, string>>>({});
  const busy = activity?.phase === 'running';
  useEffect(() => {
    if (activity?.phase !== 'success') return;
    const timer = window.setTimeout(() => {
      setActivity(current => current === activity ? null : current);
    }, 3000);
    return () => window.clearTimeout(timer);
  }, [activity]);
  useEffect(() => {
    let live = true;
    api('/api/maintenance').then(({ harnesses }: { harnesses: Harness[] }) => {
      if (!live) return;
      setRows(harnesses);
    }).catch(error => { if (live) setLoadError(String(error)); });
    return () => { live = false; };
  }, [api]);
  async function revealCli(id: string) {
    setRevealErrors(previous => ({ ...previous, [id]: undefined }));
    try {
      await api(`/api/maintenance/${id}/reveal-cli`, { method: 'POST' });
    } catch (error) {
      setRevealErrors(previous => ({ ...previous, [id]: error instanceof Error ? error.message : String(error) }));
    }
  }
  async function run(operation: Operation) {
    if (busy) return;
    const { id, action } = operation;
    const progressId = action === 'install' ? Array.from(crypto.getRandomValues(new Uint8Array(16)),
      byte => byte.toString(16).padStart(2, '0')).join('') : undefined;
    setPending(null);
    setActivity({ phase: 'running', operation, started: performance.now(), progressId });
    try {
      const data = await api(`/api/maintenance/${id}/${action}`, { method: 'POST', body: JSON.stringify({ confirm: true, operation_id: progressId }) });
      setRows(data.harnesses);
      if (action === 'install' || action === 'uninstall') {
        setRevealErrors(previous => ({ ...previous, [id]: undefined }));
        void checkLogin(id);
      }
      setActivity({ phase: 'success', operation, message: action === 'check' ? '项目 MCP 服务握手与工具发现通过。' : '列表已刷新，可查看最新状态。' });
    } catch (error) {
      setActivity({ phase: 'error', operation, message: error instanceof Error ? error.message : String(error) });
    }
  }
  return <section className="tools-settings maintenance-settings" aria-labelledby="maintenance-heading">
    <h2 id="maintenance-heading">修复与初始化</h2>
    <p>安装使用固定版本，自检通过后才替换。项目 MCP 注册只影响工作台发起的回合，使用右栏仍需会话授权。</p>
    {loadError ? <p className="error-line" role="alert">读取维护状态失败：{loadError}</p> : !rows && <p role="status">正在读取维护状态…</p>}
    {activity && <div className="maintenance-notice" data-phase={activity.phase}>
      <div role={activity.phase === 'error' ? 'alert' : 'status'}>
        <div className="maintenance-progress-heading">
          <strong>{operationTitle(activity.operation)}</strong>
          <span className="maintenance-progress-state">{activity.phase === 'running' ? '执行中' : activity.phase === 'success' ? '已完成' : '失败'}</span>
        </div>
        <p>{activity.phase === 'running' ? actionHelp[activity.operation.action] : activity.message}</p>
      </div>
      {activity.phase === 'running' && <MaintenanceProgress api={api} activity={activity} />}
    </div>}
    {rows && <ComposerTooltips as="ul" className="maintenance-list">{rows.map(row => {
      const name = names[row.id] || row.id;
      const hasLogin = Object.hasOwn(icons, row.id);
      const loginStatus = logins[row.id];
      const checkingLogin = hasLogin && !loginStatus;
      const actionGroup = (label: string, items: Action[]) => <div className="maintenance-action-group" role="group" aria-label={`${name} ${label}`}>
        {items.map(action => <button key={action} type="button" data-tooltip={actions[action]} aria-label={`${name}：${actions[action]}`}
          disabled={!!busy || (checkingLogin && (action === 'install' || action === 'uninstall')) || (action==='uninstall'&&!row.managed) || (action==='unregister'&&!row.registered)}
          onClick={() => action === 'check' ? void run({ id: row.id, action }) : setPending({ id: row.id, action })}><ConsoleGlyph name={action} /></button>)}
      </div>;
      return <li className="maintenance-row" key={row.id}>
        <div className="maintenance-identity">
          <span className={`maintenance-icon${icons[row.id] ? ' branded' : ''}`} aria-hidden="true">
            {icons[row.id] ? <img src={`/provider-icons/${icons[row.id]}.svg`} alt="" /> : <ConsoleGlyph name="tools" />}
          </span>
          <div>
            <div className="maintenance-title">
              <strong>{name}</strong>
              <div className="maintenance-badges">
                <span className={`status-badge${row.registered ? ' running' : ''}`}>MCP {row.registered ? '已启用' : '未启用'}</span>
                {hasLogin && <span className={`status-badge${loginStatus?.logged_in ? ' running' : ''}`} role="status" aria-label={`${name} 登录状态`}>
                  <span>{loginLabel(loginStatus)}</span>
                </span>}
              </div>
            </div>
            <div className="maintenance-meta">
              {row.version ? `${row.managed ? '工作台托管' : row.binary ? '外部 CLI' : '未检测到 CLI'} · 托管目标 ${row.version}` : 'HTTP 连接 · 工作台代理 MCP'}
            </div>
          </div>
        </div>
        <div className="maintenance-actions">
          {hasLogin && <div className="maintenance-action-group">
            <button type="button" data-tooltip="重新检测本机登录" aria-label={`${name}：重新检测本机登录`} disabled={!!busy || checkingLogin}
              onClick={() => void checkLogin(row.id)}><ConsoleGlyph name="refresh" /></button>
          </div>}
          {row.version && actionGroup('CLI 操作', ['install','uninstall'])}
          {actionGroup('MCP 操作', ['register','unregister','check'])}
        </div>
        {row.binary && <div className="maintenance-meta maintenance-path-line">
          <button type="button" className="maintenance-cli-path" data-tooltip="在文件资源管理器中显示"
            disabled={!!busy} onClick={() => void revealCli(row.id)}>{row.binary}</button>
          {revealErrors[row.id] && <div className="error-line" role="alert">{revealErrors[row.id]}</div>}
        </div>}
      </li>;
    })}</ComposerTooltips>}
    {pending && <MaintenanceConfirm operation={pending} onCancel={() => setPending(null)} onConfirm={() => void run(pending)} />}
  </section>;
}
