(message, operation, inspect, fill) => {
    let root = document;
    const frames = [];
    for (const step of message.scope || []) {
        const hosts = root.querySelectorAll(step.selector);
        if (hosts.length !== 1) return {error:'作用域宿主不存在或不唯一。'};
        const host = hosts[0];
        if (step.kind === 'frame') {
            if (host.localName !== 'iframe' || !host.contentDocument) return {error:'不是可访问的同源 iframe。'};
            frames.push(host);
            root = host.contentDocument;
        } else {
            if (!host.shadowRoot) return {error:'目标没有开放的 Shadow Root。'};
            root = host.shadowRoot;
        }
    }
    const doc = root.ownerDocument || root;
    const win = doc.defaultView;
    const key = Symbol.for('workbench.panel.elements.v1');
    const store = document[key] ??= {ids:new WeakMap(), nodes:new Map()};
    const remember = element => {
        let id = store.ids.get(element);
        if (!store.nodes.has(id)) {
            if (store.nodes.size >= 4096) store.nodes.delete(store.nodes.keys().next().value);
            id = Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2,'0')).join('');
            store.ids.set(element, id);
            store.nodes.set(id, new WeakRef(element));
        }
        return id;
    };
    const select = (selector, ref) => {
        if (!ref) return root.querySelectorAll(selector);
        const element = store.nodes.get(ref)?.deref();
        if (!element?.isConnected || element.getRootNode() !== root) throw Error('元素引用过期或不属于该作用域，请重新 inspect。');
        return [element];
    };
    const resolve = (selector, ref, allowMissing=false) => {
        const nodes = select(selector, ref);
        if (!nodes.length && allowMissing) return null;
        if (nodes.length !== 1) throw Error('目标必须唯一匹配；当前匹配 '+nodes.length+' 个。');
        return nodes[0];
    };
    const shown = el => !!el?.getClientRects().length && el.checkVisibility({opacityProperty:true,visibilityProperty:true});
    const disabled = el => el.matches(':disabled') || !!el.closest('[inert],[aria-disabled=true]');
    const val = el => el.isContentEditable ? el.textContent : el.value;
    const name = el => (el.getAttribute('aria-label') || (el.getAttribute('aria-labelledby') || '').split(/\s+/).map(id => root.getElementById(id)?.innerText || '').join(' ').trim() ||
        el.labels?.[0]?.innerText || el.getAttribute('alt') || el.getAttribute('placeholder') || (el.matches('button,a,summary,[role=button]') ? el.innerText : '') || el.title || '').slice(0,160);
    try {
        const {selector, ref, condition, expected} = message;
        if (operation === 'inspect') {
            if (message.view==='layout') {
                if (!selector && !ref) throw Error('布局诊断需要唯一目标。');
                const node=resolve(selector,ref), rect=node.getBoundingClientRect();
                const describe=element=>element && ({tag:element.localName,id:element.id?.slice(0,100),classes:(element.getAttribute('class')||'').slice(0,160)});
                const parent=element=>element.parentElement || element.getRootNode().host;
                const clipped_by=[];
                let scroll_container=null, left=Math.max(0,rect.left),top=Math.max(0,rect.top),right=Math.min(win.innerWidth,rect.right),bottom=Math.min(win.innerHeight,rect.bottom);
                for(let ancestor=parent(node);ancestor;ancestor=parent(ancestor)) {
                    const style=win.getComputedStyle(ancestor),box=ancestor.getBoundingClientRect();
                    const x=box.left+ancestor.clientLeft,y=box.top+ancestor.clientTop;
                    const clipX=/^(auto|scroll|hidden|clip|overlay)$/.test(style.overflowX),clipY=/^(auto|scroll|hidden|clip|overlay)$/.test(style.overflowY);
                    if (!scroll_container && ((/auto|scroll|overlay/.test(style.overflowX)&&ancestor.scrollWidth>ancestor.clientWidth)||(/auto|scroll|overlay/.test(style.overflowY)&&ancestor.scrollHeight>ancestor.clientHeight))) scroll_container=describe(ancestor);
                    const axes=[];
                    if(clipX){if(rect.left<x || rect.right>x+ancestor.clientWidth) axes.push('x');left=Math.max(left,x);right=Math.min(right,x+ancestor.clientWidth);}
                    if(clipY){if(rect.top<y || rect.bottom>y+ancestor.clientHeight) axes.push('y');top=Math.max(top,y);bottom=Math.min(bottom,y+ancestor.clientHeight);}
                    if(axes.length && clipped_by.length<16) clipped_by.push({element:describe(ancestor),axes});
                }
                const hasArea=right>left && bottom>top;
                let x=(left+right)/2,y=(top+bottom)/2;
                let hit=hasArea?root.elementFromPoint(x,y):null, blocker=hit && !node.contains(hit)?hit:null;
                for(const frame of [...frames].reverse()) {
                    const frameRect=frame.getBoundingClientRect();x+=frameRect.left+frame.clientLeft;y+=frameRect.top+frame.clientTop;
                    const outer=frame.getRootNode().elementFromPoint(x,y);if(outer && outer!==frame) blocker=outer;
                }
                const scrolling=doc.scrollingElement;
                if(!scroll_container && scrolling && (scrolling.scrollHeight>scrolling.clientHeight||scrolling.scrollWidth>scrolling.clientWidth)) scroll_container=describe(scrolling);
                return {target:describe(node),visible:shown(node)&&frames.every(shown),disabled:disabled(node),has_visible_area:hasArea,
                    pointer_events:win.getComputedStyle(node).pointerEvents,blocked_by:describe(blocker),clipped_by,scroll_container};
            }
            const query = selector || (message.view === 'actions' ? 'button,input,select,textarea,a[href],summary,[role],[tabindex],[contenteditable],[draggable=true]' : null);
            return inspect(query, message.limit || 20, ref ? select(null,ref) : null, (el,entry) => {
                const type = entry.type;
                const role = el.getAttribute('role') || (el.matches('input') ? ({checkbox:'checkbox',radio:'radio',search:'searchbox',submit:'button',button:'button'}[type] || 'textbox') : el.matches('select') ? 'combobox' : entry.role);
                const summary = {ref:remember(el), role, name:name(el), visible:entry.visible, disabled:entry.disabled, editable:entry.editable};
                if (el.matches('input[type=checkbox],input[type=radio]')) summary.checked = el.checked;
                return message.view === 'actions' ? summary : {...entry, ...summary, name:entry.name, accessible_name:summary.name};
            }, root, win);
        }
        if (operation === 'wait_for' && condition === 'url_equals') return {matched:win.location.href === expected};
        if (operation === 'wait_for' && condition === 'count') return {matched:select(selector,ref).length === message.count};
        const el = selector || ref ? resolve(selector, ref, operation === 'wait_for') : null;
        if (operation === 'wait_for') {
            if (condition === 'focused') return {matched:!!el && root.activeElement===el && frames.every(frame=>frame.getRootNode().activeElement===frame)};
            if (condition === 'checked') return {matched:!!el?.matches('input[type=checkbox],input[type=radio]') && el.checked===message.checked};
            if (condition === 'selected_values') {
                const values=Array.from(el?.selectedOptions || [], option=>option.value).sort();
                return {matched:!!el?.matches('select[multiple]') && JSON.stringify(values)===JSON.stringify([...message.values].sort())};
            }
            if (condition === 'visible') return {matched:shown(el)};
            if (condition === 'hidden') return {matched:!shown(el)};
            if (condition === 'enabled') return {matched:shown(el) && !disabled(el)};
            if (condition === 'text_contains') return {matched:(!selector && !ref || shown(el)) && (el || (root === doc ? doc.body : root))?.[root !== doc && !el ? 'textContent' : 'innerText']?.includes(expected) === true};
            if (!el) return {matched:false};
            if (!(el.isContentEditable || el.matches('textarea') || el instanceof win.HTMLInputElement && ['search','text','tel','url','email','number'].includes(el.type)) ||
                /(?:password|one-time-code|cc-)/i.test(el.getAttribute('autocomplete') || '')) throw Error('仅允许核对普通文本字段。');
            return {matched:val(el) === expected};
        }
        if (!shown(el) || frames.some(frame => !shown(frame))) throw Error('目标不可见。');
        const toTop = (point, check) => {
            let {x,y} = point;
            for (const frame of [...frames].reverse()) {
                const rect = frame.getBoundingClientRect();
                if (Math.abs(rect.width-frame.offsetWidth)>1 || Math.abs(rect.height-frame.offsetHeight)>1 || frame.ownerDocument.defaultView.getComputedStyle(frame).transform !== 'none') throw Error('不支持变换后的 iframe 坐标。');
                x += rect.left+frame.clientLeft; y += rect.top+frame.clientTop;
                if (check && frame.getRootNode().elementFromPoint(x,y) !== frame) throw Error('iframe 被遮挡或在视口外。');
            }
            return {x,y};
        };
        if (operation === 'clip') {
            const rect = el.getBoundingClientRect();
            if (rect.width * rect.height > 4000000 || !rect.width || !rect.height) throw Error('元素尺寸不适合截图。');
            if (frames.length && (rect.left<0 || rect.top<0 || rect.right>win.innerWidth || rect.bottom>win.innerHeight)) throw Error('截图目标不完全位于 iframe 视口内。');
            const corner = toTop({x:rect.left,y:rect.top},false);
            return {clip:{x:corner.x+scrollX,y:corner.y+scrollY,width:rect.width,height:rect.height,scale:1}};
        }
        if (disabled(el)) throw Error('目标已禁用。');
        if (operation==='approve_click' || operation==='reviewed_click') {
            if (!(el instanceof win.HTMLElement)) throw Error('只支持可激活的 HTML 目标。');
            if (operation==='reviewed_click') {
                el.scrollIntoView({block:'nearest',inline:'nearest',behavior:'instant'});
                const rect=el.getBoundingClientRect(), x=(Math.max(0,rect.left)+Math.min(win.innerWidth,rect.right))/2, y=(Math.max(0,rect.top)+Math.min(win.innerHeight,rect.bottom))/2;
                if (!el.contains(root.elementFromPoint(x,y))) throw Error('目标已被遮挡。');
                toTop({x,y},true);
            }
            const field=resolve(null,message.field_ref);
            if (!(field.isContentEditable || field.matches('textarea') || field instanceof win.HTMLInputElement && ['search','text','tel','url','email','number'].includes(field.type)) ||
                /(?:password|one-time-code|cc-)/i.test(field.autocomplete||'') || val(field)!==message.expected) throw Error('字段状态与批准值不一致。');
            if (operation==='approve_click') return {ref:remember(el)};
            win.HTMLElement.prototype.click.call(el);
            return {clicked:true,reviewed:true};
        }
        if (operation==='upload') {
            if (location.origin!==message.origin || !el.matches('input[type=file]')) throw Error('页面变化或目标不是文件输入框。');
            const file=new File([Uint8Array.from(atob(message.base64),ch=>ch.charCodeAt(0))],message.name);
            const transfer=new DataTransfer(); transfer.items.add(file); el.files=transfer.files;
            for(const type of ['input','change']) el.dispatchEvent(new Event(type,{bubbles:true}));
            return {selected:el.files.length===1 && el.files[0].name===file.name,bytes:file.size};
        }
        if (operation === 'fill') {
            const field_ref=remember(el);
            return {...fill(el,message.value,win),field_ref};
        }
        if (operation === 'press_key') {
            el.focus();
            if (root.activeElement !== el || frames.some(frame => frame.getRootNode().activeElement !== frame)) throw Error('无法聚焦目标，未发送按键。');
            return {focused:true};
        }
        if (operation === 'select_multiple') {
            if (!(el instanceof win.HTMLSelectElement) || !el.multiple) throw Error('目标不是原生多选列表。');
            const choices = Array.from(el.options), wanted = new Set(message.values);
            for (const value of wanted) if (choices.filter(option => option.value === value).length !== 1) throw Error('选项缺失或值不唯一。');
            const changes = choices.filter(option => option.selected !== wanted.has(option.value));
            if (changes.some(option => option.matches(':disabled'))) throw Error('不能更改禁用选项。');
            for (const option of changes) option.selected = wanted.has(option.value);
            if (changes.length) for (const type of ['input','change']) el.dispatchEvent(new win.Event(type,{bubbles:true}));
            const selected = Array.from(el.selectedOptions);
            return {changed:!!changes.length,matched:el.isConnected && selected.length===wanted.size && selected.every(option=>wanted.has(option.value))};
        }
        if (operation === 'select_option') {
            if (!(el instanceof win.HTMLSelectElement) || el.multiple) throw Error('目标不是原生单选下拉框。');
            const choices = Array.from(el.options).filter(item => item.value === message.value);
            if (choices.length !== 1 || choices[0].matches(':disabled')) throw Error('选项不存在、不唯一或已禁用。');
            const changed = el.selectedIndex !== choices[0].index;
            if (changed) {
                el.selectedIndex = choices[0].index;
                for (const type of ['input','change']) el.dispatchEvent(new Event(type,{bubbles:true}));
            }
            return {changed,matched:el.isConnected && el.value === message.value};
        }
        if (operation === 'checked' || operation === 'set_checked') {
            if (!el.matches('input[type=checkbox],input[type=radio]')) throw Error('目标不是原生复选框或单选框。');
            if (el.checked === message.checked || operation === 'checked') return {matched:el.checked === message.checked,changed:false};
            if (el.type === 'radio' && !message.checked) throw Error('请选择同组另一个单选框。');
        }
        const point = (node, position, scroll) => {
            if (scroll) node.scrollIntoView({block:'nearest',inline:'nearest',behavior:'instant'});
            const rect = node.getBoundingClientRect();
            const left=Math.max(0,rect.left), right=Math.min(win.innerWidth,rect.right), top=Math.max(0,rect.top), bottom=Math.min(win.innerHeight,rect.bottom);
            const fraction = position === 'before' ? .15 : position === 'after' ? .85 : .5;
            const x=left+(right-left)*fraction, y=top+(bottom-top)*fraction;
            const hit = root.elementFromPoint(x,y);
            if (right<=left || bottom<=top || !node.contains(hit)) throw Error(`目标被遮挡或位于视口外；命中 ${hit?.localName || '无'}，位置 ${Math.round(x)},${Math.round(y)}，视口 ${innerWidth}×${innerHeight}。`);
            const mapped = toTop({x,y},true);
            return operation === 'html_drag' ? {x,y} : mapped;
        };
        let target;
        if (['drag','html_drag','drag_end_point'].includes(operation)) {
            target = resolve(message.destination_selector,message.destination_ref);
            if (!shown(target) || disabled(target)) throw Error('拖动落点不可用。');
        }
        if (operation === 'drag_end_point') return {end:point(target,message.position,true)};
        const start = point(el,'center',!message.probe);
        if (operation === 'html_drag') {
            const transfer = new DataTransfer();
            const fire = (node,type,at) => node.dispatchEvent(new DragEvent(type,{bubbles:true,cancelable:true,dataTransfer:transfer,clientX:at.x,clientY:at.y}));
            if (!fire(el,'dragstart',start)) throw Error('网页取消了拖动。');
            try {
                const end = point(target,message.position,true);
                fire(target,'dragenter',end);
                if (fire(target,'dragover',end)) throw Error('落点未接受拖放。');
                fire(target,'drop',end);
            } finally { fire(el,'dragend',start); }
            return {dragged:true};
        }
        return {ref:remember(el), start, destination_ref:target && remember(target), html_drag:!!target && el.draggable === true};
    } catch (error) { return operation==='reviewed_click' ? {rejected:true} : {error:String(error.message).slice(0,240)}; }
}
