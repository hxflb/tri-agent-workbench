import { Menu, ModelField } from './Menu';
import { ComposerSettingsPopup } from './ComposerSettingsPopup';
import { ComposerTooltips } from './ComposerTooltips';
import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { createPortal } from 'react-dom';
import Markdown, { defaultUrlTransform } from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { hasCodeFence, visibleText } from './visibleText';
import { activityCounts, activityOutput, activityPayload, activityResultPreview, activityRuns, activityState, agentTimeline, combinedMessageText, combinedThoughtText, isCommandActivity, isDshText, latestActivity,
  reasoningSeconds, turnPhase, type ActivityEntry, type ActivityEvent, type AgentTurn, type TurnPhase } from './activity';
import { clipboardAttachmentTransfer, hasFileTransfer, localAttachmentPaths, mergeAttachmentRefs } from './attachments';
import { stoppedRequest } from './stoppedRequest';
import { MessageQueue, type QueuedMessage } from './MessageQueue';
import { moveQueuedMessage, queuedHead, removeQueuedMessage, shouldEnqueue, type MessageQueueState } from './queueState';
import { TurnPanelSummary, WorkspaceChanges } from './WorkspaceChanges';
import { batchConversationFileChecks, ConversationFileAction, ConversationFileCheck, FileLink, FileMention, FileText, linkMarkdownFiles } from './ConversationFiles';
import { CodeLines, ConversationWebLink, OpenConversationUrl } from './ConversationCode';
import { webLinks } from './webLinks';
import { fileMentions, parseFileReference } from './fileReferences';
import { NativeActions } from './NativeActions';
import { ProviderUsage } from './ModelUsage';
import { Maintenance, localLoginHarnesses, type LocalLogin } from './Maintenance';
import { ConsoleGlyph } from './ConsoleGlyph';
import { modelIdentity, type SlotModel } from './modelIdentity';
import { PopupActionMenu, SessionContextMenu, type SessionMenuAnchor } from './SessionContextMenu';
import { SessionDeleteDialog } from './SessionDeleteDialog';
import { RolePromptSettings } from './SystemPromptSettings';
import { accountsFromSettings, bindAccount, bindingPayload, defaultRole, directTargetPrefix, draftSlotChoice, restoreDraftSlotChoice, restoreSlotAccounts, withSlotDefaults,
  enabledModelChoices, harnessNames, modelQuerySignature, sameModelConnection, roleSlots, rolesFromSettings, slotDisplayName, slotName, slotsForTopology, taskLevelForTopology, taskLevelName, taskLevels, taskLevelsForTopology, topologyForRoles,
  type DraftSlotChoices, type Role, type SendTarget, type Slot, type Topology } from './settings';

