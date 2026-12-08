import { useLayoutEffect, useRef, type ReactNode, type RefObject } from 'react';
import { createPortal } from 'react-dom';

export function ComposerSettingsPopup({ anchor, title, description, id, children, error, saving, confirmDisabled, onConfirm, onClose }: {
  anchor: RefObject<HTMLButtonElement | null>; title: string; description: string; id: string;
  children: ReactNode; error?: string; saving?: boolean; confirmDisabled?: boolean; onConfirm?: () => void; onClose: () => void;
}) {
  const popup = useRef<HTMLElement>(null);
  useLayoutEffect(() => {
    const button = anchor.current;
    const panel = popup.current;
    if (!button || !panel) return;
    const reposition = () => {
      const { left, top } = button.getBoundingClientRect();
      const viewportWidth = document.documentElement.clientWidth;
      panel.style.left = `${Math.max(8, Math.min(left, viewportWidth - panel.offsetWidth - 8))}px`;
      panel.style.bottom = `${window.innerHeight - top + 8}px`;
      panel.style.maxHeight = `${Math.max(0, top - 16)}px`;
    };
    reposition();
    panel.focus({ preventScroll: true });
    const observer = new ResizeObserver(reposition);
    observer.observe(button);
    const composer = button.closest('.composer-wrap');
    if (composer) observer.observe(composer);
    window.addEventListener('resize', reposition);
    window.addEventListener('scroll', reposition, true);
    return () => {
      observer.disconnect();
      window.removeEventListener('resize', reposition);
      window.removeEventListener('scroll', reposition, true);
    };
  }, [anchor]);

  return createPortal(<section ref={popup} className="composer-settings-popup" id={id} role="dialog" aria-label={title} tabIndex={-1}
    onKeyDown={event => {
      if (event.key !== 'Escape' || saving || event.defaultPrevented) return;
      event.stopPropagation();
      onClose();
    }}>
    <header className="inspector-head"><div><strong>{title}</strong><span>{description}</span></div></header>
    <div className="inspector-scroll">{children}</div>
    <footer className="composer-settings-actions">
      {error && <p className="error-line" role="alert">{error}</p>}
      <div>
        <button type="button" disabled={saving} onClick={onClose}>{onConfirm ? '取消' : saving ? '正在保存…' : '关闭'}</button>
        {onConfirm && <button type="button" className="primary" disabled={saving || confirmDisabled} onClick={onConfirm}>{saving ? '正在保存…' : '确定'}</button>}
      </div>
    </footer>
  </section>, document.body);
}
