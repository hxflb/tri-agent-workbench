import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { Menu } from './Menu';
import { defaultRole, roleSlots, slotName, type Slot } from './settings';

const endpoint = '/api/settings/handoff-prompts';
type Template = { id: string; label: string; default: string; text: string; variables: string[] };
type Templates = Record<Slot, Template[]>;
type Api = (path: string, options?: RequestInit) => Promise<any>;

function PromptRiskDialog({ title, description, confirmLabel, saving = false, error, onCancel, onConfirm }: {
  title: string; description: ReactNode; confirmLabel: string; saving?: boolean; error?: string;
  onCancel: () => void; onConfirm: () => void;
}) {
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
    aria-describedby={`${id}-description`} onCancel={event => { event.preventDefault(); if (!saving) onCancel(); }}>
    <h2 id={`${id}-title`}>{title}</h2>
    <p id={`${id}-description`}>{description}</p>
    {error && <p className="error-line" role="alert">{error}</p>}
    <div className="session-delete-actions">
      <button type="button" ref={cancelRef} disabled={saving} onClick={onCancel}>取消</button>
      <button type="button" className="primary" disabled={saving} onClick={onConfirm}>{confirmLabel}</button>
    </div>
  </dialog>;
}

export function RolePromptSettings({ api, getPersona, getSavedPersona, onPersonaChange, onPersonaSave, savingSettings }: {
  api: Api; getPersona: (slot: Slot) => string; getSavedPersona: (slot: Slot) => string;
  onPersonaChange: (slot: Slot, value: string) => void; onPersonaSave: (slot: Slot, value: string) => Promise<void>;
  savingSettings: boolean;
}) {
  const [slot, setSlot] = useState<Slot | null>(null);
  const [entrySlot, setEntrySlot] = useState<Slot | null>(null);
  const [savingPersona, setSavingPersona] = useState<Slot | null>(null);
  const [messages, setMessages] = useState<Partial<Record<Slot, { text: string; failed?: boolean }>>>({});
  const returnSlot = useRef<Slot | null>(null);
  const entryButtons = useRef<Partial<Record<Slot, HTMLButtonElement | null>>>({});
  useLayoutEffect(() => {
    if (!slot && returnSlot.current) {
      entryButtons.current[returnSlot.current]?.focus();
      returnSlot.current = null;
    }
  }, [slot]);

  const changePersona = (role: Slot, text: string) => {
    onPersonaChange(role, text);
    setMessages(previous => ({ ...previous, [role]: undefined }));
  };
  const savePersona = async (role: Slot) => {
    setSavingPersona(role);
    setMessages(previous => ({ ...previous, [role]: undefined }));
    try {
      await onPersonaSave(role, getPersona(role));
      setMessages(previous => ({ ...previous, [role]: { text: '已保存，仅影响新会话。' } }));
    } catch (error) {
      setMessages(previous => ({ ...previous, [role]: { text: `保存失败：${error instanceof Error ? error.message : String(error)}`, failed: true } }));
    } finally {
      setSavingPersona(null);
    }
  };

  if (slot) return <SystemPromptSettings key={slot} api={api} slot={slot} onBack={() => setSlot(null)} />;

  return <>
    <div className="settings-section-header"><h2>角色提示词</h2><p>编辑各角色的用户提示词。修改或恢复内置文本后，请手动保存；仅影响新会话。</p></div>
    <div className="settings-grid persona-settings-grid">{roleSlots.map(role => <section key={role} className={`role-card settings-role-card role-${role.toLowerCase()}`}>
      <div className="settings-role-head"><h3>{slotName[role]}</h3></div>
      <label>用户提示词<textarea className="persona-input" aria-label={`${slotName[role]} 用户提示词`}
        value={getPersona(role)} disabled={savingPersona === role} onChange={event => changePersona(role, event.target.value)} /></label>
      <div className="system-prompt-actions">
        <button type="button" disabled={savingPersona === role || getPersona(role) === defaultRole(role).persona}
          onClick={() => changePersona(role, defaultRole(role).persona)}>恢复内置文本</button>
        <button type="button" className="primary" disabled={savingSettings || getPersona(role) === getSavedPersona(role)}
          onClick={() => void savePersona(role)}>{savingPersona === role ? '保存中…' : '保存用户提示词'}</button>
        {messages[role] && <span role={messages[role]?.failed ? 'alert' : 'status'}>{messages[role]?.text}</span>}
      </div>
      <button type="button" className="system-prompt-link persona-system-link" aria-label={`编辑${slotName[role]}的系统提示词`}
        aria-haspopup="dialog" ref={button => { entryButtons.current[role] = button; }} onClick={() => setEntrySlot(role)}>编辑系统提示词</button>
    </section>)}</div>
    {entrySlot && <PromptRiskDialog title={`进入${slotName[entrySlot]}的系统提示词编辑？`}
      description="系统提示词控制此角色的任务分派、交接或输出格式。不当修改可能导致新会话无法正确分派任务、解析结果或继续执行。仅进入编辑不会保存任何修改。"
      confirmLabel="继续编辑" onCancel={() => setEntrySlot(null)} onConfirm={() => {
        returnSlot.current = entrySlot;
        setSlot(entrySlot);
        setEntrySlot(null);
      }} />}
  </>;
}

