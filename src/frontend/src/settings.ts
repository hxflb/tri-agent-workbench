export type Slot = 'Top' | 'Mid' | 'Low';
export type Topology = '1-agent' | '2-agent' | '3-agent';
export type Role = {
  accountId: string; label: string; modelsDisabled: boolean;
  slot: Slot; harness: string; routeKind: string; nativeAuth: string; scope: string;
  routePolicy: string; permission: string; persona: string; model: string; effort: string;
  baseUrl: string; routeModel: string; wire: string; credentialRef: string; secret: string;
  credentialConfigured: boolean; clearSecret: boolean; enabledModels: string[];
};

export const roleSlots: Slot[] = ['Top', 'Mid', 'Low'];
export const slotName: Record<Slot, string> = { Top: '高级模型', Mid: '中级模型', Low: '低级模型' };
export const taskLevels = { L1: '简单', L2: '中等', L3: '困难' } as const;
export type SendTarget = 'main' | Slot;

export function slotDisplayName(value: unknown): string {
  return value === 'Top' || value === 'Mid' || value === 'Low' ? slotName[value] : typeof value === 'string' ? value : '';
}

export function taskLevelsForTopology(topology: string): (keyof typeof taskLevels)[] {
  return topology === '1-agent' ? [] : topology === '2-agent' ? ['L1', 'L3'] : ['L1', 'L2', 'L3'];
}

export function taskLevelForTopology(topology: string, level: string): string {
  return topology === '2-agent' && level === 'L2' ? 'L1' : level;
}

export function taskLevelName(level: string): string {
  return level === 'L1' || level === 'L2' || level === 'L3' ? taskLevels[level] : level;
}

export function directTargetPrefix(value: string, slots: Slot[]) {
  const match = value.match(/^\s*@(Top|Mid|Low|高级模型|中级模型|低级模型)(?:\s+|$)/i);
  if (!match) return null;
  const prefix = match[1].toLowerCase();
  const target = roleSlots.find(slot => slot.toLowerCase() === prefix || slotName[slot] === prefix);
  if (!target) return null;
  return { target, text: value.slice(match[0].length), enabled: slots.includes(target) };
}
export const harnessNames: Record<string, string> = {
  qoder: 'Qoder CLI', codex_cli: 'Codex CLI', dsh: 'DeepSeek Harness', openai_compat: 'OpenAI HTTP',
};

export function defaultRole(slot: Slot): Role {
  const harness = slot === 'Top' ? 'qoder' : 'codex_cli';
  return {
    slot, harness, routeKind: harness === 'qoder' ? 'native' : 'ccswitch',
    accountId: '', label: '', modelsDisabled: false,
    nativeAuth: 'account', scope: 'shared', routePolicy: 'follow_live',
    permission: '', persona: slot === 'Top' ? '架构规划与最终验收' : slot === 'Mid' ? '方案评审与任务拆解' : '任务执行与自测',
    model: '', effort: '', baseUrl: '', routeModel: '', wire: 'responses',
    credentialRef: `${slot.toLowerCase()}-key`, secret: '', credentialConfigured: false, clearSecret: false,
    enabledModels: [],
  };
}

export function runtimePayload(slot: Slot, role: Role) {
  return {
    slot, harness_id: role.harness, persona: role.persona, permission_preset: role.permission,
    auth_scope: role.scope, route_policy: role.routePolicy, enabled_models: role.enabledModels,
    model_config: { model: role.model, reasoning_effort: role.effort },
    route: {
      route_id: `${slot.toLowerCase()}-${role.routeKind}`, kind: role.routeKind,
      provider_id: role.routeKind === 'ccswitch' ? 'ccswitch' : role.harness,
      auth_mode: role.routeKind === 'ccswitch' ? 'ccswitch' : role.routeKind === 'native' ? role.nativeAuth : 'api_key',
      credential_ref: role.credentialRef,
      ...(role.secret ? { secret: role.secret } : {}),
      base_url: role.baseUrl, model: role.routeModel, wire: role.wire,
    },
  };
}

export function settingsPayload(role: Role) {
  const payload = runtimePayload(role.slot, role);
  if (role.clearSecret) Object.assign(payload.route, { clear_secret: true });
  return payload;
}

export function accountPayload(role: Role) {
  const { harness_id, auth_scope, route_policy, enabled_models, route } = settingsPayload(role);
  return { id: role.accountId, label: role.label, harness_id, auth_scope, route_policy, enabled_models,
    models_disabled: role.modelsDisabled, route: { ...route, route_id: role.accountId } };
}

export function bindingPayload(role: Role) {
  return { slot: role.slot, account_id: role.accountId || null, model_config: { model: role.model, reasoning_effort: role.effort },
    permission_preset: role.permission, persona: role.persona };
}

export function topologyForRoles(roles: Record<Slot, Role>, existingTopology?: string) {
  return existingTopology ?? (roles.Mid.accountId ? '3-agent' : '2-agent');
}

export function slotsForTopology(topology: string): Slot[] {
  return topology === '1-agent' ? ['Top'] : topology === '3-agent' ? ['Top', 'Mid', 'Low'] : ['Top', 'Low'];
}

export function bindAccount(role: Role, account: Role): Role {
  return { ...account, slot: role.slot, persona: role.persona, model: '',
    effort: '', permission: '', secret: '', clearSecret: false };
}

export function restoreSlotAccounts(roles: Record<Slot, Role>, accounts: Role[], saved: Partial<Record<Slot, string>>) {
  const restored = { ...roles };
  for (const slot of roleSlots) {
    const id = saved[slot];
    if (!id || id === roles[slot].accountId) continue;
    const account = accounts.find(candidate => candidate.accountId === id);
    if (account) restored[slot] = bindAccount(roles[slot], account);
  }
  return restored;
}

