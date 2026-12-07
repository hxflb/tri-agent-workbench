import * as Select from '@radix-ui/react-select';
import { Children, createContext, isValidElement, useContext, useRef, type ComponentProps, type ReactNode } from 'react';

export const MenuPortalContainer = createContext<HTMLElement | null>(null);

function useMenuFocus(onPointerSelectClose?: () => void) {
  const pointerSelected = useRef(false);
  const contentProps: ComponentProps<typeof Select.Content> = {
    onCloseAutoFocus: event => {
      if (!pointerSelected.current) return;
      pointerSelected.current = false;
      event.preventDefault();
      onPointerSelectClose?.();
    },
  };
  const itemProps: Pick<ComponentProps<typeof Select.Item>, 'onPointerUp' | 'onClick' | 'onKeyDown'> = {
    onPointerUp: event => { if (event.pointerType === 'mouse' && event.button === 0) pointerSelected.current = true; },
    onClick: event => { if (event.detail > 0) pointerSelected.current = true; },
    onKeyDown: () => { pointerSelected.current = false; },
  };
  return {
    contentProps,
    itemProps,
    onOpenChange: (open: boolean) => { if (open) pointerSelected.current = false; },
  };
}

interface Props {
  children: ReactNode; value: string; onValueChange: (value: string) => void;
  className?: string; 'aria-label'?: string; disabled?: boolean; title?: string; placeholder?: string; 'data-tooltip'?: string;
  onPointerSelectClose?: () => void;
}
export function Menu({ children, value, onValueChange, disabled, className = '', placeholder, onPointerSelectClose, ...props }: Props) {
  const container = useContext(MenuPortalContainer);
  const { contentProps, itemProps, onOpenChange } = useMenuFocus(onPointerSelectClose);
  return <Select.Root value={value} onValueChange={onValueChange} disabled={disabled}
    onOpenChange={onOpenChange}>
    <Select.Trigger {...props} className={'menu-trigger ' + className}><Select.Value placeholder={placeholder} /></Select.Trigger>
    <Select.Portal container={container}><Select.Content position="popper" sideOffset={5} collisionPadding={8} className="menu-popup"
      {...contentProps}><Select.Viewport>
      {Children.map(children, child => {
        if (!isValidElement<{value?: string; children: ReactNode}>(child)) return null;
        const label = Children.toArray(child.props.children).join('');
        const id = child.props.value ?? label;
        return <Select.Item {...itemProps} value={id} key={id} textValue={label} className="menu-option"><Select.ItemText>{label}</Select.ItemText><Select.ItemIndicator aria-hidden="true">✓</Select.ItemIndicator></Select.Item>;
      })}
    </Select.Viewport></Select.Content></Select.Portal>
  </Select.Root>;
}
export function ModelField({value, choices, onChange, label = '模型选择', disabled = false, loading = false, error = ''}: {
  value: string; choices: string[]; onChange: (value: string) => void; label?: string;
  disabled?: boolean; loading?: boolean; error?: string;
}) {
  const options = [...new Set(choices)];
  const { contentProps, itemProps, onOpenChange } = useMenuFocus();
  return <span className="model-field"><Select.Root value={value} onValueChange={onChange} disabled={disabled || (!options.length && !error)} onOpenChange={onOpenChange}>
    <Select.Trigger className="menu-trigger model-trigger" aria-label={label} title={error || '选择模型'}>
      <Select.Value placeholder={loading ? '正在获取模型…' : error ? '模型清单获取失败' : '选择模型'} />
    </Select.Trigger>
    <Select.Portal><Select.Content position="popper" sideOffset={5} collisionPadding={8} className="menu-popup model-popup" {...contentProps}>
      {error && <div className="model-menu-status model-menu-error" role="status">{error}</div>}
      <Select.Viewport>{options.map(id => <Select.Item {...itemProps} value={id} key={id} textValue={id} className="menu-option">
        <Select.ItemText>{id}</Select.ItemText><Select.ItemIndicator aria-hidden="true">✓</Select.ItemIndicator>
      </Select.Item>)}</Select.Viewport>
    </Select.Content></Select.Portal>
  </Select.Root></span>;
}