function safeImageUrl(value: unknown) {
  return typeof value === 'string' && (/^https?:\/\//i.test(value) || /^data:image\/(png|jpeg|gif|webp);base64,/i.test(value)) ? value : '';
}

function MessageBody({ text, user = false }: { text: string; user?: boolean }) {
  if (user && !hasCodeFence(text) && !/\[[^\]\n]+\]\(https?:\/\//i.test(text) && !/!\[[^\]\n]*\]\(/.test(text)) {
    let offset = 0;
    return <pre>{webLinks(text).map(({url, label, start, end}) => {
      const preceding = text.slice(offset, start);
      offset = end;
      return <span key={start}><FileText text={preceding} /><ConversationWebLink url={url}>{label}</ConversationWebLink></span>;
    })}<FileText text={text.slice(offset)} /></pre>;
  }
  const visible = user ? text : visibleText(text);
  if (!visible) return null;
  return <div className="markdown"><Markdown remarkPlugins={[remarkGfm]} rehypePlugins={[linkMarkdownFiles]} skipHtml
    urlTransform={(url, key) => key === 'src' ? safeImageUrl(url) : key === 'href' && parseFileReference(url, true) ? url : defaultUrlTransform(url)} components={{
    img: ({ src, alt }) => src ? <img className="message-image" src={src} alt={alt || '图片'} loading="lazy" decoding="async" referrerPolicy="no-referrer" /> : <span>〔图片：{alt || '未命名'}〕</span>,
    a: ({ href, children }) => {
      if (href && /^https?:\/\//i.test(href)) return <ConversationWebLink url={href}>{children}</ConversationWebLink>;
      const target = href && parseFileReference(href, true);
      return target ? <FileMention target={target}>{children}</FileMention> : <span>{children}</span>;
    },
    table: ({ children }) => <div className="md-table"><table>{children}</table></div>,
    pre: ({node, children}) => {
      const code = node?.children.find(child => child.type === 'element' && child.tagName === 'code');
      if (code?.type !== 'element') return <pre>{children}</pre>;
      const classes = code.properties.className;
      const language = Array.isArray(classes) ? classes.find(name => typeof name === 'string' && name.startsWith('language-')) : undefined;
      const source = code.children.map(child => child.type === 'text' ? child.value : '').join('').replace(/\n$/, '');
      const languageName = typeof language === 'string' ? language.slice(9) : '';
      return <div className="message-code-block">
        <div className="message-code-header"><span>{languageName || '纯文本'}</span><CopyMessage label="复制代码" text={source} /></div>
        <pre tabIndex={0}><code><CodeLines source={source} language={languageName.toLowerCase()} /></code></pre>
      </div>;
    },
  }}>{visible}</Markdown></div>;
}

type Theme = 'system' | 'light' | 'dark';
type Payload = Record<string, any>;
type TimelineEvent = ActivityEvent;
type SessionSummary = { id: string; task: string; state: string; topology: string; level: string; created_at: string; updated_at?: string; workspace: string; archived_at: string | null };
const historyCacheLimit = 12;
type Decision = { id: string; kind: string; name: string; payload: Payload };
type AttachmentMeta = { id: string; name: string; media_type: string; size: number };
type AttachmentDraft = AttachmentMeta & { path: string };

function AttachmentLink({ file, sessionId, token }: { file: AttachmentMeta; sessionId: string; token: string }) {
  const [thumbnail, setThumbnail] = useState('');
  useEffect(() => {
    if (!/^image\/(png|jpeg|gif|webp)$/i.test(file.media_type)) return;
    const controller = new AbortController();
    let url = '';
    fetch(`/api/sessions/${encodeURIComponent(sessionId)}/attachments/${encodeURIComponent(file.id)}/image`, {
      headers: {Authorization: `Bearer ${token}`}, signal: controller.signal,
    }).then(async response => {
      if (!response.ok) return;
      const blob = await response.blob();
      if (controller.signal.aborted) return;
      url = URL.createObjectURL(blob);
      setThumbnail(url);
    }).catch(() => {});
    return () => {
      controller.abort();
      if (url) URL.revokeObjectURL(url);
    };
  }, [file.id, file.media_type, sessionId, token]);
  return <FileLink target={{attachment_id: file.id}}>
    {thumbnail && <img className="message-image attachment-thumbnail" src={thumbnail} alt={file.name} decoding="async"
      onError={() => setThumbnail('')} />}
    {file.name}<small>{formatBytes(file.size)}</small>
  </FileLink>;
}
type SessionQueue = MessageQueueState<QueuedMessage<AttachmentDraft>>;
type SlotTurnOptions = { model?: string; reasoning_effort?: string; permission_preset?: string };
type HistoryPage = { events: TimelineEvent[]; history_before?: number | null };
type Session = SessionSummary & {
  workspace: string; result: string; error: string; active: boolean; high_order_mode: string;
  pending: Decision[]; usage: Payload[]; attachments: AttachmentMeta[];
  paused_call?: {id: string; slot: Slot; worker_id: string; ready: boolean} | null;
  orchestration_limits?: Partial<OrchestrationLimits>;
  orchestrating?: boolean;
  auto_approved_plans?: Decision[];
  plan_approval_mode?: PlanApprovalMode;
  initial_target_slot?: Slot | null;
  slot_harnesses?: Partial<Record<Slot, string>>;
  slot_models?: Partial<Record<string, SlotModel>>;
  slot_turn_options?: Partial<Record<Slot, SlotTurnOptions>>;
  previous_slot_models?: Partial<Record<string, {through_seq: number; model: SlotModel}[]>>;
} & HistoryPage;
type PlanApprovalMode = 'manual' | 'auto';
type OrchestrationLimits = {
  max_orchestration_rounds: number;
  max_tasks_per_round: number;
  max_parallel_tasks: number;
  max_dispatches: number;
  max_discussion_rounds: number;
};
type HighOrderMode = 'hierarchical_gate' | 'roundtable_consensus';
type LimitField = { key: keyof OrchestrationLimits; label: string; min: number; max: number };
type PermissionOption = { value: string; label: string };
type ModelCatalog = {
  models: string[]; efforts: string[]; defaultEffort: string;
  details?: Record<string, {efforts:string[]; default:string}>; source?:string;
  permissions: PermissionOption[]; loading: boolean; error: string;
};

const effortNames: Record<string, string> = { off: '关闭', low: '低', medium: '中', high: '高', xhigh: '极高', max: '最大' };
const DEFAULT_ORCHESTRATION_LIMITS: OrchestrationLimits = {
  max_orchestration_rounds: 8, max_tasks_per_round: 8, max_parallel_tasks: 4, max_dispatches: 32, max_discussion_rounds: 3,
};
const dispatchLimitFields: LimitField[] = [
  { key: 'max_orchestration_rounds', label: '每角色编排轮次', min: 1, max: 64 },
  { key: 'max_tasks_per_round', label: '每轮子任务数', min: 1, max: 64 },
  { key: 'max_parallel_tasks', label: '并行子任务数', min: 1, max: 32 },
  { key: 'max_dispatches', label: '会话总分派数', min: 1, max: 512 },
];
const discussionLimitFields: LimitField[] = [
  { key: 'max_discussion_rounds', label: '讨论轮次上限', min: 1, max: 64 },
];
const orchestrationLimitFields = [...dispatchLimitFields, ...discussionLimitFields];
function validLimit(key: keyof OrchestrationLimits, value: unknown): value is number {
  const field = orchestrationLimitFields.find(item => item.key === key)!;
  return typeof value === 'number' && Number.isInteger(value) && value >= field.min && value <= field.max;
}
function normalizeOrchestrationLimits(value: unknown): OrchestrationLimits {
  const normalized = { ...DEFAULT_ORCHESTRATION_LIMITS };
  if (!value || typeof value !== 'object' || Array.isArray(value)) return normalized;
  for (const field of orchestrationLimitFields) {
    const candidate = (value as Record<string, unknown>)[field.key];
    if (validLimit(field.key, candidate)) normalized[field.key] = candidate;
  }
  return normalized;
}
function readOrchestrationLimits() {
  try { return normalizeOrchestrationLimits(JSON.parse(localStorage.getItem('workbench-orchestration-limits') || 'null')); }
  catch { return { ...DEFAULT_ORCHESTRATION_LIMITS }; }
}
function readHighOrderMode(): HighOrderMode {
  return localStorage.getItem('workbench-high-order-mode') === 'roundtable_consensus' ? 'roundtable_consensus' : 'hierarchical_gate';
}
function readDraftTopology(): Topology | null {
  const value = localStorage.getItem('workbench-draft-topology');
  return value === '1-agent' || value === '2-agent' || value === '3-agent' ? value : null;
}
function readDraftSlotAccounts(): Partial<Record<Slot, string>> {
  try {
    const saved = JSON.parse(localStorage.getItem('workbench-draft-slot-accounts') || '{}');
    return Object.fromEntries(roleSlots.flatMap(slot => typeof saved?.[slot] === 'string' && saved[slot] ? [[slot, saved[slot]]] : []));
  } catch { return {}; }
}
const draftSlotChoicesKey = 'workbench-draft-slot-choices';
function readDraftSlotChoices(): DraftSlotChoices {
  try {
    const saved = JSON.parse(localStorage.getItem(draftSlotChoicesKey) || '{}');
    return saved && typeof saved === 'object' && !Array.isArray(saved) ? saved : {};
  } catch { return {}; }
}
function LimitInput({ field, value, onValueChange }: { field: LimitField; value: number; onValueChange: (value: number) => void }) {
  const [draft, setDraft] = useState<string | null>(null);
  return <label>
    <span>{field.label}<small>{field.min}–{field.max}</small></span>
    <input aria-label={field.label} aria-invalid={draft !== null && !validLimit(field.key, Number(draft))}
      type="number" min={field.min} max={field.max} step={1} value={draft ?? value}
      onChange={event => {
        setDraft(event.target.value);
        const next = event.target.valueAsNumber;
        if (validLimit(field.key, next)) onValueChange(next);
      }} onBlur={() => setDraft(null)} onKeyDown={event => { if (event.key === 'Enter') event.currentTarget.blur(); }} />
  </label>;
}
function formatBytes(size: number) {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  if (size < 1024 * 1024 * 1024) return `${(size / 1024 / 1024).toFixed(1)} MB`;
  if (size < 1024 * 1024 * 1024 * 1024) return `${(size / 1024 / 1024 / 1024).toFixed(1)} GB`;
  return `${(size / 1024 / 1024 / 1024 / 1024).toFixed(1)} TB`;
}

function eventText(event: TimelineEvent) {
  return typeof event.payload.text === 'string' ? visibleText(event.payload.text) : '发生错误，请查看会话状态。';
}

function mergeTimelineEvents(incoming: TimelineEvent[], existing: TimelineEvent[]) {
  const events = new Map<number, TimelineEvent>();
  for (const event of [...existing, ...incoming]) events.set(event.seq, event);
  return [...events.values()].sort((a, b) => a.seq - b.seq);
}

function decisionText(decision: Decision) {
  if (typeof decision.payload.plan === 'string') return decision.payload.plan;
  if (Array.isArray(decision.payload.transcript)) {
    const reason = decision.payload.end_reason === 'consensus' ? '本轮所有槽位均支持同一方案。'
      : decision.payload.end_reason === 'round_limit' ? '已达讨论轮次上限，尚未达成一致。' : '';
    return [reason, ...decision.payload.transcript].filter(Boolean).join('\n\n');
  }
  if (typeof decision.payload.text === 'string') return decision.payload.text;
  if (typeof decision.payload.command === 'string') return decision.payload.command;
  if (typeof decision.payload.action === 'string') return decision.payload.action;
  return '此步骤需要你的批准后才能继续。';
}

function decisionTitle(decision: Decision) {
  if (decision.kind === 'permission') return '权限请求';
  return decision.name === 'roundtable' ? '审批讨论结果' : '审批方案';
}


const eventIdentities: Record<string, { label: string; short: string }> = {
  Top: { label: slotName.Top, short: '高' },
  Mid: { label: slotName.Mid, short: '中' },
  Low: { label: slotName.Low, short: '低' },
  User: { label: '你', short: '你' },
  System: { label: '系统', short: '!' },
};

function eventIdentity(slot: string) {
  return eventIdentities[slot] || { label: slot || '系统', short: (slot || '!').slice(0, 1) };
}

function EventAvatar({ slot }: { slot: string }) {
  const identity = eventIdentity(slot);
  return <div className={`event-avatar avatar-${slot.toLowerCase()}`} aria-hidden="true">{identity.short}</div>;
}

const messageClock = new Intl.DateTimeFormat('zh-CN', { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
const messageDate = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium' });
const messageDateTime = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'medium', timeStyle: 'medium', hourCycle: 'h23' });

function EventTimestamp({ createdAt }: { createdAt?: string }) {
  if (!createdAt) return null;
  const date = new Date(createdAt);
  if (!Number.isFinite(date.getTime())) return null;
  const day = messageDate.format(date);
  const clock = messageClock.format(date);
  const label = day === messageDate.format(new Date()) ? clock : `${day} ${clock}`;
  return <time className="event-timestamp" dateTime={date.toISOString()} title={messageDateTime.format(date)}>{label}</time>;
}

function EventHeading({ slot, createdAt }: { slot: string; createdAt?: string }) {
  return <div className="event-heading"><strong>{eventIdentity(slot).label}</strong><EventTimestamp createdAt={createdAt} /></div>;
}

function activityName({ type, server, tool }: Payload) {
  if (typeof tool === 'string' && tool) return server ? `${server} · ${tool}` : tool;
  if (type === 'command_execution' || type === 'commandExecution') return '执行命令';
  if (type === 'file_change') return '文件变更';
  if (type === 'error') return '工具错误';
  return type ? `工具调用 · ${type}` : '工具调用';
}

type ActivityState = 'running' | 'completed' | 'failed' | 'unreported';

function ActivityStatus({ state, group, children }: { state: ActivityState; group?: 'tool' | 'command'; children: React.ReactNode }) {
  return <span className={`activity-status activity-${state}`} role="status">
    <svg className={`activity-state-icon${group ? ` activity-icon-${group}` : ''}`} data-state={state}
      aria-hidden="true" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round">
      {group === 'tool' ? <>
        <path d="m8 2 6 3.2v5.6L8 14l-6-3.2V5.2z" />
        <path className="activity-icon-motion" d="m2.2 5.4 5.8 3 5.8-3M8 8.4V14" />
      </> : group === 'command' ? <>
        <rect x="1.5" y="3" width="13" height="10" rx="2" />
        <path d="m4.2 6 2 2-2 2" /><path className="activity-icon-motion" d="M8.5 10h3.2" />
      </> : <>
        {state === 'running' ? <>
          <circle cx="8" cy="8" r="6" opacity=".25" />
          <path className="activity-icon-motion" d="M8 2a6 6 0 0 1 6 6" />
        </> : <circle cx="8" cy="8" r="6" />}
        {state === 'completed' ? <path d="m5.1 8 1.9 1.9 3.9-4" />
          : state === 'failed' ? <path d="m5.7 5.7 4.6 4.6m0-4.6-4.6 4.6" />
          : state === 'unreported' ? <path d="M5.5 8h5" /> : null}
      </>}
    </svg>
    <span className="activity-status-label">{children}</span>
  </span>;
}

function DisclosureArrow() {
  return <svg className="disclosure-arrow" aria-hidden="true" width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5"><path d="m6 4 4 4-4 4" /></svg>;
}

function ActivityDisclosure({ label, children }: { label: React.ReactNode; children: React.ReactNode }) {
  return <details className="activity-disclosure">
    <summary className="disclosure-label">{label}<DisclosureArrow /></summary>
    {children}
  </details>;
}

function HandoffPrompt({ event, status, editable, replacePrompt }: {
  event: TimelineEvent; status?: string; editable: boolean; replacePrompt: (prompt: string) => Promise<void>;
}) {
  const original = String(event.payload.prompt);
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const label = `${slotDisplayName(event.payload.from_slot)} → ${slotDisplayName(event.payload.to_slot)} · ${event.payload.retry_of ? '修改后重发的提示词' : '调用提示词'}`;
  return <div className="handoff-prompt activity-record"><ActivityDisclosure label={<span>{label}{status === 'replaced' && ' · 已替换'}</span>}>
    {draft === null ? <pre><FileText text={original} /></pre> :
      <textarea aria-label="调用提示词" value={draft} maxLength={100000} disabled={saving} onChange={e => setDraft(e.target.value)} />}
    <div className="handoff-actions">
      {draft === null ? editable && <button type="button" onClick={() => { setError(''); setDraft(original); }}>编辑提示词</button> : <>
        <button type="button" disabled={saving || !editable || !draft.trim() || draft === original} onClick={async () => {
          if (!window.confirm('停止并重发这一次 Agent 调用？已执行的文件修改和工具操作不会撤销。')) return;
          setSaving(true); setError('');
          try { await replacePrompt(draft); setDraft(null); }
          catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
          finally { setSaving(false); }
        }}>{saving ? '正在提交…' : '停止并重发'}</button>
        <button type="button" disabled={saving} onClick={() => { setDraft(null); setError(''); }}>取消</button>
        {!editable && !saving && <small>调用已结束或等待审批，无法重发。</small>}
      </>}
    </div>
    {error && <div className="error-line" role="alert">{error}</div>}
  </ActivityDisclosure></div>;
}

function AgentMessageAvatar({identity}: {identity: ReturnType<typeof modelIdentity>}) {
  return identity?.icon ? <div className="event-avatar avatar-provider" title={identity.provider}>
    <img src={`/provider-icons/${identity.icon}.svg`} alt={identity.provider} />
  </div> : <div className="event-avatar" aria-hidden="true"><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round"><rect x="4" y="7" width="16" height="13" rx="4" /><path d="M12 7V4m-4 8h1m6 0h1m-6 4h4" /></svg></div>;
}

function AgentMessageHeading({slot, identity, createdAt, children}: {
  slot: string; identity: ReturnType<typeof modelIdentity>; createdAt?: string; children?: React.ReactNode;
}) {
  const name = identity?.model || (identity?.provider ? `${identity.provider} 默认模型` : eventIdentity(slot).label);
  return <div className="event-heading"><strong>{name}</strong><EventTimestamp createdAt={createdAt} />{children}</div>;
}

function VerdictBadge({ tone, children }: { tone: 'approved' | 'changes_requested' | 'terminated' | 'pending'; children: React.ReactNode }) {
  return <span className={`handoff-verdict ${tone}`}>{children}</span>;
}

function RoundtableVoteBadge({ vote }: { vote: unknown }) {
  switch (vote) {
    case 'propose': return <VerdictBadge tone="pending">提出方案</VerdictBadge>;
    case 'agree': return <VerdictBadge tone="approved">支持方案</VerdictBadge>;
    case 'disagree': return <VerdictBadge tone="changes_requested">不支持方案</VerdictBadge>;
    case 'invalid': return <VerdictBadge tone="pending">未计票</VerdictBadge>;
    default: return null;
  }
}

function HandoffReviewBubble({item, runtime}: {
  item: Extract<import('./activity').AgentTimelineItem, {kind: 'review'}>; runtime?: SlotModel;
}) {
  const {reviewer, review, event} = item;
  const identity = modelIdentity(runtime);
  const status = review?.verdict ?? 'pending';
  const badge = <VerdictBadge tone={status}>
    {{approved: '通过', changes_requested: '需修改', terminated: '已终止（不重试）', pending: '待审批'}[status]}
  </VerdictBadge>;
  return <article className={`event agent-turn activity-event message-event role-${reviewer.toLowerCase()}`}>
    <AgentMessageAvatar identity={identity} />
    <div className="event-content"><AgentMessageHeading slot={reviewer} identity={identity} createdAt={review ? event.created_at : undefined} />
      <div className="event-bubble handoff-review-bubble">{review ? <ActivityDisclosure label={<><span>审批意见</span>{badge}</>}>
        <pre className="handoff-review-evaluation"><FileText text={review.evaluation} /></pre>
      </ActivityDisclosure> : <div className="handoff-review-pending"><span>审批意见</span>{badge}</div>}
      </div>
    </div>
  </article>;
}

function ActivityResult({ entry, live, index }: { entry: ActivityEntry; live: boolean; index: number }) {
  const payload = activityPayload(entry);
  const state = activityState(payload, live);
  const command = isCommandActivity(payload);
  const status = (command
    ? {running: '正在执行命令', completed: '已执行命令', failed: '命令执行失败', unreported: '未报告命令结果'}
    : {running: '正在调用工具', completed: '调用完成', failed: '调用失败', unreported: '未报告调用结果'})[state];
  const output = activityOutput(payload.output);
  const error = typeof payload.error === 'string' && payload.error !== output ? payload.error : '';
  const images = Array.isArray(payload.images) ? payload.images.filter((image: Payload) => safeImageUrl(image.url)) : [];
  const preview = activityResultPreview(payload);
  const label = <><ActivityStatus state={state}>{index + 1}. {status}{!command && ` · ${activityName(payload)}`}
    {typeof payload.exit_code === 'number' && `（退出码 ${payload.exit_code}）`}
  </ActivityStatus>{preview && <span className="activity-result-preview">{preview}</span>}</>;
  const hasDetails = payload.subject || payload.command || payload.text || output || error || payload.changes || images.length > 0;
  return <ActivityDisclosure label={label}><div className="activity-entry">
    {payload.subject && <div className="activity-subject"><FileText text={String(payload.subject)} /></div>}
    {payload.command && <pre className="command-line"><code><FileText text={String(payload.command)} /></code></pre>}
    {payload.text && <pre className="thought-output"><FileText text={String(payload.text)} /></pre>}
    {output && <pre className="command-output"><FileText text={output} /></pre>}
    {error && <pre className="command-output"><FileText text={error} /></pre>}
    {payload.changes && <pre className="command-output"><FileText text={JSON.stringify(payload.changes, null, 2)} /></pre>}
    {!!images.length && <div className="tool-images">{images.map((image: Payload, index: number) =>
      <img key={index} className="message-image" src={safeImageUrl(image.url)} alt={image.alt || '工具查看图片'} loading="lazy" decoding="async" referrerPolicy="no-referrer" />)}</div>}
    {!hasDetails && <div className="activity-subject">暂无更多详情。</div>}
  </div></ActivityDisclosure>;
}

function ActivityGroup({ entries, command, live }: { entries: ActivityEntry[]; command: boolean; live: boolean }) {
  const counts = activityCounts(entries, live);
  const state = counts.running ? 'running' : 'completed';
  const settled = counts.completed + counts.failed;
  const status = command
    ? settled ? `已执行 ${settled} 个命令` : counts.running ? `正在执行 ${counts.running} 个命令` : '命令执行'
    : settled ? `已调用工具 ${settled} 次` : counts.running ? `正在调用工具 · ${counts.running} 次` : '工具调用';
  const label = <ActivityStatus state={state} group={command ? 'command' : 'tool'}>{status}
    {settled > 0 && counts.running > 0 && ` · ${counts.running} ${command ? '个' : '次'}进行中`}
    {!!counts.failed && ` · ${counts.failed} ${command ? '个' : '次'}失败`}
    {!!counts.unreported && ` · ${counts.unreported} ${command ? '个' : '次'}未报告结果`}
  </ActivityStatus>;
  return <section className="activity-record"><ActivityDisclosure label={label}>
    <div className="activity-group-details">{entries.map((entry, index) =>
      <ActivityResult key={entry.start.seq} entry={entry} live={live} index={index} />)}</div>
  </ActivityDisclosure></section>;
}

function DeepSeekThought({ text, running }: { text: string; running: boolean }) {
  const output = useRef<HTMLPreElement>(null);
  const following = useRef(true);
  const followBottom = useCallback(() => {
    const panel = output.current;
    if (panel && panel.clientHeight && following.current) panel.scrollTop = panel.scrollHeight;
  }, []);
  useLayoutEffect(followBottom, [followBottom, text]);
  useEffect(() => {
    if (!output.current) return;
    const observer = new ResizeObserver(followBottom);
    observer.observe(output.current);
    return () => observer.disconnect();
  }, [followBottom]);
  return <pre ref={output} className="thought-output deepseek-thought-output" tabIndex={0} onScroll={event => {
    const {scrollTop, scrollHeight, clientHeight} = event.currentTarget;
    if (clientHeight) following.current = scrollHeight - scrollTop - clientHeight <= 12;
  }}>{text ? <FileText text={text} /> : running ? '等待模型输出…' : null}</pre>;
}

function ActivityFlow({ events, phase, inlineProgress, deepSeek }: {
  events: TimelineEvent[]; phase: TurnPhase | null; inlineProgress: boolean; deepSeek: boolean;
}) {
  const runs = activityRuns(events);
  const latest = latestActivity(events);
  return <div className="activity-flow">{runs.map(run => {
    const key = run.events[0].seq;
    if (run.kind === 'tool') return <ActivityGroup key={key} entries={run.entries} command={run.group === 'command'} live={phase !== null} />;
    const preamble = run.kind === 'thought' && isDshText(run.events[0]);
    const running = latest !== undefined && run.events.includes(latest) && (preamble
      ? phase === 'thinking' && latest.payload.delta === true
      : run.kind === 'thought' ? phase === 'thinking' : phase === 'working');
    const label = <ActivityStatus state={running ? 'running' : 'completed'}>
      {run.kind === 'thought' ? (running ? '正在思考' : '思考已结束') : '工作进度'}
    </ActivityStatus>;
    const progress = run.kind === 'progress' && <div className="execution-progress">
      {run.events.map(event => <p key={event.seq}><FileText text={eventText(event)} /></p>)}
    </div>;
    const thought = run.kind === 'thought' ? combinedThoughtText(run.events) : '';
    return <section className="activity-record" key={key}>
      {run.kind === 'thought' ? <ActivityDisclosure label={label}>
        {deepSeek ? <DeepSeekThought text={thought} running={running} />
          : <pre className="thought-output">{thought ? <FileText text={thought} /> : running ? '等待模型输出…' : null}</pre>}
      </ActivityDisclosure>
        : inlineProgress ? progress : <ActivityDisclosure label={label}>{progress}</ActivityDisclosure>}
    </section>;
  })}</div>;
}

const builtInWorkspace = 'D:\\AgentProjects\\Temp';

function WorkspacePath({ path, label, tooltip, disabled, onPick }: { path: string; label: string; tooltip?: string; disabled: boolean; onPick: () => void }) {
  return <button type="button" className="workspace-picker" aria-label={`${label}：${path}`} data-tooltip={tooltip} title={tooltip ? undefined : path} disabled={disabled} onClick={onPick}>
    <svg aria-hidden="true" width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round"><path d="M3 7V5h7l2 3h9v11H3z" /></svg>
    <span>{path}</span>
  </button>;
}

function CopyMessage({ text, label = '复制消息' }: { text: string; label?: string }) {
  const [status, setStatus] = useState('');
  const copied = status === '已复制';
  useEffect(() => {
    if (!status) return;
    const timer = window.setTimeout(() => setStatus(''), 2000);
    return () => window.clearTimeout(timer);
  }, [status, text]);
  return <>
    <button type="button" className={`copy-message${copied ? ' copied' : ''}`} aria-label={label} title={status || label}
      onClick={async () => {
        try { await navigator.clipboard.writeText(text); setStatus('已复制'); }
        catch { setStatus('无法复制，请手动选择正文'); }
      }}>
      <svg aria-hidden="true" viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
        {copied ? <path d="m5 12 4 4L19 6" /> : <><rect x="8" y="8" width="12" height="12" rx="2" /><path d="M16 4H6a2 2 0 0 0-2 2v10" /></>}
      </svg>
    </button>
    <span className="copy-message-status" role="status">{status}</span>
  </>;
}

function UserMessageActions({ text, editLabel, editDisabled, onEdit }: {
  text: string; editLabel: string; editDisabled: boolean; onEdit: () => void;
}) {
  const menuRef = useRef<HTMLDetailsElement>(null);
  useEffect(() => {
    const closeOutside = (event: PointerEvent) => {
      const menu = menuRef.current;
      if (menu?.open && event.target instanceof Node && !menu.contains(event.target)) menu.open = false;
    };
    document.addEventListener('pointerdown', closeOutside);
    return () => document.removeEventListener('pointerdown', closeOutside);
  }, []);
  return <div className="user-message-actions">
    <CopyMessage text={text} />
    <details className="message-more" ref={menuRef}
      onBlur={event => {
        if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) event.currentTarget.open = false;
      }}
      onKeyDown={event => {
        if (event.key !== 'Escape' || !event.currentTarget.open) return;
        event.preventDefault();
        event.currentTarget.open = false;
        event.currentTarget.querySelector('summary')?.focus();
      }}>
      <summary className="message-action-icon" aria-label="更多消息操作" title="更多消息操作">
        <svg aria-hidden="true" viewBox="0 0 24 24" width="16" height="16" fill="currentColor">
          <circle cx="5" cy="12" r="1.7" /><circle cx="12" cy="12" r="1.7" /><circle cx="19" cy="12" r="1.7" />
        </svg>
      </summary>
      <div className="message-more-options">
        <button type="button" disabled={editDisabled} onClick={() => {
          if (menuRef.current) {
            menuRef.current.open = false;
            menuRef.current.querySelector('summary')?.focus();
          }
          onEdit();
        }}>{editLabel}</button>
      </div>
    </details>
  </div>;
}

const turnPhaseLabels: Record<TurnPhase, string> = { thinking: '正在思考', working: '正在执行', responding: '正在回复' };

function ActivityDots() {
  return <span className="activity-dots" aria-hidden="true"><i /><i /><i /></span>;
}

function ReasoningTimer({ turn, phase, expanded, controls, onToggle }: {
  turn: AgentTurn; phase: TurnPhase | null; expanded: boolean; controls: string; onToggle?: () => void;
}) {
  const [now, setNow] = useState(Date.now);
  const ticking = phase === 'thinking' || phase === 'working';
  useEffect(() => {
    if (!ticking) return;
    const timer = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, [ticking]);
  const seconds = reasoningSeconds(turn, phase, now);
  const elapsed = seconds === null ? '—' : seconds < 60 ? `${seconds} 秒` : `${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
  const timerLabel = `推理用时 ${elapsed}`;
  if (!phase) return <div className="reasoning-header">
    {onToggle ? <button type="button" className="reasoning-timer-value disclosure-label" aria-expanded={expanded} aria-controls={controls} onClick={onToggle}>
      {timerLabel}<DisclosureArrow />
    </button> : <div className="reasoning-timer-value">{timerLabel}</div>}
  </div>;
  const latest = latestActivity(turn.events);
  const showPhase = !(phase === 'thinking' && latest?.kind === 'thought') && !(phase === 'working' && latest?.kind === 'tool_call');
  return <div className="reasoning-header">
    <div className="reasoning-timer-value">{timerLabel}</div>
    {showPhase && <div className="reasoning-phase"><ActivityDots />{turnPhaseLabels[phase]}</div>}
  </div>;
}

function AgentTurnView({ turn, phase, runtime }: { turn: AgentTurn; phase: TurnPhase | null; runtime?: SlotModel }) {
  const activities = turn.events.filter(event => event.kind !== 'message');
  const identity = modelIdentity(runtime && turn.modelOverride !== undefined
    ? { ...runtime, model: turn.modelOverride === 'auto' ? '' : turn.modelOverride } : runtime);
  const inlineProgress = identity?.icon === 'openai' || runtime?.harness === 'qoder';
  const deepSeek = runtime?.harness === 'dsh' || identity?.icon === 'deepseek-color';
  const [expanded, setExpanded] = useState(false);
  const showActivity = !turn.completed || expanded;
  const controls = useId();
  const finalText = combinedMessageText(turn.events);
  const roundtableVote = turn.events.filter(event => event.kind === 'message' && event.payload.delta !== true).at(-1)?.payload.roundtable_vote;
  const replyStartedAt = turn.events.find(event => event.kind === 'message' && eventText(event).trim())?.created_at;
  return <article className={`event agent-turn activity-event message-event role-${turn.slot.toLowerCase()}`}
    data-turn-id={turn.turnId || undefined} data-completed={turn.completed}>
    <AgentMessageAvatar identity={identity} />
    <div className="event-content"><AgentMessageHeading slot={turn.slot} identity={identity} createdAt={replyStartedAt}>
      {turn.intervention && <small className="direct-badge">人工直连 · @{slotDisplayName(turn.slot)}</small>}
      <RoundtableVoteBadge vote={roundtableVote} />
    </AgentMessageHeading><div className="event-bubble agent-turn-bubble">
      <ReasoningTimer turn={turn} phase={phase} expanded={expanded} controls={controls}
        onToggle={turn.completed && activities.length ? () => setExpanded(previous => !previous) : undefined} />
      {!!activities.length && <div id={controls} className="reasoning-activity" hidden={!showActivity}>
        {showActivity && <ActivityFlow events={activities} phase={phase} inlineProgress={inlineProgress} deepSeek={deepSeek} />}
      </div>}
      {finalText && <div className="agent-final"><MessageBody text={finalText} /><CopyMessage text={visibleText(finalText)} /></div>}
    </div></div>
  </article>;
}

const settingsTabs = [
  { id: 'general', label: '通用' },
  { id: 'accounts', label: '模型账户' },
  { id: 'personas', label: '角色提示词' },
  { id: 'tools', label: '工具与用量' },
  { id: 'maintenance', label: '修复与初始化' },
  { id: 'archives', label: '已归档会话' },
] as const;
type SettingsTab = typeof settingsTabs[number]['id'];

const compactSettings = () => window.matchMedia('(max-width: 760px)');
function subscribeSettingsLayout(notify: () => void) {
  const media = compactSettings();
  media.addEventListener('change', notify);
  return () => media.removeEventListener('change', notify);
}

const emptyCatalog: ModelCatalog = { models: [], efforts: [], defaultEffort: '', permissions: [], loading: false, error: '' };

function modelNames(value: unknown): string[] {
  return Array.isArray(value) ? [...new Set(value.filter((model): model is string => typeof model === 'string')
    .map(model => model.trim()).filter(model => model && model.toLowerCase() !== 'auto'))] : [];
}

function catalogFromResult(result: any): ModelCatalog {
  const models = modelNames(result.models);
  const permissions: PermissionOption[] = Array.isArray(result.permission_modes) ? result.permission_modes.filter((option: any) =>
    typeof option?.value === 'string' && typeof option?.label === 'string') : [];
  if (permissions[0]?.value === 'workspace-write' && permissions[1]?.value === 'read-only') {
    [permissions[0], permissions[1]] = [permissions[1], permissions[0]];
  }
  return {
    models, efforts: modelNames(result.reasoning_efforts),
    defaultEffort: typeof result.default_reasoning_effort === 'string' ? result.default_reasoning_effort.trim() : '',
    permissions,
    details: result.model_details, source: result.catalog_source, loading: false,
    error: result.catalog_source === 'offline_cache' ? '原生目录不可用；显示离线缓存，未核实模型档位。' : models.length ? '' : '未返回可用模型。',
  };
}

function savedCatalogKey(account: Role) {
  return `workbench-models:${account.accountId}`;
}

function readSavedCatalog(account: Role): ModelCatalog | undefined {
  try {
    const entry = JSON.parse(localStorage.getItem(savedCatalogKey(account)) || 'null');
    return entry?.signature === modelQuerySignature(account) && entry.routePolicy === account.routePolicy
      ? catalogFromResult(entry.result) : undefined;
  } catch { return undefined; }
}

function rememberCatalog(account: Role, catalog: ModelCatalog | null) {
  try {
    const key = savedCatalogKey(account);
    if (!catalog?.models.length) { localStorage.removeItem(key); return; }
    localStorage.setItem(key, JSON.stringify({
      signature: modelQuerySignature(account), routePolicy: account.routePolicy,
      result: { models: catalog.models, reasoning_efforts: catalog.efforts, default_reasoning_effort: catalog.defaultEffort,
        permission_modes: catalog.permissions, model_details: catalog.details, catalog_source: catalog.source },
    }));
  } catch { return; }
}

const loginHelp: Record<string, string> = {
  codex_cli: '请在本机完成 Codex CLI 登录，或在 CC Switch 的 Codex 页启用已配置的供应商，然后点击登录重新检测。',
  qoder: '请在本机运行 qodercn login 完成登录，然后点击登录重新检测。',
  dsh: '请在 CC Switch 的 DSH 页启用供应商，或在本机登录 DeepSeek Harness，然后点击登录重新检测。',
};

function AccountSettingsCard({ role, savedCatalog, api, onChange: commitChange, onPreview }: {
  role: Role; savedCatalog: ModelCatalog; api: (path: string, options?: RequestInit) => Promise<any>;
  onChange: (id: string, patch: Partial<Role>) => void;
  onPreview?: (preview: ModelCatalog | null) => void;
}) {
  const [preview, setPreview] = useState<ModelCatalog | null>(null);
  const catalog = preview ?? savedCatalog;
  const requestVersion = useRef(0);
  useLayoutEffect(() => () => { requestVersion.current++; }, []);
  function updatePreview(next: ModelCatalog | null) {
    setPreview(next);
    onPreview?.(next);
  }
  function onChange(id: string, patch: Partial<Role>) {
    const next = { ...role, ...patch };
    if (modelQuerySignature(next) !== modelQuerySignature(role) || next.routePolicy !== role.routePolicy || next.secret !== role.secret || next.clearSecret !== role.clearSecret) {
      requestVersion.current++;
      updatePreview(null);
    }
    commitChange(id, patch);
  }
  async function detectModels() {
    const version = ++requestVersion.current;
    updatePreview({ ...emptyCatalog, loading: true });
    try {
      const result = await api('/api/models', { method: 'POST', body: JSON.stringify({ account_id: role.accountId }) });
      if (requestVersion.current !== version) return;
      updatePreview(catalogFromResult(result));
    } catch (error) {
      if (requestVersion.current === version) updatePreview({ ...emptyCatalog, error: error instanceof Error ? error.message : String(error) });
    }
  }
  const label = role.label || '新模型账户';
  const enabledModels = enabledModelChoices(role, catalog.models);
  const toggleModel = (model: string, enabled: boolean) => {
    const selected = role.modelsDisabled ? [] : role.enabledModels.length ? role.enabledModels : catalog.models;
    const next = enabled ? [...selected, model] : selected.filter(item => item !== model);
    onChange(role.accountId, { enabledModels: next, modelsDisabled: !next.length });
  };
  return <section className="role-card settings-role-card" aria-label={`${label} 模型账户`}>
    <div className="settings-role-head"><div><strong>{harnessNames[role.harness]}</strong><span>{label}</span></div></div>
    <label>账户名称<input value={role.label} maxLength={80} onChange={event => onChange(role.accountId, { label: event.target.value })} /></label>
    <p className="settings-note">复用本机登录 · {role.routeKind === 'ccswitch' ? 'CC Switch' : '原生 CLI'}。服务商与 Harness 固定。</p>
    {role.harness === 'codex_cli' && role.routeKind === 'ccswitch' && <p className="settings-note">CC Switch 路由：每回合跟随本机当前供应商。</p>}
    <section className="model-availability" aria-label={`${label} 启用模型`}>
        <div className="model-availability-head"><div><strong>启用模型</strong><span>{catalog.models.length ? `${enabledModels.length} / ${catalog.models.length} 个已启用` : '可检测当前配置的模型列表'}</span></div>
        <button type="button" disabled={!!preview?.loading} onClick={() => void detectModels()}>{preview?.loading ? '检测中…' : '检测模型列表'}</button></div>
      {catalog.error && <p className="model-availability-error" role="status">{catalog.error}</p>}
      {!catalog.loading && !catalog.error && !catalog.models.length && <p className="settings-note">尚未检测模型列表。</p>}
      {!!catalog.models.length && <div className="model-check-list">{catalog.models.map(model => {
        const checked = enabledModels.includes(model);
        return <label key={model} className="model-check" title={model}>
          <input aria-label={`${label} 启用 ${model}`} type="checkbox" checked={checked} onChange={event => toggleModel(model, event.target.checked)} />
          <span>{model}</span>
        </label>;
      })}</div>}
    </section>
  </section>;
}

const sidebarMinWidth = 144;
const sidebarMaxWidth = 440;
const sidebarDefaultWidth = 252;
const conversationMinWidth = 340;
const desktopMinWindowWidth = 800;

function subscribeViewportWidth(onChange: () => void) {
  window.addEventListener('resize', onChange);
  return () => window.removeEventListener('resize', onChange);
}

function PaneToggle({ side, expanded, controls, onClick, buttonRef }: {
  side: 'left' | 'right'; expanded: boolean; controls?: string; onClick: () => void; buttonRef?: React.Ref<HTMLButtonElement>;
}) {
  const label = `${expanded ? '收起' : '打开'}${side === 'left' ? '历史会话栏' : '右栏'}`;
  const [hintAnchor, setHintAnchor] = useState<DOMRect | null>(null);
  return <><button ref={buttonRef} type="button" className={`panel-toggle${side === 'right' && !expanded ? ' panel-toggle-open-right' : ''}`} aria-label={label}
    aria-expanded={expanded} aria-controls={controls} onClick={onClick}
    onPointerEnter={event => { if (event.pointerType !== 'touch') setHintAnchor(event.currentTarget.getBoundingClientRect()); }}
    onPointerLeave={() => setHintAnchor(null)} onPointerDown={() => setHintAnchor(null)}>
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" aria-hidden="true">
      <g transform={side === 'left' ? 'translate(24 0) scale(-1 1)' : undefined}>
        <rect x="3" y="5" width="18" height="14" rx="2" /><path d="M15 5v14" />
        {expanded && <path d="M17 7h2v10h-2z" fill="currentColor" stroke="none" />}
      </g>
    </svg>
  </button>{hintAnchor && createPortal(<div className="pane-toggle-hint" aria-hidden="true" style={{
    top: hintAnchor.bottom + 4, ...(side === 'left' ? { left: hintAnchor.left } : { right: window.innerWidth - hintAnchor.right }),
  }}>{label}</div>, document.body)}</>;
}

export default function App() {
  const horizontalSettings = useSyncExternalStore(subscribeSettingsLayout, () => compactSettings().matches);
  const queryToken = new URLSearchParams(window.location.search).get('token') || '';
  const [token, setToken] = useState(queryToken || sessionStorage.getItem('workbench-token') || '');
  const [tokenDraft, setTokenDraft] = useState('');
  const [theme, setTheme] = useState<Theme>(() => {
    const saved = localStorage.getItem('workbench-theme');
    return saved === 'light' || saved === 'dark' ? saved : 'system';
  });
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [sessionMenu, setSessionMenu] = useState<SessionMenuAnchor | null>(null);
  const closeSessionMenu = useCallback(() => setSessionMenu(null), []);
  const menuSession = sessionMenu && sessions.find(session => session.id === sessionMenu.id);
  const [archivedSessions, setArchivedSessions] = useState<SessionSummary[] | null>(null);
  const [sessionAction, setSessionAction] = useState('');
  const [pendingDelete, setPendingDelete] = useState<SessionSummary | null>(null);
  const [deleteError, setDeleteError] = useState('');
  const [sessionActionError, setSessionActionError] = useState('');
  const [archiveLoadError, setArchiveLoadError] = useState('');
  const [current, setCurrent] = useState<Session | null>(null);
  const historyCache = useMemo(() => new Map<string, Session>(), [token]);
  useLayoutEffect(() => {
    if (!current) return;
    historyCache.delete(current.id);
    if (current.active) return;
    historyCache.set(current.id, current);
    if (historyCache.size > historyCacheLimit) {
      const oldest = historyCache.keys().next().value;
      if (oldest !== undefined) historyCache.delete(oldest);
    }
  }, [current, historyCache]);
  const [openingHistory, setOpeningHistory] = useState<{ session: SessionSummary; error?: string } | null>(null);
  const [olderHistory, setOlderHistory] = useState<{ loading: boolean; error?: string }>({loading: false});
  const historyRequest = useRef<AbortController | null>(null);
  const historyCursor = useRef(current?.history_before);
  historyCursor.current = current?.history_before;
  const historyScrollAnchor = useRef<{ element?: Element; top: number; height: number; scrollTop: number } | null>(null);
  const historyScrollTop = useRef(0);
  const [workspace, setWorkspace] = useState('');
  const [defaultWorkspace, setDefaultWorkspace] = useState('');
  const [defaultWorkspaceDraft, setDefaultWorkspaceDraft] = useState('');
  const [task, setTask] = useState('');
  const [sendTarget, setSendTarget] = useState<SendTarget>('main');
  const [attachments, setAttachments] = useState<AttachmentDraft[]>([]);
  const [retryDraft, setRetryDraft] = useState<{ sessionId: string } | null>(null);
  const submittedAttachments = useRef(new Map<string, {text: string; target: SendTarget; afterSeq: number | null; files: AttachmentDraft[]}>());
  const [attachmentRequests, setAttachmentRequests] = useState(0);
  const attachmentBusy = attachmentRequests > 0;
  const [attachmentDragActive, setAttachmentDragActive] = useState(false);
  const [mode, setMode] = useState<HighOrderMode>(readHighOrderMode);
  const [planApproval, setPlanApproval] = useState<PlanApprovalMode>('manual');
  const [draftTopology, setDraftTopology] = useState<Topology | null>(readDraftTopology);
  const [draftSlotAccounts, setDraftSlotAccounts] = useState(readDraftSlotAccounts);
  const [draftSlotChoices, setDraftSlotChoices] = useState(readDraftSlotChoices);
  const [level, setLevel] = useState('L3');
  const [orchestrationLimits, setOrchestrationLimits] = useState<OrchestrationLimits>(readOrchestrationLimits);
  const [browserSite, setBrowserSite] = useState('');
  const desktopView = (window as Window & {chrome?:{webview?:{
    postMessage: (value:string)=>void;
    postMessageWithAdditionalObjects?: (value: string, files: File[]) => void;
    addEventListener: (event:'message', listener:(event:MessageEvent)=>void)=>void;
    removeEventListener: (event:'message', listener:(event:MessageEvent)=>void)=>void;
  }}}).chrome?.webview;
  const [panelExpanded, setPanelExpanded] = useState(false);
  const [sidebarOpen, setSidebarOpen] = useState(true);
  const [browserSlot, setBrowserSlot] = useState<Slot>('Top');
  const [roles, setRoles] = useState<Record<Slot, Role>>({ Top: defaultRole('Top'), Mid: defaultRole('Mid'), Low: defaultRole('Low') });
  const [accounts, setAccounts] = useState<Role[]>([]);
  const [selectedAccount, setSelectedAccount] = useState<Role | null>(null);
  const [accountSaving, setAccountSaving] = useState(false);
  const [accountFeedback, setAccountFeedback] = useState<{ text: string; failed?: boolean } | null>(null);
  const [logins, setLogins] = useState<Record<string, LocalLogin | undefined>>({});
  const loginRequests = useRef(new Map<string, object>());
  const startupLoginToken = useRef('');
  const [loginHint, setLoginHint] = useState('');
  const savedSelectedAccount = accounts.find(account => account.accountId === selectedAccount?.accountId);
  const accountDirty = !!(selectedAccount && savedSelectedAccount && (selectedAccount.label !== savedSelectedAccount.label ||
    selectedAccount.modelsDisabled !== savedSelectedAccount.modelsDisabled ||
    JSON.stringify(selectedAccount.enabledModels) !== JSON.stringify(savedSelectedAccount.enabledModels)));
  const [personaDraft, setPersonaDraft] = useState<Partial<Record<Slot, string>>>({});
  const [page, setPage] = useState<'workbench' | 'settings'>('workbench');
  useEffect(() => {
    const listener = ({data}:MessageEvent) => {
      if (data?.type === 'panel-visibility') {
        setPanelExpanded(data.expanded === true);
      }
      if (data?.type === 'sidebar-visibility') setSidebarOpen(data.expanded === true);
    };
    desktopView?.addEventListener('message', listener);
    return () => desktopView?.removeEventListener('message', listener);
  }, [desktopView]);
  useEffect(() => {
    desktopView?.postMessage(page === 'settings' ? 'panel:settings' : current?.id ?? openingHistory?.session.id ?? '');
  }, [desktopView, page, current?.id, openingHistory?.session.id]);
  useEffect(() => {
    desktopView?.postMessage(`panel:workspace:${workspace}`);
  }, [desktopView, workspace]);
  const [settingsTab, setSettingsTab] = useState<SettingsTab>('general');
  const [settingsReady, setSettingsReady] = useState(false);
  const [settingsSaving, setSettingsSaving] = useState(false);
  const settingsWriteInFlight = useRef(false);
  const [settingsError, setSettingsError] = useState('');
  const [settingsNotice, setSettingsNotice] = useState('');
  const [settingsDirty, setSettingsDirty] = useState(false);
  const [settingsSaveFailed, setSettingsSaveFailed] = useState(false);
  const settingsEditVersion = useRef(0);
  const [accountCatalogs, setAccountCatalogs] = useState<Record<string, ModelCatalog>>({});
  const [slotChoiceSaving, setSlotChoiceSaving] = useState(false);
  const [slotChoiceError, setSlotChoiceError] = useState<{sessionId: string; message: string} | null>(null);
  const sessionAccounts = Object.fromEntries(roleSlots.map(slot => {
    const runtime = current?.slot_models?.[slot];
    const legacyId = roleSlots.some(candidate => candidate === runtime?.homeName) ? `legacy-${runtime?.homeName?.toLowerCase()}` : '';
    const account = accounts.find(item => item.accountId === runtime?.accountId && item.harness === runtime?.harness)
      ?? accounts.find(item => item.accountId === legacyId && item.harness === runtime?.harness);
    return [slot, account];
  })) as Partial<Record<Slot, Role>>;
  const draftRoles = restoreSlotAccounts(roles, accounts, draftSlotAccounts);
  for (const slot of roleSlots) {
    const role = restoreDraftSlotChoice(draftRoles[slot], draftSlotChoices[slot]);
    draftRoles[slot] = withSlotDefaults(role, accountCatalogs[role.accountId]);
  }
  const [inspector, setInspector] = useState<'run' | 'slots' | null>(null);
  const runSettingsButton = useRef<HTMLButtonElement>(null);
  const slotSettingsButton = useRef<HTMLButtonElement>(null);
  const [runSettingsDraft, setRunSettingsDraft] = useState({ topology: '2-agent' as Topology, mode, planApproval, limits: orchestrationLimits });
  const [runSettingsSaving, setRunSettingsSaving] = useState(false);
  const [runSettingsError, setRunSettingsError] = useState('');
  const [slotAccountDraft, setSlotAccountDraft] = useState<Partial<Record<Slot, string>>>({});
  const [slotAccountSaving, setSlotAccountSaving] = useState(false);
  const [slotAccountError, setSlotAccountError] = useState('');
  const sidebarToggleButton = useRef<HTMLButtonElement>(null);
  const restoreSidebarToggleFocus = useRef(false);
  const toggleSidebar = () => {
    restoreSidebarToggleFocus.current = document.activeElement === sidebarToggleButton.current;
    setSidebarOpen(open => !open);
  };
  useLayoutEffect(() => {
    if (!restoreSidebarToggleFocus.current) return;
    restoreSidebarToggleFocus.current = false;
    sidebarToggleButton.current?.focus({preventScroll: true});
  }, [sidebarOpen]);
  const [preferredSidebarWidth, setPreferredSidebarWidth] = useState(sidebarDefaultWidth);
  const viewportWidth = useSyncExternalStore(subscribeViewportWidth, () => window.innerWidth);
  const conversationWidthReserve = desktopView ? desktopMinWindowWidth - sidebarMinWidth : conversationMinWidth;
  const maxSidebarWidth = Math.max(sidebarMinWidth, Math.min(sidebarMaxWidth, viewportWidth - conversationWidthReserve));
  const clampSidebarWidth = (width: number) => Math.max(sidebarMinWidth, Math.min(maxSidebarWidth, width));
  const sidebarWidth = clampSidebarWidth(preferredSidebarWidth);
  const sidebarDrag = useRef<{ pointerId: number; offset: number } | null>(null);
  const [error, setError] = useState('');
  const [fileError, setFileError] = useState<{scope: number; message: string} | null>(null);
  const [busy, setBusy] = useState(false);
  const [queues, setQueues] = useState<Record<string, SessionQueue>>({});
  const queuesRef = useRef(queues);
  const queueChecks = useRef(new Set<string>());
  const updateQueue = useCallback((id: string, update: (queue: SessionQueue) => SessionQueue) => {
    const previous = queuesRef.current[id] ?? {messages: []};
    const next = update(previous);
    if (next === previous) return;
    const all = {...queuesRef.current};
    if (next.messages.length) all[id] = next;
    else delete all[id];
    queuesRef.current = all;
    setQueues(all);
  }, []);
  const [stoppingSession, setStoppingSession] = useState<string | null>(null);
  const [stopMenu, setStopMenu] = useState<SessionMenuAnchor | null>(null);
  const closeStopMenu = useCallback(() => setStopMenu(null), []);
  const timelineRef = useRef<HTMLElement>(null);
  const timelineContentRef = useRef<HTMLDivElement>(null);
  const followTimelineRef = useRef(true);
  const scrollTimelineToLatest = useCallback(() => {
    const timeline = timelineRef.current;
    if (timeline && followTimelineRef.current) timeline.scrollTop = timeline.scrollHeight;
  }, []);
  const attachmentDragDepth = useRef(0);
  const rolesRef = useRef(roles);
  rolesRef.current = roles;
  const modelRequests = useRef<Record<string, number>>({});

  useEffect(() => {
    localStorage.setItem('workbench-theme', theme);
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const apply = () => {
      const resolved = theme === 'system' ? (media.matches ? 'dark' : 'light') : theme;
      document.documentElement.dataset.theme = resolved;
      document.documentElement.style.colorScheme = resolved;
      desktopView?.postMessage(`panel:theme:${resolved}`);
    };
    apply();
    media.addEventListener('change', apply);
    return () => media.removeEventListener('change', apply);
  }, [theme, desktopView]);

  useEffect(() => {
    if (queryToken) {
      sessionStorage.setItem('workbench-token', queryToken);
      window.history.replaceState({}, '', window.location.pathname);
    }
  }, []);

  const api = useCallback(async (path: string, options: RequestInit = {}) => {
    const changedSession = options.method && !/^(GET|HEAD)$/i.test(options.method)
      ? /^\/api\/sessions\/([^/?]+)/.exec(path)?.[1] : undefined;
    if (changedSession) historyCache.delete(changedSession);
    try {
      const response = await fetch(path, {
        ...options,
        headers: { 'Content-Type': 'application/json', Authorization: `Bearer ${token}`, ...(options.headers || {}) },
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({ detail: `HTTP ${response.status}` }));
        throw new Error(body.detail || `HTTP ${response.status}`);
      }
      return await response.json();
    } finally {
      if (changedSession) historyCache.delete(changedSession);
    }
  }, [token, historyCache]);

  const fileCheckSession = current?.id ?? '';
  const fileCheckWorkspace = current?.workspace || workspace || defaultWorkspace || builtInWorkspace;
  const checkConversationFile = useMemo(() => batchConversationFileChecks(async paths => {
    const {available} = await api('/api/panel/conversation-file/check', {method: 'POST', body: JSON.stringify({
      paths, session_id: fileCheckSession, workspace: fileCheckWorkspace,
    })});
    return Array.isArray(available) ? available : [];
  }), [api, fileCheckSession, fileCheckWorkspace]);

  const probeLogin = useCallback(async (harness: string) => {
    if (loginRequests.current.get(harness) === api) return;
    loginRequests.current.set(harness, api);
    setLogins(previous => ({...previous, [harness]: undefined}));
    let status: LocalLogin;
    try { status = await api(`/api/local-logins/${harness}`, { cache: 'no-store' }); }
    catch { status = { logged_in: false, installed: false, source: '', failed: true }; }
    if (loginRequests.current.get(harness) !== api) return;
    loginRequests.current.delete(harness);
    setLogins(previous => ({...previous, [harness]: status}));
  }, [api]);

  useEffect(() => {
    if (!token || startupLoginToken.current === token) return;
    startupLoginToken.current = token;
    localLoginHarnesses.forEach(harness => void probeLogin(harness));
  }, [token, probeLogin]);

  const loadSettings = useCallback(async () => {
    if (!token) return;
    setSettingsError('');
    try {
      const result = await api('/api/settings');
      const next = rolesFromSettings(result);
      rolesRef.current = next;
      setRoles(next);
      const savedAccounts = accountsFromSettings(result);
      setAccounts(savedAccounts);
      setDefaultWorkspace(result.default_workspace);
      setDefaultWorkspaceDraft(result.default_workspace);
      setSettingsReady(true);
      setSettingsDirty(false);
    } catch (error) {
      setSettingsReady(false);
      setSettingsError(error instanceof Error ? error.message : String(error));
    }
  }, [api, token]);

  useEffect(() => { void loadSettings(); }, [loadSettings]);

  const loadModels = useCallback(async (account: Role) => {
    const id = account.accountId;
    const requestId = (modelRequests.current[id] || 0) + 1;
    modelRequests.current[id] = requestId;
    const cached = readSavedCatalog(account);
    if (!cached) setAccountCatalogs(previous => ({ ...previous, [id]: { ...emptyCatalog, ...previous[id], loading: true, error: '' } }));
    try {
      const catalog = cached ?? catalogFromResult(await api('/api/models', {
        method: 'POST', body: JSON.stringify({ account_id: id }),
      }));
      if (modelRequests.current[id] === requestId) setAccountCatalogs(previous => ({ ...previous, [id]: catalog }));
      return catalog;
    } catch (e) {
      if (modelRequests.current[id] !== requestId) return;
      const message = e instanceof Error ? e.message : String(e);
      setAccountCatalogs(previous => ({ ...previous, [id]: { ...previous[id], loading: false, error: message } }));
    }
  }, [api]);

  const boundAccountIds = [...new Set([
    ...roleSlots.filter(slot => logins[draftRoles[slot].harness]?.logged_in).map(slot => draftRoles[slot].accountId),
    ...Object.values(sessionAccounts).flatMap(account => account ? [account.accountId] : []),
  ].filter(Boolean))].sort().join('|');
  useEffect(() => {
    if (!token || !settingsReady) return;
    const timer = window.setTimeout(() => boundAccountIds.split('|').filter(Boolean).forEach(id => {
      const account = accounts.find(role => role.accountId === id) || Object.values(rolesRef.current).find(role => role.accountId === id);
      if (account) void loadModels(account);
    }), 250);
    return () => window.clearTimeout(timer);
  }, [token, settingsReady, boundAccountIds, loadModels, accounts]);

  const loadSessions = useCallback(async () => {
    if (!token) return;
    try { setSessions(await api('/api/sessions')); } catch (e) { setError(String(e)); }
  }, [api, token]);

  const navigationVersion = useRef(0);
  const loadSession = useCallback(async (id: string, signal?: AbortSignal) => {
    const generation = navigationVersion.current;
    try {
      const session: Session = await api(`/api/sessions/${id}${signal ? '?recent=true' : ''}`, {signal});
      if (generation !== navigationVersion.current || signal?.aborted) return;
      setCurrent(previous => previous?.id === id
        ? { ...session, events: mergeTimelineEvents(session.events, previous.events) }
        : session);
      setLevel(session.level);
      setWorkspace(session.workspace);
      if (signal) setOpeningHistory(null);
      setError('');
    } catch (reason) {
      if (generation !== navigationVersion.current || signal?.aborted) return;
      if (signal) setOpeningHistory(previous => previous && {...previous, error: String(reason)});
      else setError(String(reason));
    }
  }, [api]);

  useEffect(() => { loadSessions(); }, [loadSessions]);
  const loadArchived = useCallback(async () => {
    setArchiveLoadError('');
    try { setArchivedSessions(await api('/api/sessions/archived')); }
    catch (reason) { setArchiveLoadError(String(reason)); }
  }, [api]);

  const resetDraftSettings = () => {
    setDraftTopology(readDraftTopology());
    setDraftSlotAccounts(readDraftSlotAccounts());
    setMode(readHighOrderMode());
    setPlanApproval('manual');
    setOrchestrationLimits(readOrchestrationLimits());
    setDraftSlotChoices(readDraftSlotChoices());
    setInspector(null);
  };

  const resetHistoryNavigation = () => {
    navigationVersion.current++;
    historyRequest.current?.abort();
    historyRequest.current = null;
    historyScrollAnchor.current = null;
    setOpeningHistory(null);
    setOlderHistory({loading: false});
  };

  const openSession = (session: SessionSummary) => {
    if (session.id === current?.id && page === 'workbench') return;
    const cached = historyCache.get(session.id);
    const reusable = cached && (cached.archived_at ?? null) === (session.archived_at ?? null) &&
      (!session.updated_at || !cached.updated_at || cached.updated_at >= session.updated_at);
    resetHistoryNavigation();
    setCurrent(reusable ? cached : null);
    selectedSession.current = reusable ? cached.id : undefined;
    resetDraftSettings();
    setSessionActionError('');
    setError('');
    setTask('');
    setSendTarget('main');
    setAttachments([]);
    setRetryDraft(null);
    attachmentDragDepth.current = 0;
    setAttachmentDragActive(false);
    setPage('workbench');
    if (reusable) {
      setLevel(cached.level);
      setWorkspace(cached.workspace);
      return;
    }
    historyCache.delete(session.id);
    setOpeningHistory({session});
    const request = new AbortController();
    historyRequest.current = request;
    void loadSession(session.id, request.signal).finally(() => {
      if (historyRequest.current === request) historyRequest.current = null;
    });
  };

  const loadOlderHistory = async () => {
    const id = current?.id;
    const before = current?.history_before;
    if (!id || before == null || historyRequest.current) return;
    const request = new AbortController();
    historyRequest.current = request;
    setOlderHistory({loading: true});
    try {
      const older: HistoryPage = await api(`/api/sessions/${id}/history?before=${before}`, {signal: request.signal});
      if (request.signal.aborted || selectedSession.current !== id) return;
      if (historyCursor.current !== before) { setOlderHistory({loading: false}); return; }
      const timeline = timelineRef.current;
      const content = timelineContentRef.current;
      if (timeline && content) {
        const viewportTop = timeline.getBoundingClientRect().top;
        const control = content.querySelector('.history-page-control');
        let element = control?.nextElementSibling;
        while (element && element.getBoundingClientRect().bottom <= viewportTop) element = element.nextElementSibling;
        historyScrollAnchor.current = {element: element ?? undefined, top: element?.getBoundingClientRect().top ?? 0,
          height: timeline.scrollHeight, scrollTop: timeline.scrollTop};
        followTimelineRef.current = false;
      }
      setCurrent(previous => previous?.id === id && previous.history_before === before ? {
        ...previous, events: mergeTimelineEvents(older.events, previous.events), history_before: older.history_before,
      } : previous);
      setOlderHistory({loading: false});
    } catch (reason) {
      if (!request.signal.aborted && selectedSession.current === id) setOlderHistory({loading: false, error: String(reason)});
    } finally {
      if (historyRequest.current === request) historyRequest.current = null;
    }
  };

  const manageSession = async (session: SessionSummary, action: 'archive' | 'restore' | 'delete', deleteNative = false) => {
    if (sessionAction || busy || (current?.id === session.id && current.active)) return;
    const generation = navigationVersion.current;
    setSessionAction(session.id);
    setSessionActionError('');
    if (action === 'delete') setDeleteError('');
    try {
      const path = `/api/sessions/${session.id}`;
      if (action === 'delete') {
        await api(deleteNative ? `${path}?delete_native=true` : path, {method: 'DELETE'});
        setPendingDelete(null);
      }
      else await api(`${path}/archive`, {method: 'PUT', body: JSON.stringify({archived: action === 'archive'})});
      if (current?.id === session.id && generation === navigationVersion.current) {
        if (action === 'restore') await loadSession(session.id);
        else {
          resetHistoryNavigation();
          setRetryDraft(null);
          setCurrent(null); setWorkspace(''); setTask(''); setSendTarget('main'); clearAttachments(); setInspector(null);
        }
      }
      if (action === 'delete') {
        submittedAttachments.current.delete(session.id);
        updateQueue(session.id, () => ({messages: []}));
      }
      if (action === 'archive') updateQueue(session.id, queue => ({...queue, paused: true}));
      if (action === 'restore' || action === 'delete') setArchivedSessions(previous => previous?.filter(item => item.id !== session.id) ?? null);
      await loadSessions();
    } catch (reason) {
      if (action === 'delete') setDeleteError(reason instanceof Error ? reason.message : String(reason));
      else setSessionActionError(String(reason));
    }
    finally { setSessionAction(''); }
  };

  useEffect(() => {
    if (!current) return;
    const socket = new WebSocket(`ws://${window.location.host}/ws/${current.id}?token=${encodeURIComponent(token)}`);
    socket.onmessage = message => {
      if (selectedSession.current !== current.id) return;
      let data: Payload;
      try { data = JSON.parse(message.data); } catch { return; }
      if (data.type === 'event' && data.session_id === current.id && data.payload &&
          typeof data.seq === 'number' && typeof data.slot === 'string' && typeof data.kind === 'string') {
        const event: TimelineEvent = {
          seq: data.seq, slot: data.slot, kind: data.kind, payload: data.payload,
          created_at: typeof data.created_at === 'string' ? data.created_at : new Date().toISOString(),
        };
        setCurrent(previous => previous?.id === current.id && !previous.events.some(item => item.seq === event.seq)
          ? { ...previous, events: [...previous.events, event].sort((a, b) => a.seq - b.seq) }
          : previous);
        if (event.kind === 'call_paused' || event.kind === 'call_resumed' ||
            (event.kind === 'decision_result' && event.payload.automatic)) void loadSession(current.id);
        return;
      }
      if (data.type === 'finished' || data.type === 'decision' || data.type === 'decision_closed') {
        loadSession(current.id);
        if (data.type === 'finished') loadSessions();
      }
    };
    return () => socket.close();
  }, [current?.id, token]);

  useEffect(() => {
    if (!current?.active) return;
    const timer = window.setInterval(() => { if (selectedSession.current === current.id) void loadSession(current.id); }, 2000);
    return () => window.clearInterval(timer);
  }, [current?.id, current?.active, loadSession]);

  const selectedSession = useRef(current?.id);
  selectedSession.current = current?.id;
  const queuedSessionIds = Object.keys(queues).filter(id => !queues[id].paused && !queues[id].error).join(',');
  useEffect(() => {
    if (!token || !settingsReady || !queuedSessionIds || busy || slotChoiceSaving || runSettingsSaving || sessionAction) return;
    let cancelled = false;
    const run = async (id: string) => {
      if (queueChecks.current.has(id)) return;
      queueChecks.current.add(id);
      const generation = navigationVersion.current;
      let sending: QueuedMessage<AttachmentDraft> | undefined;
      try {
        const session: Session = await api(`/api/sessions/${id}`);
        const head = !cancelled && queuedHead(queuesRef.current[id], session);
        if (!head) return;
        sending = head;
        updateQueue(id, queue => ({...queue, sending: head.id}));
        await api(`/api/sessions/${id}/messages`, {
          method: 'POST', body: JSON.stringify({task: head.task, target_slot: head.target === 'main' ? null : head.target, client_message_id: head.id,
            attachments: head.attachments.map(file => ({path: file.path}))}),
        });
        if (head.attachments.length) submittedAttachments.current.set(id, {text: head.task.trim(), target: head.target,
          afterSeq: session.events.reduce((max, event) => Math.max(max, event.seq), 0), files: head.attachments});
        else submittedAttachments.current.delete(id);
        if (generation === navigationVersion.current && selectedSession.current === id) await loadSession(id);
        updateQueue(id, queue => ({...queue, sending: undefined, messages: queue.messages.filter(message => message.id !== head.id)}));
      } catch (reason) {
        if (sending) updateQueue(id, queue => ({...queue, sending: undefined,
          error: reason instanceof Error ? reason.message : String(reason)}));
      } finally {
        queueChecks.current.delete(id);
      }
    };
    const poll = () => queuedSessionIds.split(',').forEach(id => void run(id));
    poll();
    const timer = window.setInterval(poll, 1200);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [api, token, settingsReady, queuedSessionIds, current?.active, current?.id, busy, slotChoiceSaving, runSettingsSaving, sessionAction, loadSession, updateQueue]);

  useLayoutEffect(() => {
    const timeline = timelineRef.current;
    const content = timelineContentRef.current;
    if (!timeline || !content) return;

    followTimelineRef.current = true;
    scrollTimelineToLatest();
    historyScrollTop.current = timeline.scrollTop;
    const observer = new ResizeObserver(scrollTimelineToLatest);
    observer.observe(timeline);
    observer.observe(content);
    return () => observer.disconnect();
  }, [page, current?.id, token, scrollTimelineToLatest]);

  useLayoutEffect(() => {
    const anchor = historyScrollAnchor.current;
    const timeline = timelineRef.current;
    if (anchor && timeline) {
      historyScrollAnchor.current = null;
      timeline.scrollTop = anchor.element?.isConnected
        ? timeline.scrollTop + anchor.element.getBoundingClientRect().top - anchor.top
        : anchor.scrollTop + timeline.scrollHeight - anchor.height;
      historyScrollTop.current = timeline.scrollTop;
      return;
    }
    scrollTimelineToLatest();
  }, [current?.events, current?.history_before, olderHistory.loading, scrollTimelineToLatest]);

  const topology = current?.topology ?? draftTopology ?? topologyForRoles(roles);
  const effectiveLevel = taskLevelForTopology(topology, level);
  const canAnimateTurn = Boolean(current?.active && !current.archived_at && !current.pending.length &&
    !['ABORTING', 'ABORTED_PAUSED', 'WAIT_PERMISSION'].includes(current.state));
  const slots = slotsForTopology(topology);
  const singleAgent = topology === '1-agent';
  const editingStopped = !!current && retryDraft?.sessionId === current.id;
  const createsSession = !current;
  const initialTarget = current?.initial_target_slot;
  const defaultDirectTarget = !editingStopped && initialTarget && slots.includes(initialTarget) ? initialTarget : null;
  const target: SendTarget = sendTarget === 'main' ? defaultDirectTarget ?? 'main' : sendTarget;
  const directTargetLabel = sendTarget !== 'main' && slots.includes(sendTarget) ? sendTarget : null;
  const queue = current ? queues[current.id] : undefined;
  const showRunSettings = !current || (!current.archived_at && !current.active && ['IDLE', 'DONE', 'ABORTED_PAUSED'].includes(current.state));
  const showApprovalSettings = Boolean(current?.active && current.orchestrating && !current.archived_at);
  const approvedPlans = current?.active && current.orchestrating ? current.auto_approved_plans ?? [] : [];
  const bothGatesApproved = approvedPlans.length === 2 && ['gate1', 'gate2'].every(name => approvedPlans.some(plan => plan.name === name));
  const runSettingsLocked = busy || runSettingsSaving || slotAccountSaving || slotChoiceSaving || !!sessionAction || !!queue?.messages.length;
  const shouldQueue = !!current && !editingStopped && shouldEnqueue(queue, current);
  const pausedCall = current?.paused_call;
  const stopped = current && stoppedRequest(current);
  const sessionRole = (slot: Slot): Role => {
    const runtime = current?.slot_models?.[slot];
    const options = current?.slot_turn_options?.[slot];
    return { ...(sessionAccounts[slot] ?? defaultRole(slot)), slot, model: options?.model ?? runtime?.model ?? '',
      effort: options?.reasoning_effort ?? runtime?.effort ?? '', permission: options?.permission_preset ?? runtime?.permission ?? '' };
  };
  const roundtableMode = runSettingsDraft.mode === 'roundtable_consensus';
  const visibleLimitFields = roundtableMode ? discussionLimitFields : dispatchLimitFields;
  const directPrefix = directTargetPrefix(task, slots);
  const unconfiguredSlots = !createsSession || !settingsReady ? [] : slots.filter(slot => {
    const role = draftRoles[slot];
    return !role.accountId || ((sendTarget === 'main' || sendTarget === slot) && logins[role.harness]?.logged_in !== true);
  });
  const targetError = directPrefix && !directPrefix.enabled ? `当前 ${topology} 未启用 @${slotName[directPrefix.target]}。`
    : unconfiguredSlots.length ? `请先在槽位设置中为 ${unconfiguredSlots.map(slot => slotName[slot]).join('、')} 选择已登录账户。` : '';
  const canSend = Boolean(settingsReady && !busy && !pausedCall && !slotChoiceSaving && !runSettingsSaving && !attachmentBusy && task.trim() &&
    !current?.archived_at && !sessionAction && !targetError && (!editingStopped || !current?.active));
  useEffect(() => {
    if (sendTarget !== 'main' && !slots.includes(sendTarget)) setSendTarget('main');
  }, [topology, sendTarget]);
  useEffect(() => {
    if (!showRunSettings && inspector === 'run') setInspector(null);
  }, [inspector, showRunSettings]);
  const changeTask = (value: string) => {
    const direct = directTargetPrefix(value, slots);
    if (direct?.enabled) {
      setSendTarget(direct.target);
      setTask(direct.text);
    } else setTask(value);
  };
  const saveDraftSlotChoice = (slot: Slot, patch: Partial<Pick<Role, 'model' | 'effort' | 'permission'>>) => {
    const next = { ...draftSlotChoices, [slot]: draftSlotChoice({ ...draftRoles[slot], ...patch }) };
    try {
      localStorage.setItem(draftSlotChoicesKey, JSON.stringify(next));
      setDraftSlotChoices(next);
      setError('');
    } catch (reason) {
      setError(`新会话槽位设置保存失败：${String(reason)}`);
    }
  };
  const toggleInspector = (kind: 'run' | 'slots') => {
    if (slotAccountSaving) return;
    if (inspector === kind) { setInspector(null); return; }
    if (kind === 'run') {
      if (!showRunSettings || runSettingsLocked) return;
      setRunSettingsError('');
      setRunSettingsDraft({ topology: topology === '1-agent' || topology === '3-agent' ? topology : '2-agent',
        mode: current ? current.high_order_mode === 'roundtable_consensus' ? 'roundtable_consensus' : 'hierarchical_gate' : mode,
        planApproval: current ? current.plan_approval_mode ?? 'manual' : planApproval,
        limits: current ? normalizeOrchestrationLimits(current.orchestration_limits) : orchestrationLimits });
    }
    else { setSlotAccountDraft({}); setSlotAccountError(''); }
    setInspector(kind);
  };
  const closeInspector = () => {
    (inspector === 'slots' ? slotSettingsButton : runSettingsButton).current?.focus({ preventScroll: true });
    setInspector(null);
  };
  const saveSessionRunSettings = async (patch: object, onSaved?: () => void) => {
    if (!current || !showRunSettings || runSettingsLocked) return;
    const generation = navigationVersion.current;
    setRunSettingsSaving(true);
    setRunSettingsError('');
    setError('');
    try {
      await api(`/api/sessions/${current.id}/run-settings`, {method: 'PATCH', body: JSON.stringify(patch)});
      if (generation !== navigationVersion.current) return;
      await loadSession(current.id);
      if (generation === navigationVersion.current) onSaved?.();
    } catch (reason) {
      if (generation !== navigationVersion.current) return;
      if (onSaved) setRunSettingsError(String(reason));
      else setError(String(reason));
    } finally { setRunSettingsSaving(false); }
  };
  const confirmRunSettings = () => {
    if (!showRunSettings || runSettingsLocked) return;
    if (current) {
      void saveSessionRunSettings({topology: runSettingsDraft.topology, high_order_mode: runSettingsDraft.mode,
        plan_approval_mode: runSettingsDraft.planApproval, orchestration_limits: runSettingsDraft.limits}, closeInspector);
      return;
    }
    localStorage.setItem('workbench-draft-topology', runSettingsDraft.topology);
    localStorage.setItem('workbench-high-order-mode', runSettingsDraft.mode);
    localStorage.setItem('workbench-orchestration-limits', JSON.stringify(runSettingsDraft.limits));
    setDraftTopology(runSettingsDraft.topology);
    setLevel(taskLevelForTopology(runSettingsDraft.topology, effectiveLevel));
    setMode(runSettingsDraft.mode);
    setPlanApproval(runSettingsDraft.planApproval);
    setOrchestrationLimits(runSettingsDraft.limits);
    closeInspector();
  };
  const changeLivePlanApproval = async (selected: PlanApprovalMode) => {
    if (!current || !showApprovalSettings || runSettingsSaving) return;
    const generation = navigationVersion.current;
    const id = current.id;
    setError('');
    setRunSettingsSaving(true);
    try {
      await api(`/api/sessions/${id}/run-settings`, {method: 'PATCH', body: JSON.stringify({plan_approval_mode: selected})});
      if (generation === navigationVersion.current) await loadSession(id);
    } catch (reason) {
      if (generation === navigationVersion.current) setError(String(reason));
    } finally { setRunSettingsSaving(false); }
  };
  const confirmSlotAccounts = async () => {
    if (busy || slotChoiceSaving || slotAccountSaving || current?.archived_at || sessionAction) return;
    const changes = slots.flatMap(slot => {
      const account = accounts.find(item => item.accountId === slotAccountDraft[slot]);
      const role = current ? sessionRole(slot) : draftRoles[slot];
      return account && account.accountId !== role.accountId ? [{ slot, account }] : [];
    });
    if (!changes.length) { closeInspector(); return; }
    if (current?.active) return;
    if (!current) {
      const saved = { ...draftSlotAccounts };
      for (const { slot, account } of changes) {
        saved[slot] = account.accountId;
      }
      localStorage.setItem('workbench-draft-slot-accounts', JSON.stringify(saved));
      setDraftSlotAccounts(saved);
      closeInspector();
      return;
    }
    const id = current.id;
    const generation = navigationVersion.current;
    setBusy(true);
    setSlotAccountSaving(true);
    setSlotAccountError('');
    try {
      for (const { slot, account } of changes) {
        const known = accountCatalogs[account.accountId];
        const catalog = known?.models.length ? known : await loadModels(account);
        if (generation !== navigationVersion.current) return;
        const defaults = withSlotDefaults(bindAccount(defaultRole(slot), account), catalog);
        await api(`/api/sessions/${id}/slots/${slot}`, { method: 'PUT', body: JSON.stringify({ account_id: account.accountId,
          turn_options: { model: defaults.model || undefined, reasoning_effort: defaults.effort || undefined,
            permission_preset: defaults.permission || undefined },
        }) });
        if (generation !== navigationVersion.current) return;
        setSlotAccountDraft(previous => { const next = { ...previous }; delete next[slot]; return next; });
      }
      await loadSession(id);
      if (generation === navigationVersion.current) closeInspector();
    } catch (reason) {
      if (generation === navigationVersion.current) {
        await loadSession(id);
        if (generation === navigationVersion.current) setSlotAccountError(`更换槽位账户失败：${String(reason)}`);
      }
    } finally { setBusy(false); setSlotAccountSaving(false); }
  };
  const saveSlotChoice = async (slot: Slot, patch: Partial<Pick<Role, 'model' | 'effort' | 'permission'>>) => {
    if (!current || current.archived_at || busy || slotChoiceSaving || sessionAction) return;
    const sessionId = current.id;
    setSlotChoiceSaving(true);
    setSlotChoiceError(null);
    try {
      const result = await api(`/api/sessions/${sessionId}/slots/${slot}`, { method: 'PATCH', body: JSON.stringify({
        model: patch.model, reasoning_effort: patch.effort, permission_preset: patch.permission,
      }) });
      setCurrent(previous => previous?.id === sessionId ? {
        ...previous, slot_turn_options: { ...previous.slot_turn_options, [slot]: result.turn_options },
      } : previous);
    } catch (reason) {
      setSlotChoiceError({sessionId, message: `槽位设置保存失败：${String(reason)}`});
    } finally { setSlotChoiceSaving(false); }
  };
  const markSettingsEdited = () => {
    settingsEditVersion.current++;
    setSettingsDirty(true);
    setSettingsSaveFailed(false);
    setSettingsError('');
    setSettingsNotice('');
  };
  const updateAccount = (id: string, patch: Partial<Role>) => {
    setSelectedAccount(previous => previous?.accountId === id ? { ...previous, ...patch } : previous);
    setAccountFeedback(null);
  };
  const cancelAccount = () => {
    setSelectedAccount(null);
    setAccountFeedback(null);
  };
  const saveAccount = async () => {
    if (!selectedAccount || !accountDirty || settingsWriteInFlight.current) return;
    const { accountId, label, enabledModels, modelsDisabled } = selectedAccount;
    settingsWriteInFlight.current = true;
    setAccountSaving(true);
    setSettingsSaving(true);
    setAccountFeedback(null);
    try {
      const result = await api('/api/settings', { method: 'PUT', body: JSON.stringify({
        account_preferences: { [accountId]: { label, enabled_models: enabledModels, models_disabled: modelsDisabled } },
      }) });
      const nextAccounts = accountsFromSettings(result);
      const saved = nextAccounts.find(account => account.accountId === accountId);
      if (!saved) throw new Error('保存后未返回该账户。');
      setAccounts(nextAccounts);
      setSelectedAccount(saved);
      const nextRoles = rolesFromSettings(result);
      rolesRef.current = nextRoles;
      setRoles(nextRoles);
      setAccountFeedback({ text: '账户配置已保存。' });
    } catch (error) {
      setAccountFeedback({ text: `保存失败：${error instanceof Error ? error.message : String(error)}`, failed: true });
    } finally {
      settingsWriteInFlight.current = false;
      setAccountSaving(false);
      setSettingsSaving(false);
    }
  };
  const openSettings = () => {
    if (page === 'settings') return;
    setLoginHint('');
    cancelAccount();
    setSessionActionError('');
    setInspector(null);
    closeSessionMenu();
    setSettingsTab('general');
    setPage('settings');
    void loadArchived();
  };
  const saveSettings = useCallback(async () => {
    if (settingsWriteInFlight.current) return;
    settingsWriteInFlight.current = true;
    const version = settingsEditVersion.current;
    setSettingsSaving(true);
    setSettingsError('');
    setSettingsNotice('');
    try {
      const result = await api('/api/settings', {
        method: 'PUT', body: JSON.stringify(defaultWorkspaceDraft !== defaultWorkspace ? { default_workspace: defaultWorkspaceDraft } : {}),
      });
      const next = rolesFromSettings(result);
      rolesRef.current = next;
      setRoles(next);
      setDefaultWorkspace(result.default_workspace);
      if (settingsEditVersion.current === version) {
        setDefaultWorkspaceDraft(result.default_workspace);
        setSettingsDirty(false);
        setSettingsNotice('设置已自动保存；新会话将使用这些配置。');
      }
    } catch (error) {
      if (settingsEditVersion.current === version) {
        setSettingsSaveFailed(true);
        setSettingsError(`自动保存失败：${error instanceof Error ? error.message : String(error)}`);
      }
    } finally {
      settingsWriteInFlight.current = false;
      setSettingsSaving(false);
    }
  }, [api, defaultWorkspace, defaultWorkspaceDraft]);

  const savePersona = async (slot: Slot, text: string) => {
    if (settingsWriteInFlight.current) throw new Error('正在保存其他设置，请稍后重试。');
    settingsWriteInFlight.current = true;
    setSettingsSaving(true);
    try {
      const result = await api('/api/settings', { method: 'PUT', body: JSON.stringify({ personas: { [slot]: text } }) });
      const next = { ...rolesRef.current, [slot]: { ...rolesRef.current[slot], persona: rolesFromSettings(result)[slot].persona } };
      rolesRef.current = next;
      setRoles(next);
      setPersonaDraft(previous => {
        if (previous[slot] !== text) return previous;
        const drafts = { ...previous };
        delete drafts[slot];
        return drafts;
      });
    } finally {
      settingsWriteInFlight.current = false;
      setSettingsSaving(false);
    }
  };
  useEffect(() => {
    if (!settingsReady || !settingsDirty || settingsSaving || settingsSaveFailed || attachmentBusy) return;
    const timer = window.setTimeout(() => void saveSettings(), 500);
    return () => window.clearTimeout(timer);
  }, [attachmentBusy, saveSettings, settingsDirty, settingsReady, settingsSaveFailed, settingsSaving]);

  useEffect(() => {
    if (!settingsDirty && !accountDirty) return;
    const warnBeforeClosing = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ''; };
    window.addEventListener('beforeunload', warnBeforeClosing);
    return () => window.removeEventListener('beforeunload', warnBeforeClosing);
  }, [accountDirty, settingsDirty]);
  const clearAttachments = () => {
    setAttachments([]);
    attachmentDragDepth.current = 0;
    setAttachmentDragActive(false);
  };

  const addAttachments = async (load: () => Promise<AttachmentDraft[]>) => {
    if (busy) return;
    const generation = navigationVersion.current;
    setAttachmentRequests(count => count + 1);
    setError('');
    try {
      const incoming = await load();
      if (generation === navigationVersion.current) setAttachments(previous => mergeAttachmentRefs(previous, incoming));
    } catch (reason) {
      if (generation === navigationVersion.current) setError(reason instanceof Error ? reason.message : String(reason));
    } finally { setAttachmentRequests(count => count - 1); }
  };

  const resolveAttachments = async (paths: string[]): Promise<AttachmentDraft[]> => {
    const result = await api('/api/attachments/resolve', { method: 'POST', body: JSON.stringify({ paths }) });
    return result.attachments;
  };

  const pickAttachments = () => addAttachments(async () => (await api('/api/attachments/pick', { method: 'POST' })).attachments);

  const updateDefaultWorkspace = (path: string) => {
    setDefaultWorkspaceDraft(path);
    markSettingsEdited();
  };

  const pickWorkspace = async (destination: 'conversation' | 'default') => {
    const selectingDefault = destination === 'default';
    if (attachmentBusy || (selectingDefault ? settingsSaving : busy || !!current)) return;
    const generation = navigationVersion.current;
    setAttachmentRequests(count => count + 1);
    const showError = selectingDefault ? setSettingsError : setError;
    showError('');
    try {
      const { path } = await api('/api/workspace/pick', { method: 'POST' });
      if (path && selectingDefault) updateDefaultWorkspace(path);
      else if (path && generation === navigationVersion.current) setWorkspace(path);
    } catch (reason) { showError(String(reason)); }
    finally { setAttachmentRequests(count => count - 1); }
  };

  const desktopDropPaths = (files: File[]) => new Promise<string[]>((resolve, reject) => {
    const unsupported = '当前窗口无法取得拖入文件的路径。请复制文件后在任务框按 Ctrl+V，或点击 + 选择文件。';
    if (!desktopView?.postMessageWithAdditionalObjects) { reject(new Error(unsupported)); return; }
    const id = crypto.randomUUID();
    const cleanUp = () => {
      window.clearTimeout(timer);
      desktopView.removeEventListener('message', listener);
    };
    const listener = ({data}: MessageEvent) => {
      if (data?.type !== 'attachment-drop' || data.id !== id) return;
      cleanUp();
      if (Array.isArray(data.paths) && data.paths.length && data.paths.every((path: unknown) => typeof path === 'string')) resolve(data.paths);
      else reject(new Error(unsupported));
    };
    const timer = window.setTimeout(() => { cleanUp(); reject(new Error(unsupported)); }, 3000);
    desktopView.addEventListener('message', listener);
    try { desktopView.postMessageWithAdditionalObjects(`attachments:drop:${id}`, files); }
    catch { cleanUp(); reject(new Error(unsupported)); }
  });

  const handleAttachmentDrop = (data: DataTransfer) => {
    const incoming = localAttachmentPaths(data);
    if (desktopView?.postMessageWithAdditionalObjects && incoming.fileCount) {
      const files = Array.from(data.files);
      void addAttachments(async () => resolveAttachments(await desktopDropPaths(files)));
      return true;
    }
    if (incoming.paths.length) {
      void addAttachments(() => resolveAttachments(incoming.paths));
      return true;
    }
    if (hasFileTransfer(data)) {
      setError('浏览器未提供拖入文件的本机路径，未上传任何内容。请复制文件后在任务框按 Ctrl+V，或点击 + 选择文件。');
      return true;
    }
    return false;
  };

  const handleAttachmentPaste = (data: DataTransfer) => {
    const incoming = clipboardAttachmentTransfer(data);
    if (!incoming) return false;
    if (incoming.paths.length) {
      void addAttachments(() => resolveAttachments(incoming.paths));
      return true;
    }
    void addAttachments(async () => {
      const {attachments} = await api('/api/attachments/clipboard', { method: 'POST' });
      if (!attachments.length && incoming.hasFiles) throw new Error('剪贴板中没有可引用的本机文件路径。');
      return attachments;
    });
    return incoming.hasFiles;
  };

  const removeAttachment = (id: string) => {
    setAttachments(previous => previous.filter(item => item.id !== id));
  };

  const start = async () => {
    if (!canSend) return;
    if (current && !editingStopped && shouldEnqueue(queuesRef.current[current.id], current)) {
      const message = {id: crypto.randomUUID(), task: task.trim(), target, attachments};
      updateQueue(current.id, previous => ({...previous,
        paused: (previous.messages.length > 0 && previous.paused) || stoppingSession === current.id || current.state === 'ABORTING',
        messages: [...previous.messages, message]}));
      setTask(''); clearAttachments(); setError('');
      return;
    }
    if (!settingsReady) { setError(settingsError || '正在读取登录与 Harness 设置。'); return; }
    if (targetError) { setError(targetError); return; }
    const generation = navigationVersion.current;
    setBusy(true); setError('');
    try {
      const attachmentPayload = attachments.map(item => ({ path: item.path }));
      const rememberAttachments = (id: string, afterSeq: number | null) => {
        if (attachments.length) submittedAttachments.current.set(id, {text: task.trim(), target, afterSeq, files: attachments});
        else submittedAttachments.current.delete(id);
      };
      if (current) {
        await api(`/api/sessions/${current.id}/messages`, {
          method: 'POST', body: JSON.stringify({ task, target_slot: target === 'main' ? null : target,
            attachments: attachmentPayload, ...(editingStopped ? {retry_stopped: true} : {}) }),
        });
        rememberAttachments(current.id, current.events.reduce((max, event) => Math.max(max, event.seq), 0));
        if (generation !== navigationVersion.current) return;
        if (editingStopped) {
          followTimelineRef.current = true;
          scrollTimelineToLatest();
        }
        setTask('');
        setRetryDraft(null);
        clearAttachments();
        await loadSession(current.id);
        return;
      }
      const runtimes = slots.map(slot => bindingPayload(draftRoles[slot]));
      const created = await api('/api/sessions', {
        method: 'POST', body: JSON.stringify({
          workspace, task, topology, high_order_mode: mode, plan_approval_mode: planApproval, level: effectiveLevel, runtimes,
          attachments: attachmentPayload, orchestration_limits: orchestrationLimits,
          ...(!desktopView && browserSite.trim() ? {browser_site:browserSite.trim(),browser_slot:slots.includes(browserSlot) ? browserSlot : 'Top'} : {}),
          ...(target !== 'main' ? { target_slot: target } : {}),
        }),
      });
      rememberAttachments(created.session_id, null);
      if (generation !== navigationVersion.current) { await loadSessions(); return; }
      setInspector(null);
      setTask('');
      setRetryDraft(null);
      clearAttachments();
      await loadSessions();
      if (generation !== navigationVersion.current) return;
      await loadSession(created.session_id);
      if (generation === navigationVersion.current) setBrowserSite('');
    } catch (e) { if (generation === navigationVersion.current) setError(String(e)); } finally { setBusy(false); }
  };

  const decide = async (decision: Decision, approved: boolean) => {
    if (!current) return;
    const feedback = (notes[decision.id] || '').trim();
    if (decision.kind === 'gate' && !approved && !feedback) return;
    try {
      await api(`/api/sessions/${current.id}/decisions/${decision.id}`, { method: 'POST', body: JSON.stringify({ approved, feedback }) });
      await loadSession(current.id);
    } catch (e) { setError(String(e)); }
  };

  const [notes, setNotes] = useState<Record<string, string>>({});
  const focusComposer = () => requestAnimationFrame(() => document.querySelector<HTMLTextAreaElement>('textarea[aria-label="任务描述"]')?.focus({ preventScroll: true }));
  const editQueued = (message: QueuedMessage<AttachmentDraft>) => {
    if (!current || busy || attachmentBusy || sessionAction) return;
    if ((task.trim() || attachments.length) && !window.confirm('撤回后将替换当前输入框里的草稿和附件。继续吗？')) return;
    const latest = queuesRef.current[current.id];
    if (!latest || latest.sending === message.id || !latest.messages.some(item => item.id === message.id)) return;
    updateQueue(current.id, previous => removeQueuedMessage(previous, message.id));
    clearAttachments(); setAttachments(message.attachments); setTask(message.task); setSendTarget(message.target);
    setRetryDraft(null); setError(''); focusComposer();
  };
  const editMessage = (text: string, target?: SendTarget) => {
    if (current?.active || busy || (task.trim() && !window.confirm('替换当前输入框里的草稿？'))) return;
    if (!target) { navigationVersion.current++; setCurrent(null); resetDraftSettings(); }
    setRetryDraft(null);
    setSendTarget(target || 'main'); setTask(text); clearAttachments(); setError('');
    focusComposer();
  };

  const editStopped = () => {
    if (!current || !stopped || busy || queue?.sending || attachmentBusy || sessionAction ||
      ((task.trim() || attachments.length) && !window.confirm('替换当前输入框里的草稿和附件？'))) return;
    const saved = submittedAttachments.current.get(current.id);
    const matchingFiles = saved && saved.text === stopped.text && saved.target === stopped.target &&
      (stopped.seq === null ? saved.afterSeq === null : saved.afterSeq !== null && stopped.seq > saved.afterSeq &&
        current.events.filter(event => event.kind === 'user_message' && event.seq > saved.afterSeq!).length === 1);
    clearAttachments();
    if (matchingFiles) setAttachments(saved.files);
    setRetryDraft({sessionId: current.id});
    setTask(stopped.text);
    setSendTarget(stopped.target);
    setError(stopped.hasAttachments && !matchingFiles ? '原请求的附件路径不可用，请重新添加需要的附件。' : '');
    focusComposer();
  };

  const controlCall = async (action: 'call' | 'workflow' | 'retry') => {
    if (!current?.active || stoppingSession === current.id || current.state === 'ABORTING') return;
    if (action === 'retry' && !pausedCall?.ready) return;
    const generation = navigationVersion.current;
    const route = action === 'workflow' ? 'abort' : action === 'call' ? 'current-call/stop'
      : `current-call/${encodeURIComponent(pausedCall!.id)}/retry`;
    closeStopMenu();
    setError('');
    setStoppingSession(current.id);
    try {
      await api(`/api/sessions/${current.id}/${route}`, { method: 'POST' });
      if (action === 'workflow') updateQueue(current.id, previous => ({...previous, paused: true}));
      if (generation === navigationVersion.current) await loadSession(current.id);
    }
    catch (e) { if (generation === navigationVersion.current) setError(String(e)); }
    finally { setStoppingSession(previous => previous === current.id ? null : previous); }
  };
  const stopping = !!current && (stoppingSession === current.id || current.state === 'ABORTING');
  useEffect(() => { closeStopMenu(); }, [page, current?.id, current?.active, closeStopMenu]);
  const sendLabel = busy ? '正在提交' : editingStopped ? '重新发送' : shouldQueue ? '加入消息队列'
    : singleAgent ? '发送' : target === 'main' ? '开始协作' : `直连 ${slotName[target]}`;

  const themeSelect = (
    <Menu className="theme-select" aria-label="界面主题" value={theme} onValueChange={selected => setTheme(selected as Theme)}>
      <option value="system">跟随系统</option><option value="light">浅色主题</option><option value="dark">深色主题</option>
    </Menu>
  );

  if (!token) return (
    <main className="token-screen">
      <section className="token-card">
        <div className="brand-mark">TA</div><h1>Tri-Agent Workbench</h1>
        <p>输入启动终端显示的访问令牌，连接本机中枢。</p>
        <input autoFocus type="password" placeholder="访问令牌" value={tokenDraft} onChange={e => setTokenDraft(e.target.value)}
          onKeyDown={e => { if (e.key === 'Enter' && tokenDraft) { sessionStorage.setItem('workbench-token', tokenDraft); setToken(tokenDraft); } }} />
        <button className="primary" onClick={() => { if (tokenDraft) { sessionStorage.setItem('workbench-token', tokenDraft); setToken(tokenDraft); } }}>连接本机</button>
        {themeSelect}
      </section>
    </main>
  );

  const appendedAttachmentIds = new Set(current?.events.flatMap(event => event.kind === 'user_message' && Array.isArray(event.payload.attachments)
    ? event.payload.attachments.map((file: AttachmentMeta) => file.id) : []) ?? []);
  const initialAttachments = current && current.history_before == null
    ? current.attachments.filter(file => !appendedAttachmentIds.has(file.id)) : [];
  const draftMentions = [...new Map(fileMentions(task).map(file => [JSON.stringify([file.path, file.line, file.column]), file])).entries()];
  return (
    <OpenConversationUrl.Provider value={desktopView ? url => desktopView.postMessage(`panel:link:${url}`) : null}>
    <ConversationFileCheck.Provider value={checkConversationFile}><ConversationFileAction.Provider value={(target, action) => {
      const scope = navigationVersion.current;
      setFileError(null);
      void api('/api/panel/conversation-file', {method: 'POST', body: JSON.stringify({
        ...target, action, session_id: current?.id ?? '', workspace,
      })}).catch(reason => {
        if (scope === navigationVersion.current) setFileError({scope, message: String(reason instanceof Error ? reason.message : reason)});
      });
    }}><div className={`app-shell${desktopView && page === 'workbench' ? ` desktop-workbench${sidebarOpen ? '' : ' sidebar-collapsed'}${panelExpanded ? ' right-pane-expanded' : ''}` : ''}${page === 'settings' ? ' settings-shell' : ''}`}
      style={page === 'workbench' && sidebarOpen ? { gridTemplateColumns: `${sidebarWidth}px minmax(0, 1fr)` } : undefined}>
      {page === 'workbench' && <>
      <aside className="sidebar" id="session-sidebar" aria-label="历史会话" hidden={!sidebarOpen}>
        <div className="brand">
          {!desktopView && sidebarOpen && <PaneToggle side="left" expanded controls="session-sidebar" onClick={toggleSidebar} buttonRef={sidebarToggleButton} />}
          <img className="brand-app-icon" src="/workbench-icon.svg" alt="" width="33" height="33" /><div><strong>Tri-Agent</strong><span>WORKBENCH</span></div>
        </div>
        <button className="new-task" onClick={() => { resetHistoryNavigation(); selectedSession.current = undefined; resetDraftSettings(); setPage('workbench'); setCurrent(null); setWorkspace(''); setTask(''); setSendTarget('main'); setRetryDraft(null); clearAttachments(); setSessionActionError(''); setError(''); }}><span>＋</span> 新建任务</button>
        <div className="section-label">历史会话</div>
        <div className="session-list">
          {sessions.map(session => {
            const actionsDisabled = busy || !!sessionAction || (current?.id === session.id && current.active);
            return <div key={session.id} className="session-row">
            <button type="button" className={`session-item ${(openingHistory?.session.id ?? current?.id) === session.id ? 'selected' : ''}`}
              aria-haspopup="menu" aria-expanded={sessionMenu?.id === session.id}
              onClick={() => openSession(session)} onContextMenu={event => {
                event.preventDefault();
                setSessionMenu({ id: session.id, x: event.clientX, y: event.clientY, trigger: event.currentTarget });
              }} onKeyDown={event => {
                if (event.key !== 'ContextMenu' && !(event.shiftKey && event.key === 'F10')) return;
                event.preventDefault();
                const bounds = event.currentTarget.getBoundingClientRect();
                setSessionMenu({ id: session.id, x: bounds.left, y: bounds.bottom, trigger: event.currentTarget });
              }}>
              <span className="state-dot" />
              <span className="session-item-details"><strong>{session.task}</strong><small>{session.topology} · {taskLevelName(taskLevelForTopology(session.topology, session.level))} · {session.state === 'DONE' ? '运行结束' : session.state}</small></span>
            </button>
            <div className="session-row-actions">
              <button type="button" aria-label={`归档会话：${session.task}`} disabled={actionsDisabled} onClick={() => void manageSession(session, 'archive')}>
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                  <rect x="3" y="4" width="18" height="5" rx="1" /><path d="M5 9v11h14V9m-9 4h4" />
                </svg>
              </button>
              <button type="button" className="session-row-delete" aria-label={`删除会话：${session.task}`} disabled={actionsDisabled} onClick={() => setPendingDelete(session)}>
                <svg aria-hidden="true" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13m-8 4v5m4-5v5" />
                </svg>
              </button>
            </div>
            </div>;
          })}
          {!sessions.length && <p className="empty">暂无历史会话</p>}
        </div>
        <button type="button" className="settings-nav" onClick={openSettings}>
          <span aria-hidden="true"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round">
            <path d="M10 2h4l.6 2.7 1.5.6 2.4-1.5 2.7 2.7-1.5 2.4.6 1.5 2.7.6v2l-2.7.6-.6 1.5 1.5 2.4-2.7 2.7-2.4-1.5-1.5.6L14 22h-4l-.6-2.7-1.5-.6-2.4 1.5-2.7-2.7 1.5-2.4-.6-1.5L1 13v-2l2.7-.6.6-1.5-1.5-2.4 2.7-2.7 2.4 1.5 1.5-.6L10 2Z" />
            <circle cx="12" cy="12" r="3" />
          </svg></span><strong>设置</strong>
        </button>
        <div className="sidebar-resizer" role="separator" aria-label="调整历史会话栏宽度" aria-orientation="vertical"
          aria-controls="session-sidebar" aria-valuemin={sidebarMinWidth} aria-valuemax={maxSidebarWidth} aria-valuenow={sidebarWidth} tabIndex={0}
          onPointerDown={event => {
            if (event.button !== 0 || sidebarDrag.current) return;
            event.currentTarget.focus({preventScroll: true});
            event.currentTarget.setPointerCapture(event.pointerId);
            sidebarDrag.current = { pointerId: event.pointerId, offset: event.clientX - sidebarWidth };
            event.preventDefault();
          }} onPointerMove={event => {
            const drag = sidebarDrag.current;
            if (!drag || drag.pointerId !== event.pointerId) return;
            const width = clampSidebarWidth(Math.round(event.clientX - drag.offset));
            if (width !== sidebarWidth) setPreferredSidebarWidth(width);
          }} onLostPointerCapture={event => {
            if (sidebarDrag.current?.pointerId === event.pointerId) sidebarDrag.current = null;
          }} onKeyDown={event => {
            const width = event.key === 'ArrowLeft' ? sidebarWidth - 16 : event.key === 'ArrowRight' ? sidebarWidth + 16
              : event.key === 'Home' ? sidebarMinWidth : event.key === 'End' ? maxSidebarWidth : null;
            if (width === null) return;
            event.preventDefault();
            if (clampSidebarWidth(width) !== sidebarWidth) setPreferredSidebarWidth(clampSidebarWidth(width));
          }} />
      </aside>
      {sessionMenu && menuSession && <SessionContextMenu anchor={sessionMenu} onClose={closeSessionMenu}
        disabled={busy || !!sessionAction || (current?.id === menuSession.id && current.active)}
        onAction={action => {
          closeSessionMenu();
          sessionMenu.trigger.focus({preventScroll: true});
          if (action === 'delete') setPendingDelete(menuSession);
          else void manageSession(menuSession, action);
        }} />}
      </>}
      {pendingDelete && <SessionDeleteDialog task={pendingDelete.task} error={deleteError} deleting={sessionAction === pendingDelete.id}
        disabled={busy || !!sessionAction || (current?.id === pendingDelete.id && current.active)}
        onCancel={() => { setPendingDelete(null); setDeleteError(''); }}
        onConfirm={deleteNative => void manageSession(pendingDelete, 'delete', deleteNative)} />}

      {page === 'settings' && <main className="main-panel settings-view">
        <header className="topbar settings-topbar">
          <button className="settings-back" aria-label="返回工作台" title="返回工作台" disabled={accountSaving} onClick={() => {
            if (accountDirty && !window.confirm('模型账户有未保存的修改，确定放弃并返回工作台？')) return;
            cancelAccount();
            setPage('workbench');
          }}><ConsoleGlyph name="back" /></button>
          <div className="settings-breadcrumb"><span>设置</span><span aria-hidden="true">/</span><strong>{settingsTabs.find(tab => tab.id === settingsTab)?.label}</strong></div>
        </header>
        <section className="settings-scroll">
          <div className="settings-frame"><div className="settings-tabs-bar">
            <div className="settings-tabs" role="tablist" aria-label="设置分类" aria-orientation={horizontalSettings ? 'horizontal' : 'vertical'}>
              {settingsTabs.map(({ id, label }, index) => <button key={id} id={`settings-tab-${id}`} type="button" role="tab"
                aria-selected={settingsTab === id} aria-controls={`settings-panel-${id}`} tabIndex={settingsTab === id ? 0 : -1}
                onClick={() => setSettingsTab(id)} onKeyDown={event => {
                  const count = settingsTabs.length;
                  const nextIndex = ['ArrowRight', 'ArrowDown'].includes(event.key) ? (index + 1) % count : ['ArrowLeft', 'ArrowUp'].includes(event.key) ? (index + count - 1) % count
                    : event.key === 'Home' ? 0 : event.key === 'End' ? count - 1 : null;
                  if (nextIndex === null) return;
                  event.preventDefault();
                  const next = settingsTabs[nextIndex].id;
                  setSettingsTab(next);
                  document.getElementById(`settings-tab-${next}`)?.focus();
                }}><ConsoleGlyph name={id} /><span>{label}</span></button>)}
            </div>
            {settingsDirty && <span className="settings-unsaved" role="status">{settingsSaveFailed ? '有未保存修改' : settingsSaving ? '正在自动保存…' : '等待自动保存…'}</span>}
          </div>
          <div className="settings-body">
          {settingsError && <div className="settings-error" role="alert"><span>{settingsError}</span>{!settingsReady ? <button onClick={loadSettings}>重新读取</button> : settingsSaveFailed &&
            <button type="button" onClick={() => { setSettingsSaveFailed(false); setSettingsError(''); }}>重试</button>}</div>}
          {settingsNotice && <div className="settings-notice" role="status">{settingsNotice}</div>}
          {settingsTabs.map(({id}) => <section key={id} id={`settings-panel-${id}`} role="tabpanel" aria-labelledby={`settings-tab-${id}`} tabIndex={0} hidden={settingsTab !== id}>
          {settingsTab === id && (id === 'maintenance' ? <Maintenance api={api} logins={logins} checkLogin={probeLogin}/> : id === 'archives' ? <section className="archive-settings" aria-labelledby="archive-settings-title">
            <h2 id="archive-settings-title">已归档会话</h2>
            {sessionActionError && <p className="settings-error" role="alert">{sessionActionError}</p>}
            {archiveLoadError ? <p className="settings-error" role="alert">{archiveLoadError} <button onClick={loadArchived}>重试</button></p>
             : archivedSessions === null ? <p>正在读取归档…</p>
             : !archivedSessions.length ? <p>暂无已归档会话</p>
             : <ul>{archivedSessions.map(session => <li key={session.id}>
                 <div><strong>{session.task}</strong><small>{session.workspace}</small></div>
                 <button type="button" disabled={!!sessionAction} onClick={() => openSession(session)}>查看</button>
                 <button type="button" disabled={!!sessionAction || busy} onClick={() => manageSession(session, 'restore')}>恢复</button>
                 <button type="button" className="archive-delete-button" disabled={!!sessionAction || busy}
                   aria-label={`删除归档会话：${session.task}`} onClick={() => setPendingDelete(session)}>删除</button>
               </li>)}</ul>}
          </section> : !settingsReady ? (!settingsError && <p className="settings-loading">正在读取本机设置…</p>) : id === 'general' ? <section className="default-workspace-setting">
            <strong>默认工作区</strong>
            <div className="workspace-path-row">
              <WorkspacePath path={defaultWorkspaceDraft || builtInWorkspace} label="更改默认工作区" disabled={settingsSaving || attachmentBusy} onPick={() => void pickWorkspace('default')} />
              {!!defaultWorkspaceDraft && defaultWorkspaceDraft.toLowerCase() !== builtInWorkspace.toLowerCase() && <button type="button" className="workspace-reset" disabled={settingsSaving || attachmentBusy} onClick={() => updateDefaultWorkspace('')}>恢复默认</button>}
            </div>
            <small>点击路径更改目录。新对话未指定工作区时使用此目录。</small>
            <div className="settings-theme"><span>外观</span>{themeSelect}</div>
          </section> : id === 'personas' ? <RolePromptSettings api={api} savingSettings={settingsSaving}
            getSavedPersona={slot => roles[slot].persona} getPersona={slot => personaDraft[slot] ?? roles[slot].persona}
            onPersonaChange={(slot, value) => setPersonaDraft(previous => ({ ...previous, [slot]: value }))}
            onPersonaSave={savePersona} /> : id === 'tools' ? <>
            <div className="settings-section-header tools-settings-intro">
              <h2>工具与用量</h2>
              {current && <p>当前会话：{current.task}</p>}
              {current && <span className={`status-badge ${current.active ? 'running' : ''}`}>{current.archived_at ? '已归档' : current.state === 'DONE' ? '运行结束' : current.state}</span>}
            </div>
            <div className="tools-settings tools-settings-content">
              <section aria-label="工具">
                {!desktopView && !current && <fieldset className="guardrails browser-tool-settings"><legend>同会话隔离 Edge</legend>
                  <div className="browser-tool-fields">
                    <label>授权网站<input type="url" value={browserSite} onChange={e => setBrowserSite(e.target.value)} placeholder="https://www.bilibili.com" /></label>
                    <div><span aria-hidden="true">使用浏览器的槽位</span><Menu aria-label="使用浏览器的槽位" value={slots.includes(browserSlot) ? browserSlot : 'Top'} onValueChange={value => setBrowserSlot(value as Slot)}>{slots.map(slot => <option key={slot} value={slot}>{slotDisplayName(slot)}</option>)}</Menu></div>
                  </div>
                  <p>留空则不启用。仅所选 Codex 槽位使用独立 Edge，网页摘要会返回给模型。</p>
                </fieldset>}
                {current && !current.archived_at && <NativeActions key={`native-${current.id}`} session={current.id} state={current.state} api={api} active={current.active} />}
              </section>
              <ProviderUsage api={api} revision={current?.events.filter(event => event.kind === 'usage').length} />
              {current && <ProviderUsage key={current.id} api={api} sessionId={current.id} revision={current.events.filter(event => event.kind === 'usage').length} />}
            </div>
          </> : <>
          {selectedAccount ? <div className="account-settings-page">
            <div className="account-settings-nav"><button type="button" disabled={accountSaving} onClick={() => {
              if (!accountDirty || window.confirm('确定放弃未保存的账户修改？')) cancelAccount();
            }}>← 返回账户列表</button></div>
            <fieldset className="account-settings-detail" disabled={accountSaving}>
              <AccountSettingsCard key={selectedAccount.accountId} role={{...selectedAccount, routeKind: logins[selectedAccount.harness]?.source || selectedAccount.routeKind}} api={api}
                savedCatalog={savedSelectedAccount && sameModelConnection(selectedAccount, savedSelectedAccount)
                  ? accountCatalogs[selectedAccount.accountId] || readSavedCatalog(savedSelectedAccount) ||
                    { ...emptyCatalog, models: savedSelectedAccount.enabledModels }
                  : emptyCatalog}
                onPreview={catalog => {
                  if (!catalog?.models.length || !savedSelectedAccount || !sameModelConnection(selectedAccount, savedSelectedAccount)) return;
                  setAccountCatalogs(previous => ({ ...previous, [savedSelectedAccount.accountId]: catalog }));
                  rememberCatalog(savedSelectedAccount, catalog);
                }}
                onChange={updateAccount} />
            </fieldset>
            <div className="account-settings-actions">
              {accountFeedback && <span role={accountFeedback.failed ? 'alert' : 'status'} className={accountFeedback.failed ? 'error-line' : undefined}>{accountFeedback.text}</span>}
              {!accountFeedback && accountDirty && <span role="status">有未保存修改</span>}
              <button type="button" disabled={accountSaving} onClick={cancelAccount}>取消</button>
              <button type="button" className="primary" disabled={!settingsReady || !accountDirty || settingsSaving} onClick={() => void saveAccount()}>{accountSaving ? '正在保存…' : '保存'}</button>
            </div>
          </div> : <div className="account-settings-page">
            <div className="account-settings-nav"><h2>本机 Harness 账户</h2><button type="button" onClick={() => accounts.forEach(account => void probeLogin(account.harness))}>刷新登录状态</button></div>
            <p className="settings-note">仅复用本机登录；工作台不要求输入密钥。</p>
            <ul className="account-list">{accounts.map(account => {
              const status = logins[account.harness];
              const loginStatus = !status ? '检测中…' : status.failed ? '检测失败' : !status.installed ? '未检测到 CLI' : !status.logged_in ? '未登录' : status.source === 'ccswitch' ? 'CC Switch' : '本机原生登录';
              return <li key={account.accountId}>
                <button type="button" className="account-list-item" disabled={!status?.logged_in} onClick={() => setSelectedAccount(account)}>
                  <span><strong>{account.label || '未命名账户'}</strong><small>{harnessNames[account.harness]} · {loginStatus}</small></span>
                  {status?.logged_in && <span>配置 ›</span>}</button>
                {!status?.logged_in && <button type="button" disabled={!status} onClick={() => {setLoginHint(account.harness); void probeLogin(account.harness);}}>登录</button>}
              </li>;
            })}</ul>
            {loginHint && !logins[loginHint]?.logged_in && <p className="settings-note" role="status">{loginHelp[loginHint]} 若未安装 CLI，可前往「修复与初始化」。</p>}
          </div>}
          </>)}
          </section>)}
          </div></div>
        </section>
      </main>}

      {page === 'workbench' && <main className={`main-panel ${current ? 'thread-view' : openingHistory ? 'history-opening' : 'new-view'}`}
        onDragEnter={event => {
          if (!hasFileTransfer(event.dataTransfer)) return;
          event.preventDefault();
          attachmentDragDepth.current += 1;
          if (!busy && !current?.archived_at) setAttachmentDragActive(true);
        }}
        onDragOver={event => {
          if (!hasFileTransfer(event.dataTransfer)) return;
          event.preventDefault();
          event.dataTransfer.dropEffect = busy || current?.archived_at ? 'none' : 'copy';
        }}
        onDragLeave={() => {
          attachmentDragDepth.current = Math.max(0, attachmentDragDepth.current - 1);
          if (!attachmentDragDepth.current) setAttachmentDragActive(false);
        }}
        onDrop={event => {
          attachmentDragDepth.current = 0;
          setAttachmentDragActive(false);
          if (busy || current?.archived_at) {
            if (hasFileTransfer(event.dataTransfer)) event.preventDefault();
          } else if (!event.defaultPrevented && handleAttachmentDrop(event.dataTransfer)) event.preventDefault();
        }}>
        {attachmentDragActive && !busy && !current?.archived_at && <div className="attachment-drop-status"><strong>释放以添加本机文件引用</strong><span>只解析路径，不复制、不上传文件</span></div>}
        <header className="topbar conversation-topbar">
          {!desktopView && !sidebarOpen && <PaneToggle side="left" expanded={false} controls="session-sidebar" onClick={toggleSidebar} buttonRef={sidebarToggleButton} />}
          <div className="conversation-title"><strong>{current?.task ?? openingHistory?.session.task ?? '新会话'}</strong>{(current || openingHistory) && <span>{current?.workspace ?? openingHistory?.session.workspace}</span>}</div>
          <div className="top-actions">
            {desktopView && !panelExpanded && !openingHistory && <PaneToggle side="right" expanded={false} onClick={() => desktopView.postMessage('panel:toggle')} />}
          </div>
        </header>
        {current && (current.archived_at || sessionActionError) && <div className="session-management">
          {current.archived_at && <span>已归档 · 只读</span>}
          {sessionActionError && <span className="error-line" role="alert">{sessionActionError}</span>}
        </div>}

        {fileError?.scope === navigationVersion.current && <div className="file-action-error error-line" role="alert">{fileError.message}
          <button type="button" aria-label="关闭文件提示" onClick={() => setFileError(null)}>×</button></div>}
        <section className="timeline" ref={timelineRef} aria-busy={Boolean(openingHistory && !openingHistory.error)} onScroll={event => {
          const {scrollHeight, scrollTop, clientHeight} = event.currentTarget;
          followTimelineRef.current = scrollHeight - scrollTop - clientHeight <= 16;
          const scrollingUp = scrollTop < historyScrollTop.current;
          historyScrollTop.current = scrollTop;
          if (scrollingUp && scrollTop <= 24 && !olderHistory.error) void loadOlderHistory();
        }}>
          <div className="timeline-inner" ref={timelineContentRef}>
            {openingHistory && <div className="history-page-control">
              {openingHistory.error ? <><span role="alert">读取会话失败：{openingHistory.error}</span><button type="button" onClick={() => openSession(openingHistory.session)}>重试</button></>
                : <span role="status">正在加载会话…</span>}
            </div>}
            {current && <article className="event user-event role-user" aria-label="你的任务">
              <div className="event-content"><EventHeading slot="User" createdAt={current.created_at} /><div className="event-bubble"><MessageBody text={current.task} user /></div>
                <UserMessageActions text={current.task} editLabel={stopped?.seq === null ? '编辑并重发' : '编辑为新任务'}
                  editDisabled={busy || current.active} onEdit={() => stopped?.seq === null ? editStopped() : editMessage(current.task)} />
              </div>
              <EventAvatar slot="User" />
            </article>}
            {current && !!initialAttachments.length && <div className="session-attachments" aria-label="本次任务附件">
              <span>任务附件</span>{initialAttachments.map(item => <AttachmentLink key={item.id} file={item} sessionId={current.id} token={token} />)}
            </div>}
            {current?.history_before != null && <div className="history-page-control">
              <button type="button" disabled={olderHistory.loading} onClick={() => void loadOlderHistory()}>{olderHistory.loading ? '正在加载更早记录…' : '加载更早记录'}</button>
              {olderHistory.error && <span role="alert">读取更早记录失败：{olderHistory.error}</span>}
            </div>}
            {current && agentTimeline(current.events).map(item => {
              if (item.kind === 'handoff') return <HandoffPrompt key={item.id} event={item.event} status={item.status}
                editable={canAnimateTurn && !item.status && !stopping} replacePrompt={async prompt => {
                  await api(`/api/sessions/${current.id}/handoff-prompts/${encodeURIComponent(item.event.payload.prompt_id)}`,
                    {method: 'PATCH', body: JSON.stringify({prompt})});
                }} />;
              if (item.kind === 'review') return <HandoffReviewBubble key={item.id} item={item}
                runtime={current.previous_slot_models?.[item.reviewer]?.find(binding => item.event.seq <= binding.through_seq)?.model
                  ?? current.slot_models?.[item.reviewer]} />;
              if (item.kind === 'turn') {
                if (!item.turn.events.length && !canAnimateTurn) return null;
                return <AgentTurnView key={`turn-${current.id}-${item.id}`} turn={item.turn}
                  phase={turnPhase(item.turn, canAnimateTurn)} runtime={current.previous_slot_models?.[item.turn.slot]
                    ?.find(binding => item.turn.events.length && item.turn.events[0].seq <= binding.through_seq)?.model
                    ?? current.slot_models?.[item.turn.slot]} />;
              }
              if (item.kind === 'user') return <article key={item.id} className="event user-event role-user" aria-label="你的消息">
                <div className="event-content"><div className="event-heading">{item.event.payload.target_slot
                  ? <small className="direct-badge">人工直连 · @{slotDisplayName(item.event.payload.target_slot)}</small>
                  : <small className="direct-badge">主流程</small>}<strong>你</strong><EventTimestamp createdAt={item.event.created_at} /></div>
                  <div className="event-bubble"><MessageBody text={String(item.event.payload.text)} user />
                    {Array.isArray(item.event.payload.attachments) && !!item.event.payload.attachments.length &&
                      <div className="user-message-attachments">{item.event.payload.attachments.map((attachment: AttachmentMeta, index: number) =>
                        attachment.id ? <AttachmentLink key={attachment.id} file={attachment} sessionId={current.id} token={token} />
                          : <span key={index}>{attachment.name}<small>{formatBytes(attachment.size)}</small></span>)}</div>}
                  </div>
                  <UserMessageActions text={String(item.event.payload.text)} editLabel="重新编辑" editDisabled={busy || current.active || !!current.archived_at}
                    onEdit={() => stopped?.seq === item.event.seq ? editStopped()
                      : editMessage(String(item.event.payload.text), item.event.payload.target_slot ?? 'main')} />
                </div><EventAvatar slot="User" />
              </article>;
              return <article key={item.id} className="event error message-event role-system">
                <EventAvatar slot="System" />
                <div className="event-content"><EventHeading slot="System" createdAt={item.event.created_at} /><div className="event-bubble"><pre><FileText text={eventText(item.event)} /></pre></div></div>
              </article>;
            })}
            {current?.pending.map(decision => {
              const gate = decision.kind === 'gate';
              const note = notes[decision.id] || '';
              const content = <>
                <div className="approval-title"><span>{decisionTitle(decision)}</span></div>
                <MessageBody text={decisionText(decision)} />
              </>;
              const feedbackInput = <textarea aria-label={gate ? '重做意见（打回时必填）' : '拒绝原因'}
                placeholder={gate ? '打回方案前，请填写重做意见。' : '拒绝原因（可选）'} maxLength={2000} value={note}
                onChange={event => setNotes(previous => ({ ...previous, [decision.id]: event.target.value }))} />;
              const actions = <div className="approval-actions">
                <button className="primary" onClick={() => decide(decision, true)}>{gate ? '批准并继续' : '允许本次'}</button>
                <button disabled={gate && !note.trim()} onClick={() => decide(decision, false)}>{gate ? '打回修改' : '拒绝'}</button>
              </div>;
              return gate ? <section className="scheme-approval" key={decision.id}>
                <div className="approval">{content}</div>
                {feedbackInput}{actions}
              </section> : <section className="approval" key={decision.id}>{content}{feedbackInput}{actions}</section>;
            })}
            {current?.events.filter(event => event.kind === 'decision_result' && event.payload.feedback).map(event => <div className="approval" key={`feedback-${event.seq}`}><strong>{event.payload.approved ? '批准意见' : '退回 / 拒绝原因'}</strong><p>{String(event.payload.feedback)}</p></div>)}
            {current?.error && !current.events.some(event => event.kind === 'error' && eventText(event) === visibleText(current.error)) &&
              <div className="run-error">{current.error}</div>}
          </div>
        </section>

        {current && !current.active && <WorkspaceChanges key={current.id} id={current.id} api={api} />}
        {!!approvedPlans.length &&
          <details className="thread-changes" key={approvedPlans[0].id}>
            <TurnPanelSummary title={bothGatesApproved ? '2 个方案审批已自动通过' : '方案审批已自动通过'} icon="check" />
            <section className="change-panel" aria-label={bothGatesApproved ? '自动通过的方案列表' : '自动通过的方案详情'}>
              {approvedPlans.map(plan => {
                const title = plan.name === 'gate1' ? '第一道门禁方案' : plan.name === 'gate2' ? '第二道门禁方案' : decisionTitle(plan);
                const body = <MessageBody text={decisionText(plan)} />;
                return bothGatesApproved ? <details className="approved-plan" name={`approved-plan-${approvedPlans[0].id}`} key={plan.id}>
                  <TurnPanelSummary title={title} /><div className="approved-plan-body">{body}</div>
                </details> : <section className="approved-plan" key={plan.id}><h3>{title}</h3><div className="approved-plan-body">{body}</div></section>;
              })}
            </section>
          </details>}
        {!openingHistory && !current?.archived_at && <ComposerTooltips>
          {!current && <div className="welcome"><span className="welcome-emblem"><ConsoleGlyph name="console" /></span><h1>今天想完成什么？</h1><p>从一个问题开始，或添加文件让模型一起处理。</p></div>}
          {!current && <div className="composer-workspace workspace-path-row">
            <WorkspacePath path={workspace || defaultWorkspace || builtInWorkspace} label="更改对话工作区" tooltip="选择当前对话的工作目录" disabled={busy || attachmentBusy} onPick={() => void pickWorkspace('conversation')} />
            {workspace && <button type="button" className="workspace-reset" disabled={busy || attachmentBusy} onClick={() => setWorkspace('')}>使用默认</button>}
          </div>}
          {current && !!queue?.messages.length && <MessageQueue key={current.id} queue={queue}
            onMove={(id, destination) => updateQueue(current.id, previous => moveQueuedMessage(previous, id, destination))}
            onDelete={id => updateQueue(current.id, previous => removeQueuedMessage(previous, id))} onEdit={editQueued}
            onResume={() => updateQueue(current.id, previous => ({...previous, paused: false, error: undefined}))}
            editingDisabled={busy || attachmentBusy || !!sessionAction} />}
          <div className="composer">
            {error && <div className="error-line">{error}</div>}
            {!current && sessionActionError && <div className="error-line" role="alert">{sessionActionError}</div>}
            {targetError && <div className="error-line" role="alert">{targetError}</div>}
            {!settingsReady && settingsError && <div className="error-line">设置读取失败：{settingsError}</div>}
            {pausedCall && <div className="stopped-request" role="status">
              <span>{slotDisplayName(pausedCall.slot)}调用已暂停，重发后从此处继续编排。</span>
              <button type="button" disabled={stopping || !pausedCall.ready} onClick={() => void controlCall('retry')}>重发当前调用</button>
            </div>}
            {stopped && !editingStopped && !stopping && <div className="stopped-request">
              <span>请求已停止</span>
              <button type="button" disabled={busy || !!queue?.sending || attachmentBusy || !!sessionAction} onClick={editStopped}>编辑并重发</button>
            </div>}
            {editingStopped && <div className="direct-target-hint">
              正在编辑已停止的请求。重新发送将在当前会话继续，原记录保留。
            </div>}
            {!!attachments.length && <div className="attachment-list" aria-label="待发送附件">{attachments.map(item => <div className="attachment-chip" key={item.id}>
              <FileLink className="attachment-open" target={{path: item.path}}>
                <span className="attachment-file-mark" aria-hidden="true">{item.name.includes('.') ? item.name.split('.').pop()?.slice(0, 4).toUpperCase() : 'FILE'}</span>
                <span className="attachment-name">{item.name}<small>{formatBytes(item.size)}</small></span>
              </FileLink>
              <button type="button" className="attachment-remove" aria-label={`移除附件 ${item.name}`} title="移除附件" disabled={busy || attachmentBusy} onClick={() => removeAttachment(item.id)}>×</button>
            </div>)}</div>}
            <div className="composer-input">
              {directTargetLabel && <span id="composer-direct-target" className={`composer-direct-target role-${directTargetLabel.toLowerCase()}`}>
                @{slotName[directTargetLabel]}
              </span>}
              <textarea aria-label="任务描述" aria-describedby={directTargetLabel ? 'composer-direct-target' : undefined} value={task}
                onChange={e => changeTask(e.target.value)} placeholder={current?.active ? '输入后续消息，当前请求结束后发送…' : '描述要完成的任务…'} disabled={busy}
                onPaste={event => { if (handleAttachmentPaste(event.clipboardData)) event.preventDefault(); }}
                onKeyDown={e => {
                  if (e.key === 'Enter' && !e.shiftKey && !e.nativeEvent.isComposing) {
                    e.preventDefault();
                    if (canSend) start();
                  }
                }} />
            </div>
            {!!draftMentions.length && <div className="user-message-attachments draft-file-links" aria-label="草稿中的文件">
              {draftMentions.map(([key, {path, line, column, label}]) => <FileMention key={key} target={{path, line, column}} omitMissing>{label}</FileMention>)}
            </div>}
            {current && !editingStopped && !singleAgent && <div className="direct-target-hint">后续消息在当前会话续接，可用 @ 切换发送目标。</div>}
            <div className="composer-bottom">
              <div className="composer-options">
                <button type="button" className="attach-button" aria-label="添加本机附件" data-tooltip="添加本机附件，也可拖放或粘贴" disabled={busy || attachmentBusy} onClick={pickAttachments}>
                  {attachmentBusy ? '…' : <svg aria-hidden="true" width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"><path d="M8 3v10M3 8h10" /></svg>}
                </button>
                <button ref={slotSettingsButton} type="button" className="settings-button composer-slot-settings" aria-expanded={inspector === 'slots'}
                  data-tooltip="为当前对话配置各槽位账户"
                  aria-haspopup="dialog" aria-controls={inspector === 'slots' ? 'slot-settings-popup' : undefined}
                  disabled={slotAccountSaving} onClick={() => toggleInspector('slots')}>槽位设置</button>
                {!singleAgent && <Menu aria-label="发送目标" data-tooltip="选择发送目标；@ 只调用指定 Agent" value={sendTarget} onPointerSelectClose={focusComposer} onValueChange={selected => { setSendTarget(selected as SendTarget); setError(''); }}>
                  <option value="main">{defaultDirectTarget ? `默认续接 @${slotName[defaultDirectTarget]}` : '默认主流程'}</option>{slots.map(slot => <option value={slot} key={slot}>@{slotName[slot]}</option>)}
                </Menu>}
                {(!singleAgent || showRunSettings) && <div className="composer-run-controls">
                {!singleAgent && <Menu aria-label="任务难度" data-tooltip="设置任务难度；困难任务需要人工审批" value={effectiveLevel}
                  onValueChange={selected => current ? void saveSessionRunSettings({level: selected}) : setLevel(selected)} disabled={!showRunSettings || runSettingsLocked}>
                  {taskLevelsForTopology(topology).map(value => <option key={value} value={value}>{taskLevels[value]}</option>)}
                </Menu>}
                {showRunSettings && <button ref={runSettingsButton} type="button" className="settings-button composer-run-settings"
                  aria-expanded={inspector === 'run'} aria-haspopup="dialog" aria-controls={inspector === 'run' ? 'run-settings-popup' : undefined}
                  data-tooltip="配置协作模式、方案审批和运行上限" disabled={runSettingsLocked} onClick={() => toggleInspector('run')}>运行设置</button>}
                {showApprovalSettings && <Menu aria-label="门禁审批" data-tooltip="门禁审批：切换后立即生效"
                  value={current?.plan_approval_mode ?? 'manual'} disabled={runSettingsSaving}
                  onValueChange={selected => void changeLivePlanApproval(selected === 'auto' ? 'auto' : 'manual')}>
                  <option value="manual">手动审批</option><option value="auto">自动通过</option>
                </Menu>}
                </div>}
              </div>
              <div className="composer-send-actions">
                {current?.active && <button type="button" className={`${task.trim() ? 'queue-stop' : 'primary'} send`} aria-label={stopping ? '正在处理' : singleAgent ? '停止当前调用' : '停止选项'}
                  aria-haspopup={singleAgent ? undefined : 'menu'} aria-expanded={singleAgent ? undefined : stopMenu?.id === current.id}
                  data-tooltip={singleAgent ? '停止当前调用' : '选择停止范围'} disabled={stopping} onClick={event => {
                    if (singleAgent) {
                      void controlCall('workflow');
                      return;
                    }
                    const trigger = event.currentTarget;
                    const rect = trigger.getBoundingClientRect();
                    setStopMenu(previous => previous ? null : {id: current.id, trigger, x: rect.right - 132, y: rect.top - 6});
                  }}>
                  {stopping ? <ActivityDots /> : <svg aria-hidden="true" viewBox="0 0 24 24" width="18" height="18" fill="currentColor"><rect x="6" y="6" width="12" height="12" rx="2" /></svg>}
                </button>}
                {current?.active && !singleAgent && stopMenu?.id === current.id && <PopupActionMenu<'call' | 'workflow'> anchor={stopMenu} above
                  label="停止范围" onClose={closeStopMenu} onAction={action => void controlCall(action)} items={[
                    {action: 'call', label: '停止当前调用', disabled: !!pausedCall || !!current.pending.length},
                    {action: 'workflow', label: '停止整个工作流', destructive: true},
                  ]} />}
                {(!current?.active || task.trim()) && <button type="button" className="primary send" aria-label={sendLabel} data-tooltip={busy ? sendLabel : `${sendLabel}（Enter）`}
                  disabled={!canSend} onClick={start}>
                  {busy ? <ActivityDots /> : <svg aria-hidden="true" viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 19V5m-6 6 6-6 6 6" /></svg>}
                </button>}
              </div>
            </div>
            <div className="role-quick-settings" role="group" aria-label="三级模型设置">
              {current && <small className="settings-note">{slotChoiceSaving ? '正在保存槽位设置…' : '自动保存到当前对话，下次向对应模型发送消息时生效。'}</small>}
              {slotChoiceError && current?.id === slotChoiceError.sessionId && <p className="error-line" role="alert">{slotChoiceError.message}</p>}
              {slots.map(slot => {
                const account = current ? sessionAccounts[slot] : draftRoles[slot];
                const role = current ? sessionRole(slot) : draftRoles[slot];
                const catalog = accountCatalogs[account?.accountId || ''] || emptyCatalog;
                const availableEfforts = catalog.details?.[role.model]?.efforts ?? (catalog.source === 'offline_cache' ? [] : catalog.efforts);
                const disabled = !settingsReady || busy || slotChoiceSaving || !!sessionAction || !account?.accountId || role.modelsDisabled;
                const changeChoice = (patch: Partial<Pick<Role, 'model' | 'effort' | 'permission'>>) => {
                  const detail = patch.model && catalog.details?.[patch.model];
                  const revised = detail && !detail.efforts.includes(role.effort)
                    ? { ...patch, effort: detail.efforts.includes(detail.default) ? detail.default : detail.efforts[0] || '' } : patch;
                  if (current) void saveSlotChoice(slot, revised);
                  else saveDraftSlotChoice(slot, revised);
                };
                return <div className={`role-quick-row role-${slot.toLowerCase()}`} key={slot}>
                  <div className="quick-role-name"><span className="quick-role-dot" aria-hidden="true" /><strong>{slotName[slot]}</strong></div>
                  <ModelField label={`${slotName[slot]} 模型版本`} value={role.model} choices={enabledModelChoices(role, catalog.models)}
                    loading={catalog.loading} error={role.modelsDisabled ? '该账户未启用模型' : catalog.error} disabled={disabled}
                    onChange={model => changeChoice({ model })} />
                  <Menu aria-label={`${slotName[slot]} 推理强度`} value={role.effort}
                    placeholder={catalog.loading ? '读取推理强度…' : '由 Harness 管理'}
                    disabled={disabled || catalog.loading || !availableEfforts.length}
                    onValueChange={selected => changeChoice({ effort: selected })}>
                    {availableEfforts.map(value => <option value={value} key={value}>推理 · {effortNames[value] || value}</option>)}
                  </Menu>
                  <Menu aria-label={`${slotName[slot]} 审批控制`} value={role.permission}
                    placeholder={catalog.loading ? '读取 Harness 权限…' : '由 Harness 管理'}
                    disabled={disabled || !catalog.permissions.length}
                    onValueChange={selected => changeChoice({ permission: selected })}>
                    {catalog.permissions.map(item => <option value={item.value} key={item.value}>审批 · {item.label}</option>)}
                  </Menu>
                </div>;
              })}
            </div>
          </div>
        </ComposerTooltips>}
      </main>}

      {page === 'workbench' && inspector === 'run' && showRunSettings && <ComposerSettingsPopup anchor={runSettingsButton}
        id="run-settings-popup" title="运行设置" description="协作拓扑、模式和上限" confirmDisabled={runSettingsLocked}
        saving={runSettingsSaving} error={runSettingsError}
        onConfirm={confirmRunSettings} onClose={closeInspector}>
          <div className="section-label">协作设置</div>
          <section className="guardrails runtime-mode" aria-label="协作模式与上限">
            <div className="runtime-selectors">
              <label>协作拓扑<Menu aria-label="协作拓扑" value={runSettingsDraft.topology} disabled={busy}
                onValueChange={selected => setRunSettingsDraft(previous => ({ ...previous, topology: selected as Topology }))}>
                <option value="1-agent">1-Agent（单 Agent）</option>
                <option value="2-agent">2-Agent（高级、低级）</option><option value="3-agent">3-Agent（高级、中级、低级）</option>
              </Menu></label>
              {runSettingsDraft.topology !== '1-agent' && <label>高阶协作模式<Menu aria-label="高阶协作模式" value={runSettingsDraft.mode} disabled={busy}
                onValueChange={selected => setRunSettingsDraft(previous => ({ ...previous, mode: selected === 'roundtable_consensus' ? 'roundtable_consensus' : 'hierarchical_gate' }))}>
                <option value="hierarchical_gate">双门禁</option><option value="roundtable_consensus">顺序圆桌</option>
              </Menu></label>}
              {runSettingsDraft.topology !== '1-agent' && <label>方案审批模式<Menu aria-label="方案审批模式" value={runSettingsDraft.planApproval} disabled={busy}
                onValueChange={selected => setRunSettingsDraft(previous => ({ ...previous, planApproval: selected === 'auto' ? 'auto' : 'manual' }))}>
                <option value="manual">手动审批</option><option value="auto">自动通过</option>
              </Menu></label>}
            </div>
            {runSettingsDraft.topology === '1-agent' ? <p className="settings-note">仅使用高级槽位直接处理请求，不启用多 Agent 编排。</p> : <>
            <p className="settings-note">{current ? '设置从本会话下一轮开始生效' : '仅用于本次新对话'}；高阶协作模式只影响 L3 任务。</p>
            <div className="guardrails-head"><span>{roundtableMode ? '圆桌讨论上限' : '按需分派上限'}</span>
              <button type="button" onClick={() => setRunSettingsDraft(previous => {
                const next = { ...previous.limits };
                for (const { key } of visibleLimitFields) next[key] = DEFAULT_ORCHESTRATION_LIMITS[key];
                return { ...previous, limits: next };
              })}>恢复默认</button>
            </div>
            <div className={`guardrail-grid${roundtableMode ? ' discussion-limit' : ''}`}>{visibleLimitFields.map(field =>
              <LimitInput key={field.key} field={field} value={runSettingsDraft.limits[field.key]}
                onValueChange={value => setRunSettingsDraft(previous => ({ ...previous, limits: { ...previous.limits, [field.key]: value } }))} />
            )}</div>
            {roundtableMode && <p className="settings-note">达成共识或达到上限后提交审批；之后的分派仍沿用已保存的分派上限。</p>}
            </>}
          </section>
      </ComposerSettingsPopup>}
      {page === 'workbench' && inspector === 'slots' && !current?.archived_at && <ComposerSettingsPopup anchor={slotSettingsButton}
        id="slot-settings-popup" title="槽位设置" description="为当前对话分配槽位账户" saving={slotAccountSaving} error={slotAccountError}
        confirmDisabled={busy || slotChoiceSaving || !!sessionAction || (!!current?.active && Object.keys(slotAccountDraft).length > 0)}
        onConfirm={() => void confirmSlotAccounts()} onClose={closeInspector}>
          <div className="section-label">槽位账户</div>
          <p className="settings-note role-binding-note">{current?.active ? '请等待当前请求结束或停止后更换。' : current
            ? '更换仅影响本对话；新账户从新的模型上下文开始，旧消息保留。' : '只配置当前拓扑启用的槽位，不影响其他对话。'}</p>
          {slots.map(slot => {
            const role = current ? sessionRole(slot) : draftRoles[slot];
            const label = slotName[slot];
            return <section key={slot} className={`role-card role-${slot.toLowerCase()}`}>
              <label>{label}<Menu aria-label={`${label} 使用账户`} value={slotAccountDraft[slot] ?? role.accountId} placeholder="选择账户"
                disabled={!settingsReady || busy || slotChoiceSaving || !!current?.active || !!sessionAction || !accounts.length}
                onValueChange={id => setSlotAccountDraft(previous => ({ ...previous, [slot]: id }))}>
                {accounts.filter(account => logins[account.harness]?.logged_in || role.accountId === account.accountId).map(account => <option key={account.accountId} value={account.accountId}>{account.label} · {harnessNames[account.harness]}</option>)}
              </Menu></label>
            </section>;
          })}
      </ComposerSettingsPopup>}
    </div></ConversationFileAction.Provider></ConversationFileCheck.Provider></OpenConversationUrl.Provider>
  );
}