export type DraftSlotChoice = Pick<Role, 'accountId' | 'harness' | 'model' | 'effort' | 'permission'>;
export type DraftSlotChoices = Partial<Record<Slot, DraftSlotChoice>>;

export function draftSlotChoice(role: Role): DraftSlotChoice {
  const { accountId, harness, model, effort, permission } = role;
  return { accountId, harness, model, effort, permission };
}

export function restoreDraftSlotChoice(role: Role, saved: unknown): Role {
  const choice = objectValue(saved);
  if (!role.accountId || choice.accountId !== role.accountId || choice.harness !== role.harness) return role;
  return { ...role, model: stringValue(choice.model, role.model), effort: stringValue(choice.effort, role.effort),
    permission: stringValue(choice.permission, role.permission) };
}

export function enabledModelChoices(role: Role, models: string[]) {
  if (role.modelsDisabled) return [];
  if (!role.enabledModels.length) return models;
  const enabled = new Set(role.enabledModels);
  return models.filter(model => enabled.has(model));
}

type SlotCatalog = {
  models: string[]; efforts: string[]; defaultEffort: string; permissions: {value: string}[];
  details?: Record<string, {efforts: string[]; default: string}>; source?: string;
};

export function withSlotDefaults(role: Role, catalog?: SlotCatalog): Role {
  if (!catalog || !role.accountId || role.modelsDisabled) return role;
  const models = enabledModelChoices(role, catalog.models);
  const model = models.includes(role.model) ? role.model : models[0] || role.model;
  const detail = catalog.details?.[model];
  const efforts = detail?.efforts ?? (catalog.source === 'offline_cache' ? [] : catalog.efforts);
  const suggested = detail?.default ?? catalog.defaultEffort;
  const effort = !efforts.length || efforts.includes(role.effort) ? role.effort
    : efforts.includes('medium') ? 'medium' : efforts.includes(suggested) ? suggested : efforts[0];
  const permissions = catalog.permissions;
  const permission = permissions.some(option => option.value === role.permission) ? role.permission
    : permissions[Math.floor((permissions.length - 1) / 2)]?.value ?? role.permission;
  return { ...role, model, effort, permission };
}

export function modelQuerySignature(role: Role) {
  return JSON.stringify([role.accountId, role.harness, role.routeKind, role.nativeAuth, role.scope,
    role.baseUrl, role.routeModel, role.wire, role.credentialRef, role.credentialConfigured]);
}

export function sameModelConnection(draft: Role, saved: Role) {
  return !draft.secret && !draft.clearSecret && modelQuerySignature(draft) === modelQuerySignature(saved);
}

function objectValue(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
}

function stringValue(value: unknown, fallback = '') {
  return typeof value === 'string' ? value : fallback;
}

export function roleFromRuntime(value: unknown, slot: Slot): Role {
  const fallback = defaultRole(slot);
  const runtime = objectValue(value);
  const route = objectValue(runtime.route);
  const model = objectValue(runtime.model_config);
  const harness = typeof runtime.harness_id === 'string' && runtime.harness_id in harnessNames
    ? runtime.harness_id : fallback.harness;
  const routeKind = typeof route.kind === 'string' && ['native', 'ccswitch', 'openai_compatible'].includes(route.kind)
    ? route.kind : fallback.routeKind;
  const nativeAuth = route.auth_mode === 'api_key' ? 'api_key' : 'account';
  const selectedModel = stringValue(model.model);
  return {
    ...fallback, harness, routeKind, nativeAuth,
    accountId: stringValue(runtime.account_id), label: stringValue(runtime.label), modelsDisabled: runtime.models_disabled === true,
    scope: runtime.auth_scope === 'isolated' ? 'isolated' : 'shared',
    routePolicy: 'follow_live',
    permission: stringValue(runtime.permission_preset), persona: stringValue(runtime.persona, fallback.persona),
    model: selectedModel === 'auto' ? '' : selectedModel, effort: stringValue(model.reasoning_effort),
    baseUrl: stringValue(route.base_url), routeModel: stringValue(route.model),
    wire: route.wire === 'chat' ? 'chat' : 'responses',
    credentialRef: stringValue(route.credential_ref, fallback.credentialRef),
    secret: '', credentialConfigured: route.credential_configured === true, clearSecret: false,
    enabledModels: Array.isArray(runtime.enabled_models)
      ? [...new Set(runtime.enabled_models.filter((item): item is string => typeof item === 'string' && Boolean(item.trim())).map(item => item.trim()))]
      : [],
  };
}

export function accountsFromSettings(value: unknown): Role[] {
  const accounts = objectValue(value).accounts;
  if (!Array.isArray(accounts)) return [];
  return accounts.flatMap(value => {
    const account = objectValue(value);
    return typeof account.id === 'string' ? [roleFromRuntime({ ...account, account_id: account.id }, 'Top')] : [];
  });
}

export function rolesFromSettings(value: unknown): Record<Slot, Role> {
  const runtimes = objectValue(value).runtimes;
  const bySlot = new Map<Slot, unknown>();
  if (Array.isArray(runtimes)) {
    for (const runtime of runtimes) {
      const slot = objectValue(runtime).slot;
      if (roleSlots.includes(slot as Slot)) bySlot.set(slot as Slot, runtime);
    }
  }
  return Object.fromEntries(roleSlots.map(slot => [slot, roleFromRuntime(bySlot.get(slot), slot)])) as Record<Slot, Role>;
}
