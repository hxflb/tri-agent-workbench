import { useEffect, useState } from 'react';
import { ConsoleGlyph } from './ConsoleGlyph';
import { identifyModel } from './modelIdentity';

type UsageMetrics = {
  calls: number; input_tokens: number | null; output_tokens: number | null;
  cached_tokens: number | null; total_tokens: number | null; credits?: number | null;
};
type UsageResponse = {
  providers: (UsageMetrics & { provider_id: string })[];
  models: (UsageMetrics & { model_id: string })[];
  records: (Omit<UsageMetrics, 'calls'> & { seq: number; slot: string; created_at: string })[];
  next_before: number | null;
};
type Api = (path: string) => Promise<Partial<UsageResponse>>;
type Scope = { api: Api; since: string; sessionId?: string; revision?: number };

const tokenValue = (value: number | null) => value === null ? '—' : value.toLocaleString();

function useUsage<Key extends 'providers' | 'models' | 'records'>(scope: Key, { api, since, sessionId, revision }: Scope,
  providerId?: string, modelId?: string, before?: number) {
  const [data, setData] = useState<Partial<UsageResponse> | null>(null);
  const [error, setError] = useState('');

  useEffect(() => {
    let live = true;
    setError('');
    const params = new URLSearchParams();
    if (scope === 'models') params.set('group_by', 'model');
    if (scope === 'records') params.set('group_by', 'record');
    if (since) params.set('since', since);
    if (sessionId) params.set('session_id', sessionId);
    if (providerId !== undefined) params.set('provider_id', providerId);
    if (modelId !== undefined) params.set('model_id', modelId);
    if (before !== undefined) params.set('before', String(before));
    api(params.size ? `/api/usage?${params}` : '/api/usage').then(result => {
      if (!Array.isArray(result[scope])) throw new Error('用量数据格式不正确。');
      if (live) setData(result);
    })
      .catch(reason => { if (live) setError(String(reason)); });
    return () => { live = false; };
  }, [api, scope, since, revision, sessionId, providerId, modelId, before]);
  return { records: data?.[scope], next: data?.next_before, error };
}

function UsageStatus({ ready, error, empty }: { ready: boolean; error: string; empty: string }) {
  if (error) return <p role="alert" className="error-line">{error}</p>;
  return <p role="status" className="settings-note">{ready ? empty : '正在读取用量…'}</p>;
}

function UsageNumbers({ metrics, inline = false }: { metrics: Omit<UsageMetrics, 'calls'>; inline?: boolean }) {
  const values: [string, number | null][] = [['输入', metrics.input_tokens], ['输出', metrics.output_tokens],
    ['缓存输入', metrics.cached_tokens], ['总计', metrics.total_tokens]];
  if (metrics.credits != null) values.push(['Credits', metrics.credits]);
  if (inline) return <span className="usage-provider-numbers">{values.map(([label, value]) =>
    <span key={label}>{label} <span>{tokenValue(value)}</span></span>)}</span>;
  return <dl className="usage-numbers">{values.map(([label, value]) =>
    <div key={label}><dt>{label}</dt><dd>{tokenValue(value)}</dd></div>)}</dl>;
}

function UsageRecordPage({ scope, providerId, modelId, before, onNext, onPrevious }: {
  scope: Scope; providerId: string; modelId: string; before?: number; onNext: (before: number) => void; onPrevious: () => void;
}) {
  const { records, next, error } = useUsage('records', scope, providerId, modelId, before);
  return <div className="usage-record-details">
    {error || !records?.length ? <UsageStatus ready={!!records} error={error} empty="暂无逐条用量记录。" /> :
      <ul className="usage-record-list">{records.map(record => <li key={record.seq}>
        <div className="usage-record-meta"><time dateTime={record.created_at}>{new Date(record.created_at).toLocaleString()}</time>
          {record.slot && <span>{record.slot}</span>}</div>
        <UsageNumbers metrics={record} />
      </li>)}</ul>}
    {(before !== undefined || next != null) && <div className="usage-pagination">
      <button type="button" disabled={before === undefined} onClick={onPrevious}>上一页</button>
      <button type="button" disabled={next == null} onClick={() => { if (next != null) onNext(next); }}>下一页</button>
    </div>}
  </div>;
}

