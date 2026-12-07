export type SlotModel = { model: string; harness: string; provider: string; routeKind: string;
  accountId?: string; homeName?: string; effort?: string; permission?: string };

const providers: Record<string, { name: string; icon: string }> = {
  openai: { name: 'OpenAI', icon: 'openai' },
  deepseek: { name: 'DeepSeek', icon: 'deepseek-color' },
  qoder: { name: 'Qoder', icon: 'qoder' },
  anthropic: { name: 'Anthropic', icon: 'anthropic' },
  google: { name: 'Google', icon: 'gemini-color' },
  qwen: { name: '通义千问', icon: 'qwen-color' },
  zhipu: { name: '智谱', icon: 'zhipu-color' },
  moonshot: { name: 'Moonshot AI', icon: 'moonshot' },
  stepfun: { name: '阶跃星辰', icon: 'stepfun-color' },
  openrouter: { name: 'OpenRouter', icon: 'openrouter' },
  mistral: { name: 'Mistral AI', icon: 'mistral-color' },
  minimax: { name: 'MiniMax', icon: 'minimax-color' },
  xai: { name: 'xAI', icon: 'xai' },
};

const families: [RegExp, string][] = [
  [/^(?:gpt(?:[-_.\d]|$)|o[134](?:[-_.]|$)|codex(?:[-_.]|$))/, 'openai'],
  [/^deepseek(?:[-_.]|$)/, 'deepseek'], [/^qoder(?:[-_.]|$)/, 'qoder'],
  [/^claude(?:[-_.]|$)/, 'anthropic'], [/^(?:gemini|gemma)(?:[-_.\d]|$)/, 'google'],
  [/^(?:qwen|qwq)(?:[-_.\d]|$)/, 'qwen'], [/^(?:glm|chatglm)(?:[-_.\d]|$)/, 'zhipu'],
  [/^(?:kimi|moonshot)(?:[-_.\d]|$)/, 'moonshot'], [/^step(?:[-_.\d]|$)/, 'stepfun'],
  [/^(?:mistral|mixtral|codestral|devstral)(?:[-_.\d]|$)/, 'mistral'], [/^minimax(?:[-_.\d]|$)/, 'minimax'],
  [/^grok(?:[-_.\d]|$)/, 'xai'],
];

function providerKey(value: string): string {
  const key = value.toLowerCase().replace(/[^a-z0-9]/g, '');
  if (['deepseekai', 'dsh'].includes(key)) return 'deepseek';
  if (['alibaba', 'alibabacloud', 'dashscope'].includes(key)) return 'qwen';
  if (['zai', 'zhipuai'].includes(key)) return 'zhipu';
  if (key === 'moonshotai') return 'moonshot';
  if (key === 'mistralai') return 'mistral';
  return Object.hasOwn(providers, key) ? key : '';
}

export function identifyModel(modelId: string, fallbackProvider = '', nativeHarness = '') {
  const model = modelId.trim();
  const [namespace, ...segments] = model.toLowerCase().split('/');
  const family = families.find(([pattern]) => pattern.test(segments.at(-1) || namespace))?.[1];
  const native = nativeHarness === 'codex_cli' ? 'openai' : providerKey(nativeHarness);
  const key = (segments.length && providerKey(namespace)) || family || providerKey(fallbackProvider) || native;
  const provider = key ? providers[key] : undefined;
  return { model, provider: provider?.name, icon: provider?.icon };
}

export function modelIdentity(runtime?: SlotModel) {
  return runtime && identifyModel(runtime.model, runtime.provider, runtime.routeKind === 'native' ? runtime.harness : '');
}
