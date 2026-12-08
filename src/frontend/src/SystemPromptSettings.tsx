import { useEffect, useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { Menu } from './Menu';
import { PromptTokenEditor } from './PromptTokenEditor';
import { appliesToMode, roleModes } from './promptModes';
import { ComposerTooltips } from './ComposerTooltips';
import { defaultRole, roleSlots, slotName, type Slot } from './settings';

const endpoint = '/api/settings/handoff-prompts';
type PromptCategory = 'user' | 'system';
type Template = { id: string; label: string; path: [string, string]; default: string; text: string; variables: string[];
  variable_descriptions: Record<string, string>; category: PromptCategory; read_only: boolean };
type Templates = Record<Slot, Template[]>;
type Api = (path: string, options?: RequestInit) => Promise<any>;
type PersonaEditor = { text: string; saved: string; saving: boolean; saveDisabled: boolean;
  message?: { text: string; failed?: boolean }; change: (text: string) => void; save: () => void };

function usePromptTemplates(api: Api) {
  const [templates, setTemplates] = useState<Templates | null>(null);
  const [loadError, setLoadError] = useState('');
  const [loadAttempt, setLoadAttempt] = useState(0);
  useEffect(() => {
    let cancelled = false;
    setLoadError('');
    api(endpoint).then(result => {
      if (!cancelled) setTemplates(result.roles);
    }).catch(reason => { if (!cancelled) setLoadError(String(reason)); });
    return () => { cancelled = true; };
  }, [api, loadAttempt]);
  return { templates, loadError, retry: () => setLoadAttempt(attempt => attempt + 1),
    update: (slot: Slot, stage: string, text: string) => setTemplates(previous => previous && ({
      ...previous, [slot]: previous[slot].map(item => item.id === stage ? { ...item, text } : item),
    })) };
}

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
  const [editor, setEditor] = useState<Slot | null>(null);
  const templateStore = usePromptTemplates(api);
  const [savingPersona, setSavingPersona] = useState<Slot | null>(null);
  const [messages, setMessages] = useState<Partial<Record<Slot, { text: string; failed?: boolean }>>>({});
  const returnButton = useRef<Slot | null>(null);
  const entryButtons = useRef<Partial<Record<Slot, HTMLButtonElement | null>>>({});
  useLayoutEffect(() => {
    if (!editor && returnButton.current) {
      entryButtons.current[returnButton.current]?.focus();
      returnButton.current = null;
    }
  }, [editor]);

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

  return <>
    {editor && <SystemPromptSettings key={editor} api={api} slot={editor} store={templateStore} onBack={() => setEditor(null)} />}
    <div hidden={editor !== null}>
    <div className="settings-section-header"><h2>角色提示词</h2><p>在用户提示词中编辑角色、任务交接和双门禁评审文案。附件、工具和圆桌记录模板在系统提示词中编辑；输出契约只读。保存后仅影响新会话。</p></div>
    <div className="settings-grid persona-settings-grid">{roleSlots.map(role => <section key={role} className={`role-card settings-role-card role-${role.toLowerCase()}`}>
      <div className="settings-role-head"><h3>{slotName[role]}</h3></div>
      <PromptTemplateSettings api={api} slot={role} store={templateStore} persona={{ text: getPersona(role), saved: getSavedPersona(role),
        saving: savingPersona === role, saveDisabled: savingSettings, message: messages[role],
        change: text => changePersona(role, text), save: () => void savePersona(role) }} />
      <button type="button" className="system-prompt-link persona-system-link" aria-label={`查看${slotName[role]}的系统提示词`}
        ref={button => { entryButtons.current[role] = button; }} onClick={() => {
          returnButton.current = role;
          setEditor(role);
        }}>查看系统提示词</button>
    </section>)}</div>
    </div>
  </>;
}

function SystemPromptSettings({ api, slot, store, onBack }: {
  api: Api; slot: Slot; store: ReturnType<typeof usePromptTemplates>; onBack: () => void;
}) {
  const headingRef = useRef<HTMLHeadingElement>(null);
  useLayoutEffect(() => { headingRef.current?.focus(); }, []);
  return <section className="role-card settings-role-card system-prompt-settings prompt-editor" aria-labelledby="system-prompt-heading">
    <button type="button" className="system-prompt-link system-prompt-back" onClick={onBack}>← 返回提示词设置</button>
    <h2 id="system-prompt-heading" ref={headingRef} tabIndex={-1}>{slotName[slot]} · 系统提示词</h2>
    <p>可编辑附件、工具和圆桌记录模板。后端解析的输出契约只读。</p>
    <PromptTemplateSettings api={api} slot={slot} store={store} />
  </section>;
}