function UsageRecordDetails({ scope, providerId, modelId }: { scope: Scope; providerId: string; modelId: string }) {
  const [cursors, setCursors] = useState<number[]>([]);
  const before = cursors.at(-1);
  return <UsageRecordPage key={before ?? 'first'} {...{ scope, providerId, modelId, before }}
    onPrevious={() => setCursors(previous => previous.slice(0, -1))} onNext={next => setCursors(previous => [...previous, next])} />;
}

function ModelUsageRow({ record, scope, providerId }: { record: UsageResponse['models'][number]; scope: Scope; providerId: string }) {
  const [open, setOpen] = useState(false);
  const icon = identifyModel(record.model_id).icon;
  return <details className="usage-model-row" onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>
      <span className={`usage-model-icon${icon ? ' branded' : ''}`} aria-hidden="true">
        {icon ? <img src={`/provider-icons/${icon}.svg`} alt="" /> : <ConsoleGlyph name="console" />}
      </span>
      <strong>{record.model_id || '未知模型'}</strong>
      <small>{record.calls} 条 · {tokenValue(record.total_tokens)} Token</small><ConsoleGlyph name="next" />
    </summary>
    {open && <div className="usage-model-contents">
      <UsageNumbers metrics={record} />
      <UsageRecordDetails key={scope.since} scope={scope} providerId={providerId} modelId={record.model_id} />
    </div>}
  </details>;
}

function ModelUsageResults({ scope, providerId }: { scope: Scope; providerId: string }) {
  const { records, error } = useUsage('models', scope, providerId);
  return <div className="usage-model-details">
    {error || !records?.length ? <UsageStatus ready={!!records} error={error} empty="该服务商暂无模型用量记录。" /> :
      records.map(record => <ModelUsageRow key={record.model_id} {...{ record, scope, providerId }} />)}
  </div>;
}

function ProviderUsageCard({ scope, record }: { scope: Scope; record: UsageResponse['providers'][number] }) {
  const [open, setOpen] = useState(false);
  return <article className="usage-card usage-provider-card">
    <details className="usage-provider-disclosure" onToggle={event => setOpen(event.currentTarget.open)}>
      <summary className="usage-provider-heading">
        <strong>{record.provider_id || '未知服务商'}</strong><small>{record.calls} 条用量记录</small><ConsoleGlyph name="next" />
        <UsageNumbers metrics={record} inline />
      </summary>
      {open && <ModelUsageResults scope={scope} providerId={record.provider_id} />}
    </details>
  </article>;
}

export function ProviderUsage({ api, revision, sessionId }: { api: Api; revision?: number; sessionId?: string }) {
  const [start, setStart] = useState('');
  const [since, setSince] = useState('');
  const [inputError, setInputError] = useState('');
  const scope = { api, since, sessionId, revision };
  const { records, error } = useUsage('providers', scope);
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const titleId = sessionId ? 'session-usage-title' : 'provider-usage-title';

  return <section className="guardrails tools-usage" aria-labelledby={titleId}>
    <h3 className="usage-heading" id={titleId}>{sessionId ? '本次用量' : '服务商 Token 用量'}</h3>
    {!sessionId && <>
    <p className="usage-help">统计含历史和归档会话；未报告的 Token 显示为「—」。</p>
    <form className="provider-usage-filter" onSubmit={event => {
      event.preventDefault();
      const date = start ? new Date(start) : null;
      if (date && !Number.isFinite(date.getTime())) { setInputError('请选择有效的起始时间。'); return; }
      setInputError('');
      setSince(date?.toISOString() ?? '');
    }}>
      <label>统计起始时间{timeZone && <small>（{timeZone}）</small>}<input type="datetime-local" value={start} onChange={event => {
        setStart(event.target.value); setInputError('');
      }} /></label>
      <button type="submit">查询</button>
      {start && <button type="button" onClick={() => { setStart(''); setInputError(''); setSince(''); }}>全部时间</button>}
    </form>
    {inputError && <p role="alert" className="error-line">{inputError}</p>}
    <p className="usage-range" role="status">{since ? `统计范围：${new Date(since).toLocaleString()} 起（含）` : '统计范围：全部时间'}</p>
    </>}
    {error || !records?.length ? <UsageStatus ready={!!records} error={error} empty={sessionId ? '本会话暂无用量记录。' : '该时间范围内暂无用量记录。'} /> :
      <div className="usage-list provider-usage-list">{records.map(record => <ProviderUsageCard key={record.provider_id} {...{ scope, record }} />)}</div>}
  </section>;
}