function SystemPromptSettings({ api, slot, onBack }: { api: Api; slot: Slot; onBack: () => void }) {
  const [saved, setSaved] = useState<Templates | null>(null);
  const [stage, setStage] = useState('');
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [pending, setPending] = useState<{stage: string; label: string; text: string} | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [loadAttempt, setLoadAttempt] = useState(0);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const templates = saved?.[slot] ?? [];
  const selected = templates.find(item => item.id === stage) ?? templates[0];
  const draftKey = `${slot}/${selected?.id ?? ''}`;
  const draft = drafts[draftKey] ?? selected?.text ?? '';
  const changeDraft = (text: string) => { setDrafts(previous => ({ ...previous, [draftKey]: text })); setNotice(''); };
  useEffect(() => {
    let cancelled = false;
    setError('');
    api(endpoint).then(result => {
      if (cancelled) return;
      setSaved(result.roles);
    }).catch(reason => { if (!cancelled) setError(String(reason)); });
    return () => { cancelled = true; };
  }, [api, loadAttempt]);
  useLayoutEffect(() => { headingRef.current?.focus(); }, []);

  const save = async () => {
    if (pending === null || saving) return;
    setSaving(true);
    setError('');
    try {
      const key = `${slot}/${pending.stage}`;
      const result = await api(`${endpoint}/${key}`, {method: 'PUT', body: JSON.stringify({text: pending.text, confirmed: true})});
      setSaved(previous => previous && ({ ...previous, [slot]: previous[slot].map(item =>
        item.id === pending.stage ? { ...item, text: result.text } : item) }));
      setDrafts(previous => { const next = { ...previous }; delete next[key]; return next; });
      setPending(null);
      setNotice(`${slotName[slot]}的交接提示词已保存。`);
    } catch (reason) { setError(String(reason)); }
    finally { setSaving(false); }
  };
  const cancel = () => { if (!saving) { setPending(null); setError(''); } };

  return <section className="role-card settings-role-card system-prompt-settings prompt-editor" aria-labelledby="system-prompt-heading">
    <button type="button" className="system-prompt-link system-prompt-back" onClick={onBack}>← 返回提示词设置</button>
    <h2 id="system-prompt-heading" ref={headingRef} tabIndex={-1}>{slotName[slot]} · 系统提示词</h2>
    <p>编辑工作台实际发送的角色指令，包括完整 JSON 和 MCP 分派提示词。修改仅用于新会话，不改变后端审批或协议解析。</p>
    {saved === null ? (error ? <><p className="error-line" role="alert">{error}</p>
      <button type="button" onClick={() => setLoadAttempt(attempt => attempt + 1)}>重试</button></> : <p role="status">正在读取系统提示词…</p>) : <>
      <div className="prompt-stage"><span aria-hidden="true">交接阶段</span>
        <Menu aria-label="交接阶段" value={selected?.id ?? ''} onValueChange={value => { setStage(value); setNotice(''); }}>
          {templates.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </Menu>
      </div>
      {!!selected?.variables.length && <div className="prompt-variables"><span>保留占位符（发送时自动替换）</span>{selected.variables.map(name => <code key={name}>{`{${name}}`}</code>)}</div>}
      {selected?.id === 'json_dispatch' && <p>可以编辑 JSON 示例和说明；后端仍只接受既定的字段与结构。</p>}
      <label>交接提示词<textarea aria-label="交接提示词" className="persona-input" maxLength={8000} value={draft}
        onChange={event => changeDraft(event.target.value)} /></label>
      <div className="system-prompt-actions">
        <button type="button" disabled={!selected || draft === selected.default} onClick={() => selected && changeDraft(selected.default)}>恢复内置文本</button>
        <button type="button" className="primary" disabled={!selected || !draft.trim() || draft.trim() === selected.text}
          onClick={() => selected && setPending({stage: selected.id, label: selected.label, text: draft.trim()})}>保存系统提示词</button>
        {notice && <span role="status">{notice}</span>}
      </div>
    </>}
    {pending && <PromptRiskDialog title="确认保存系统提示词？"
      description={<>将修改「{slotName[slot]} · {pending.label}」。如果改动与既定协议不一致，模型可能输出无法解析的结果、错误分派任务，或导致新会话中断。已创建的会话不受影响。</>}
      confirmLabel={saving ? '保存中…' : '确认保存'} saving={saving} error={error} onCancel={cancel} onConfirm={() => void save()} />}
  </section>;
}
