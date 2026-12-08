import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';

export function ComposerTooltips({ children, as: Wrapper = 'footer', className = 'composer-wrap' }: {
  children: ReactNode; as?: 'footer' | 'div' | 'ul'; className?: string;
}) {
  const [anchor, setAnchor] = useState<HTMLElement | null>(null);
  const bubble = useRef<HTMLDivElement>(null);
  const description = anchor?.dataset.tooltip;
  const dismiss = () => setAnchor(null);
  const findButton = (target: EventTarget) => target instanceof Element
    ? target.closest<HTMLElement>('button[data-tooltip]') : null;

  useLayoutEffect(() => {
    if (!anchor || !bubble.current) return;
    const bounds = anchor.getBoundingClientRect();
    const { width, height } = bubble.current.getBoundingClientRect();
    const left = Math.max(8, Math.min(bounds.left + (bounds.width - width) / 2, document.documentElement.clientWidth - width - 8));
    bubble.current.style.left = `${left}px`;
    bubble.current.style.top = `${bounds.top >= height + 16 ? bounds.top - height - 8 : bounds.bottom + 8}px`;
  }, [anchor, description]);

  useEffect(() => {
    if (!anchor) return;
    const hide = () => setAnchor(null);
    window.addEventListener('resize', hide);
    window.addEventListener('scroll', hide, true);
    return () => {
      window.removeEventListener('resize', hide);
      window.removeEventListener('scroll', hide, true);
    };
  }, [anchor]);

  return <Wrapper className={className}
    onPointerOver={event => { if (event.pointerType === 'mouse') setAnchor(findButton(event.target)); }}
    onPointerLeave={dismiss}
    onPointerDownCapture={dismiss}
    onFocus={event => { if (event.target.matches(':focus-visible')) setAnchor(findButton(event.target)); }}
    onBlur={dismiss}
    onKeyDown={event => { if (event.key === 'Escape' || event.key === 'Enter' || event.key === ' ') dismiss(); }}>
    {children}
    {description && createPortal(<div ref={bubble} className="composer-tooltip" role="tooltip">{description}</div>, document.body)}
  </Wrapper>;
}