function PromptTemplateSettings({ api, slot, store, persona }: {
  api: Api; slot: Slot; store: ReturnType<typeof usePromptTemplates>; persona?: PersonaEditor;
}) {
  const [stage, setStage] = useState('');
  const [modeChoice, setMode] = useState('');
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [pending, setPending] = useState<{stage: string; label: string; text: string} | null>(null);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const isSystem = !persona;
  const promptLabel = isSystem ? '系统提示词' : '用户提示词';
  const stageLabel = '提示词条目';
  const templates = (store.templates?.[slot] ?? []).filter(item => item.category === (isSystem ? 'system' : 'user'));
  const modes = roleModes(slot);
  const mode = modes.find(item => item.label === modeChoice) ?? modes[0];
  const choices = templates.filter(item => appliesToMode(item, mode));
  const selected = choices.find(item => item.id === stage) ?? (persona ? undefined : choices[0]);
  const draftKey = selected?.id ?? '';
  const draft = drafts[draftKey] ?? selected?.text ?? '';
  const changeDraft = (text: string) => { setDrafts(previous => ({ ...previous, [draftKey]: text })); setNotice(''); };

  const save = async () => {
    if (pending === null || saving) return;
    setSaving(true);
    setError('');
    try {
      const key = `${slot}/${pending.stage}`;
      const result = await api(`${endpoint}/${key}`, {method: 'PUT', body: JSON.stringify({text: pending.text, confirmed: true})});
      store.update(slot, pending.stage, result.text);
      setDrafts(previous => { const next = { ...previous }; delete next[pending.stage]; return next; });
      setPending(null);
      setNotice(`${slotName[slot]}的${promptLabel}已保存。`);
    } catch (reason) { setError(String(reason)); }
    finally { setSaving(false); }
  };
  const cancel = () => { if (!saving) { setPending(null); setError(''); } };

  return <>
    {store.templates === null ? (store.loadError ? <><p className="error-line" role="alert">{store.loadError}</p>
      <button type="button" onClick={store.retry}>重试</button></> : <p role="status">正在读取{stageLabel}…</p>) : <>
      {isSystem && !templates.length ? <p>该角色没有系统模板。</p> : <>
      <div className="prompt-stage"><span>运行模式</span><Menu aria-label={`${slotName[slot]} 运行模式`} value={mode.label} onValueChange={value => { setMode(value); setStage(''); setNotice(''); }}>
        {modes.map(item => <option key={item.label} value={item.label}>{item.label}</option>)}
      </Menu></div>
      <div className="prompt-stage"><span aria-hidden="true">提示词条目</span>
        <Menu aria-label={isSystem ? stageLabel : `${slotName[slot]} ${stageLabel}`} value={selected?.id ?? (persona ? 'general' : '')} onValueChange={value => { setStage(value); setNotice(''); }}>
          {persona && <option value="general">角色通用提示词</option>}
          {choices.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </Menu>
      </div></>}
    </>}
    {persona && !selected ? <>
      <label>用户提示词<textarea className="persona-input" aria-label={`${slotName[slot]} 用户提示词`}
        value={persona.text} disabled={persona.saving} onChange={event => persona.change(event.target.value)} /></label>
      <div className="system-prompt-actions">
        <button type="button" disabled={persona.saving || persona.text === defaultRole(slot).persona}
          onClick={() => persona.change(defaultRole(slot).persona)}>恢复内置文本</button>
        <button type="button" className="primary" disabled={persona.saving || persona.saveDisabled || persona.text === persona.saved}
          onClick={persona.save}>{persona.saving ? '保存中…' : '保存用户提示词'}</button>
        {persona.message && <span role={persona.message.failed ? 'alert' : 'status'}>{persona.message.text}</span>}
      </div>
    </> : selected && <>
      {!!selected.variables.length && <ComposerTooltips as="div" className="prompt-variables" key={selected.id}>
        <span>保留占位符（发送时自动替换）</span>
        {selected.variables.map(name => <button key={name} type="button" className="prompt-variable"
          data-tooltip={selected.variable_descriptions[name]} aria-label={`{${name}}：${selected.variable_descriptions[name]}`}>
          <code>{`{${name}}`}</code>
        </button>)}
      </ComposerTooltips>}
      {selected.variables.length > 0 && !selected.read_only ? <div>{promptLabel}（占位符可拖动）
        <PromptTokenEditor key={selected.id} value={draft} variables={selected.variables} label={`${slotName[slot]} ${promptLabel}`} change={changeDraft} />
      </div> : <label>{promptLabel}<textarea aria-label={isSystem ? promptLabel : `${slotName[slot]} 用户提示词`} className="persona-input"
        readOnly={selected.read_only} maxLength={8000} value={draft} onChange={event => changeDraft(event.target.value)} /></label>}
      {!selected.read_only && <div className="system-prompt-actions">
        <button type="button" disabled={!selected || draft === selected.default} onClick={() => selected && changeDraft(selected.default)}>恢复内置文本</button>
        <button type="button" className="primary" disabled={!selected || !draft.trim() || draft.trim() === selected.text}
          onClick={() => selected && setPending({stage: selected.id, label: selected.label, text: draft.trim()})}>保存{promptLabel}</button>
        {notice && <span role="status">{notice}</span>}
      </div>}
    </>}
    {pending && <PromptRiskDialog title={`确认保存${promptLabel}？`}
      description={<>将修改「{slotName[slot]} · {pending.label}」。已创建的会话不受影响。</>}
      confirmLabel={saving ? '保存中…' : '确认保存'} saving={saving} error={error} onCancel={cancel} onConfirm={() => void save()} />}
  </>;
}
