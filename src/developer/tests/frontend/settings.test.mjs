import test from 'node:test';
import assert from 'node:assert/strict';
import { modelIdentity } from '../../../frontend/src/modelIdentity.ts';
import { defaultRole, directTargetPrefix, enabledModelChoices, modelQuerySignature, sameModelConnection, roleFromRuntime, roleSlots, rolesFromSettings, slotDisplayName, taskLevelName,
  accountPayload, accountsFromSettings, bindAccount, bindingPayload, draftSlotChoice, restoreDraftSlotChoice, restoreSlotAccounts, runtimePayload, settingsPayload, slotsForTopology, taskLevelForTopology, taskLevelsForTopology, topologyForRoles, withSlotDefaults } from '../../../frontend/src/settings.ts';

test('offers only simple and difficult for two agents and treats legacy medium as simple', () => {
  assert.deepEqual(taskLevelsForTopology('1-agent'), []);
  assert.deepEqual(taskLevelsForTopology('2-agent'), ['L1', 'L3']);
  assert.deepEqual(taskLevelsForTopology('3-agent'), ['L1', 'L2', 'L3']);
  assert.equal(taskLevelForTopology('2-agent', 'L2'), 'L1');
  assert.equal(taskLevelForTopology('2-agent', 'L3'), 'L3');
  assert.equal(taskLevelForTopology('3-agent', 'L2'), 'L2');
});

test('enables only the slots in the selected topology', () => {
  assert.deepEqual(slotsForTopology('1-agent'), ['Top']);
  assert.deepEqual(slotsForTopology('2-agent'), ['Top', 'Low']);
  assert.deepEqual(slotsForTopology('3-agent'), ['Top', 'Mid', 'Low']);
});

test('restores saved accounts for new conversations without changing the default bindings', () => {
  const roles = {Top: {...defaultRole('Top'), accountId: 'default', model: 'default-model'}, Mid: defaultRole('Mid'), Low: defaultRole('Low')};
  const account = {...defaultRole('Low'), accountId: 'saved', enabledModels: ['saved-model'], secret: 'not-for-draft'};
  const saved = JSON.parse(JSON.stringify({Top: 'saved', Low: 'deleted-account'}));
  const restored = restoreSlotAccounts(roles, [account], saved);
  assert.equal(restored.Top.accountId, 'saved');
  assert.equal(restored.Top.model, '');
  assert.equal(restored.Top.persona, roles.Top.persona);
  assert.equal(restored.Top.secret, '');
  assert.equal(restored.Low, roles.Low);
  assert.equal(roles.Top.accountId, 'default');
});

test('new slots use the first enabled model, medium reasoning and the middle permission', () => {
  const role = { ...defaultRole('Top'), accountId: 'test', enabledModels: ['third', 'second'] };
  const catalog = { models: ['first', 'second', 'third'], efforts: ['low', 'medium', 'high'], defaultEffort: 'high',
    permissions: [{value: 'manual'}, {value: 'auto'}, {value: 'full'}],
    details: {third: {efforts: ['off', 'low', 'high'], default: 'high'}} };
  const selected = withSlotDefaults(role, catalog);
  assert.deepEqual([selected.model, selected.effort, selected.permission], ['second', 'medium', 'auto']);
  const existing = { ...role, model: 'third', effort: 'off', permission: 'manual' };
  assert.deepEqual(withSlotDefaults(existing, catalog), existing);
  assert.equal(withSlotDefaults({ ...existing, effort: '' }, catalog).effort, 'high');
  assert.equal(withSlotDefaults(role, { ...catalog, source: 'offline_cache' }).effort, '');
});

test('restores serialized draft model, reasoning and approval only for the matching account and harness', () => {
  const role = { ...defaultRole('Top'), accountId: 'test', harness: 'codex_cli', secret: 'not-for-storage' };
  const saved = JSON.parse(JSON.stringify(draftSlotChoice({ ...role, model: 'custom', effort: 'high', permission: 'on-request' })));
  assert.deepEqual(saved, { accountId: 'test', harness: 'codex_cli', model: 'custom', effort: 'high', permission: 'on-request' });
  const restored = restoreDraftSlotChoice(role, saved);
  assert.deepEqual(bindingPayload(restored).model_config, { model: 'custom', reasoning_effort: 'high' });
  assert.equal(bindingPayload(restored).permission_preset, 'on-request');
  for (const otherRole of [{ ...role, accountId: 'other' }, { ...role, harness: 'qoder' }]) {
    assert.equal(restoreDraftSlotChoice(otherRole, saved), otherRole);
  }
  assert.equal(restoreDraftSlotChoice(role, { ...saved, effort: null }).effort, role.effort);
});

