import type { Slot } from './settings';

export const promptModes = [
  { label: '单 Agent', count: 1, flow: '' },
  { label: '2 Agent · 双门禁', count: 2, flow: '双门禁' },
  { label: '2 Agent · 顺序圆桌', count: 2, flow: '顺序圆桌' },
  { label: '3 Agent · 双门禁', count: 3, flow: '双门禁' },
  { label: '3 Agent · 顺序圆桌', count: 3, flow: '顺序圆桌' },
];

export function roleModes(slot: Slot) {
  return promptModes.filter(mode => mode.count >= ({ Top: 1, Low: 2, Mid: 3 }[slot]));
}

export function appliesToMode(item: { id: string; path: [string, string] }, mode: typeof promptModes[number]) {
  const [group] = item.path;
  if (item.id === 'solo') return mode.count === 1;
  if (group === '独立处理' || group === '附件与工具') return true;
  if (mode.count === 1) return false;
  if (mode.count === 2 && ['routine_medium', 'review_record', 'plan_refine', 'plan_feedback'].includes(item.id)) return false;
  if (group === '困难 · 双门禁' || group === '困难 · 顺序圆桌') return group === `困难 · ${mode.flow}`;
  return true;
}
