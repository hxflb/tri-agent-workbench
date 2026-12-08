const paths = {
  general: 'M4 7h7m4 0h5M4 17h2m4 0h10M11 4v6m-5 4v6',
  accounts: 'M8 10a4 4 0 1 0 8 0 4 4 0 1 0-8 0M4 21a8 8 0 0 1 16 0',
  personas: 'M4 4h16v12H9l-5 4zM8 8h8m-8 4h5',
  orchestration: 'M9 3h6v5H9zM12 8v4M5 16v-4h14v4M2 16h6v5H2zm14 0h6v5h-6z',
  tools: 'M4 3v17h17M8 16v-4m5 4V7m5 9V9',
  maintenance: 'M20 7a6 6 0 0 1-8 7l-6 6a2 2 0 0 1-3-3l6-6a6 6 0 0 1 8-8l-4 4 3 3z',
  archives: 'M3 4h18v4H3zM5 8v12h14V8m-10 4h6',
  back: 'm14 5-7 7 7 7',
  next: 'm9 6 6 6-6 6',
  install: 'M12 3v11m-4-4 4 4 4-4M4 16v4h16v-4',
  uninstall: 'M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v5m4-5v5',
  register: 'M10 13a4 4 0 0 0 6 1l4-4a4 4 0 0 0-6-6l-2 2m2 5a4 4 0 0 0-6-1l-4 4a4 4 0 0 0 6 6l2-2',
  unregister: 'm4 4 16 16M7 11l-3 3a4 4 0 0 0 6 6l3-3m-2-10 3-3a4 4 0 0 1 6 6l-3 3',
  check: 'M20 12a8 8 0 1 1-3-6m-8 6 3 3 8-9',
  changes: 'M13 3H6v18h12V8zm0 0v5h5M9 12h6m-6 4h6',
  refresh: 'M20 4v5h-5m5 0a8 8 0 0 0-14-3L4 9m0 11v-5h5m-5 0a8 8 0 0 0 14 3l2-3',
  console: 'm4 8 8-5 8 5-8 5zM4 12l8 5 8-5M4 16l8 5 8-5',
};

export function ConsoleGlyph({ name }: { name: keyof typeof paths }) {
  return <svg aria-hidden="true" focusable="false" width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7" strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]} /></svg>;
}