function runtime(slot, overrides = {}) {
  return {
    slot, harness_id: slot === 'Top' ? 'qoder' : 'codex_cli', persona: `角色 ${slot}`,
    model_config: { model: 'model-a', reasoning_effort: 'high' },
    route: { kind: slot === 'Top' ? 'native' : 'ccswitch', auth_mode: slot === 'Top' ? 'account' : 'ccswitch' },
    ...overrides,
  };
}

test('message identity uses model vendor rather than the HTTP-compatible harness brand', () => {
  const route = { harness: 'openai_compat', provider: 'openai_compat', routeKind: 'openai_compatible' };
  assert.deepEqual(modelIdentity({ ...route, model: 'deepseek/deepseek-v3' }), {
    model: 'deepseek/deepseek-v3', provider: 'DeepSeek', icon: 'deepseek-color',
  });
  assert.equal(modelIdentity({ ...route, model: 'Claude-Sonnet' }).icon, 'anthropic');
  assert.equal(modelIdentity({ ...route, model: 'custom-model' }).icon, undefined);
  assert.equal(modelIdentity({ model: '', harness: 'codex_cli', provider: 'codex_cli', routeKind: 'native' }).icon, 'openai');
  assert.equal(modelIdentity(), undefined);
});

test('changing enabled models reuses the catalog but changing the connection invalidates it', () => {
  const saved = { ...defaultRole('Low'), accountId: 'saved-account' };
  assert.equal(sameModelConnection({ ...saved, label: 'renamed', enabledModels: ['model-a'] }, saved), true);
  assert.equal(sameModelConnection({ ...saved, baseUrl: 'https://another.example/v1' }, saved), false);
  assert.equal(sameModelConnection({ ...saved, routePolicy: 'follow_live' }, saved), true);
  assert.equal(sameModelConnection({ ...saved, secret: 'replacement-key' }, saved), false);
  assert.equal(sameModelConnection({ ...saved, clearSecret: true }, saved), false);
});

test('only a bound Mid account toggles the new session topology', () => {
  const unassigned = rolesFromSettings({ runtimes: [runtime('Mid', { account_id: null })] });
  assert.equal(bindingPayload(unassigned.Mid).account_id, null);
  assert.equal(topologyForRoles(unassigned), '2-agent');
  const assigned = rolesFromSettings({ runtimes: [runtime('Mid', { account_id: 'saved-account', model_config: {} })] });
  assert.equal(topologyForRoles(assigned), '3-agent');
  assert.equal(topologyForRoles(assigned, '2-agent'), '2-agent');
  assert.equal(topologyForRoles(unassigned, '3-agent'), '3-agent');
});

test('parses a case-insensitive direct target prefix and removes only the prefix', () => {
  assert.deepEqual(directTargetPrefix('  @tOp  只修改这一部分', ['Top', 'Mid', 'Low']), {
    target: 'Top', text: '只修改这一部分', enabled: true,
  });
  assert.deepEqual(directTargetPrefix('@Low', ['Top', 'Low']), { target: 'Low', text: '', enabled: true });
});

test('does not misread ordinary at signs and rejects Mid for a two-agent topology', () => {
  for (const text of ['@Topical 不是直连', 'contact@example.com', '代码中的 @Mid 标识']) {
    assert.equal(directTargetPrefix(text, ['Top', 'Mid', 'Low']), null);
  }
  assert.deepEqual(directTargetPrefix('@Mid 修正', ['Top', 'Low']), {
    target: 'Mid', text: '修正', enabled: false,
  });
});

test('localizes role names, task difficulty and direct targets without changing runtime identifiers', () => {
  assert.deepEqual(roleSlots.map(slotDisplayName), ['高级模型', '中级模型', '低级模型']);
  assert.deepEqual(['L1', 'L2', 'L3'].map(taskLevelName), ['简单', '中等', '困难']);
  assert.deepEqual(directTargetPrefix('@中级模型 继续', ['Top', 'Low']), { target: 'Mid', text: '继续', enabled: false });
  assert.deepEqual(directTargetPrefix('@高级模型 继续', roleSlots), { target: 'Top', text: '继续', enabled: true });
  assert.deepEqual(directTargetPrefix('@低级模型', roleSlots), { target: 'Low', text: '', enabled: true });
});

