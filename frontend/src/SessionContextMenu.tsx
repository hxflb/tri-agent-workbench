import { useLayoutEffect, useRef } from 'react';
import { createPortal } from 'react-dom';

export type SessionMenuAnchor = { id: string; x: number; y: number; trigger: HTMLButtonElement };

export function PopupActionMenu<Action extends string>({anchor, label, above, items, onClose, onAction}: {
  anchor: SessionMenuAnchor; label: string; above?: boolean;
  items: {action: Action; label: string; disabled?: boolean; destructive?: boolean}[];
  onClose: () => void; onAction: (action: Action) => void;
}) {
  const menuRef = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const menu = menuRef.current!;
    const margin = 6;
    menu.style.left = `${Math.max(margin, Math.min(anchor.x, window.innerWidth - menu.offsetWidth - margin))}px`;
    const top = above ? anchor.y - menu.offsetHeight : anchor.y;
    menu.style.top = `${Math.max(margin, Math.min(top, window.innerHeight - menu.offsetHeight - margin))}px`;
    (menu.querySelector<HTMLButtonElement>('button:not(:disabled)') || menu).focus({preventScroll: true});
    const dismissOutside = (event: PointerEvent) => {
      if (!menu.contains(event.target as Node) && !anchor.trigger.contains(event.target as Node)) onClose();
    };
    const dismissOnScroll = (event: Event) => {
      if (!menu.contains(event.target as Node)) onClose();
    };
    document.addEventListener('pointerdown', dismissOutside, true);
    document.addEventListener('scroll', dismissOnScroll, true);
    window.addEventListener('resize', onClose);
    window.addEventListener('blur', onClose);
    return () => {
      document.removeEventListener('pointerdown', dismissOutside, true);
      document.removeEventListener('scroll', dismissOnScroll, true);
      window.removeEventListener('resize', onClose);
      window.removeEventListener('blur', onClose);
    };
  }, [above, anchor, onClose]);

  return createPortal(<div ref={menuRef} className="session-context-menu" role="menu" aria-label={label} tabIndex={-1}
    onContextMenu={event => event.preventDefault()}
    onKeyDown={event => {
      if (event.key === 'Escape' || event.key === 'Tab') {
        onClose(); anchor.trigger.focus({preventScroll: true});
        if (event.key === 'Escape') event.preventDefault();
      } else if (['ArrowUp', 'ArrowDown', 'Home', 'End'].includes(event.key)) {
        event.preventDefault();
        const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)'));
        const focused = items.indexOf(document.activeElement as HTMLButtonElement);
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? items.length - 1
          : (focused + (event.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length;
        items[next]?.focus();
      }
    }}>
    {items.map(item => <button key={item.action} type="button" role="menuitem" tabIndex={-1}
      className={item.destructive ? 'destructive' : undefined} disabled={item.disabled} onClick={() => onAction(item.action)}>{item.label}</button>)}
  </div>, document.body);
}

export function SessionContextMenu({anchor, disabled, onClose, onAction}: {
  anchor: SessionMenuAnchor; disabled: boolean; onClose: () => void;
  onAction: (action: 'archive' | 'delete') => void;
}) {
  return <PopupActionMenu anchor={anchor} label="会话操作" onClose={onClose} onAction={onAction} items={[
    {action: 'archive', label: '归档会话', disabled}, {action: 'delete', label: '删除会话', disabled, destructive: true},
  ]} />;
}