test('hydrates all three independent slot settings and ignores returned secrets', () => {
  const roles = rolesFromSettings({ runtimes: roleSlots.map(slot => runtime(slot, {
    persona: `持久化 ${slot}`,
    route: { ...runtime(slot).route, secret: `must-not-enter-${slot}`, credential_configured: true },
  })) });
  assert.deepEqual(Object.keys(roles), roleSlots);
  for (const slot of roleSlots) {
    assert.equal(roles[slot].persona, `持久化 ${slot}`);
    assert.equal(roles[slot].secret, '');
    assert.equal(roles[slot].credentialConfigured, true);
    assert.equal(roles[slot].clearSecret, false);
  }
});

test('uses safe defaults for missing or malformed settings', () => {
  const roles = rolesFromSettings({ runtimes: [{ slot: 'Top', harness_id: 'unknown', route: [] }, null] });
  assert.deepEqual(roles.Top, defaultRole('Top'));
  assert.deepEqual(roles.Mid, defaultRole('Mid'));
  assert.deepEqual(roles.Low, defaultRole('Low'));
  const malformed = roleFromRuntime({ slot: 'Low', harness_id: 'codex_cli', model_config: { model: 'auto' },
    route: { kind: 'native', auth_mode: 'api_key', credential_ref: 'low-key', wire: 'invalid' } }, 'Low');
  assert.equal(malformed.model, '');
  assert.equal(malformed.nativeAuth, 'api_key');
  assert.equal(malformed.wire, 'responses');
});

test('submits a new secret only for an explicit settings save', () => {
  const role = { ...defaultRole('Top'), nativeAuth: 'api_key', credentialRef: 'named-test', secret: 'temporary-test-secret' };
  assert.equal(runtimePayload('Top', role).route.secret, 'temporary-test-secret');
  assert.equal(settingsPayload(role).route.clear_secret, undefined);
  const cleared = settingsPayload({ ...role, secret: '', clearSecret: true });
  assert.equal('secret' in cleared.route, false);
  assert.equal(cleared.route.clear_secret, true);
  const preserved = settingsPayload({ ...role, secret: '' });
  assert.equal('secret' in preserved.route, false);
  assert.equal('clear_secret' in preserved.route, false);
});

test('model loading does not depend on transient secret text', () => {
  const role = defaultRole('Top');
  assert.equal(modelQuerySignature(role), modelQuerySignature({ ...role, secret: 'draft-only' }));
  assert.notEqual(modelQuerySignature(role), modelQuerySignature({ ...role, credentialConfigured: true }));
});

test('persists enabled models with conversation model, effort and approval choices', () => {
  const role = roleFromRuntime({ slot: 'Mid', harness_id: 'codex_cli', enabled_models: [' model-a ', 'model-b', 'model-a', '', 4],
    permission_preset: 'on-request', model_config: { model: 'model-a', reasoning_effort: 'high' },
    route: { kind: 'ccswitch', auth_mode: 'ccswitch' } }, 'Mid');
  assert.deepEqual(role.enabledModels, ['model-a', 'model-b']);
  const payload = settingsPayload(role);
  assert.deepEqual(payload.enabled_models, ['model-a', 'model-b']);
  assert.deepEqual(payload.model_config, { model: 'model-a', reasoning_effort: 'high' });
  assert.equal(payload.permission_preset, 'on-request');
});

test('filters conversation model choices without changing model query identity', () => {
  const models = ['model-a', 'model-b', 'model-c'];
  assert.equal(enabledModelChoices(defaultRole('Low'), models), models);
  const role = { ...defaultRole('Low'), enabledModels: ['model-c', 'model-a', 'retired-model'] };
  assert.deepEqual(enabledModelChoices(role, models), ['model-a', 'model-c']);
  assert.equal(modelQuerySignature(role), modelQuerySignature(defaultRole('Low')));
});

test('account credentials and role bindings are serialized independently', () => {
  const [account] = accountsFromSettings({ accounts: [{ ...runtime('Top'), id: 'saved-account', label: '共享账户',
    enabled_models: ['model-b'], route: { kind: 'native', auth_mode: 'api_key', secret: 'not-client-data' } }] });
  const low = { ...defaultRole('Low'), effort: 'high', permission: 'old-mode', persona: '保留执行提示词' };
  const bound = bindAccount(low, account);
  assert.equal(account.secret, '');
  assert.deepEqual(bindingPayload(bound), { slot: 'Low', account_id: 'saved-account',
    model_config: { model: '', reasoning_effort: '' }, permission_preset: '', persona: '保留执行提示词' });
  const login = accountPayload({ ...account, secret: 'explicit-login-only' });
  assert.equal(login.route.secret, 'explicit-login-only');
  assert.equal('model_config' in login || 'persona' in login || 'permission_preset' in login, false);
  assert.deepEqual(enabledModelChoices({ ...account, modelsDisabled: true, enabledModels: [] }, ['model-b']), []);
});
