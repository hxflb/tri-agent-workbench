using System;
using System.Collections.Generic;
using System.Linq;
using System.Threading.Tasks;
using Microsoft.Web.WebView2.Core;

partial class PanelWindow {
    sealed class BrowserDiagnostics {
        const int Capacity = 100;
        readonly Queue<ConsoleEntry> console = new Queue<ConsoleEntry>();
        readonly Queue<NetworkEntry> network = new Queue<NetworkEntry>();
        bool consoleAvailable;
        public int Cursor { get; private set; }

        sealed class ConsoleEntry {
            public int seq { get; set; }
            public string level { get; set; }
            public string text { get; set; }
            public string source { get; set; }
        }

        sealed class NetworkEntry {
            public int seq { get; set; }
            public string method { get; set; }
            public string url { get; set; }
            public int? status { get; set; }
            public string request_id { get; set; }
            public string state { get; set; }
            public string reason { get; set; }
            public DateTime started;
            public string started_at { get { return started.ToString("o"); } }
            public double? elapsed;
            public double duration_ms { get { return elapsed ?? Math.Max(0,(DateTime.UtcNow-started).TotalMilliseconds); } }
        }

        static void Add<T>(Queue<T> entries, T entry) {
            if (entries.Count == Capacity) entries.Dequeue();
            entries.Enqueue(entry);
        }

        public void Reset() { console.Clear(); network.Clear(); }

        static Dictionary<string, object> ObjectAt(Dictionary<string, object> entry, string name) {
            object value;
            return entry.TryGetValue(name, out value) ? value as Dictionary<string, object> : null;
        }

        static string Short(string value, int max = 500) {
            if (value == null || value.Length <= max) return value;
            return value.Substring(0, Char.IsHighSurrogate(value[max - 1]) ? max - 1 : max);
        }

        static string SafeUrl(string value) {
            Uri url;
            if (!Web(value) || !Uri.TryCreate(value, UriKind.Absolute, out url)) return null;
            return Short(url.GetLeftPart(UriPartial.Path));
        }

        public async Task AttachNetwork(CoreWebView2 core) {
            foreach (var name in new[]{"requestWillBeSent","responseReceived","loadingFailed","loadingFinished"}) {
                string kind=name;
                core.GetDevToolsProtocolEventReceiver("Network."+kind).DevToolsProtocolEventReceived += (sender,args) => {
                    if (args.ParameterObjectAsJson.Length > 2000000) return;
                    var entry=Json.Deserialize<Dictionary<string,object>>(args.ParameterObjectAsJson);
                    string id=Get(entry,"requestId");
                    var row=network.LastOrDefault(item=>item.request_id==id);
                    if (kind=="requestWillBeSent") {
                        var request=ObjectAt(entry,"request");
                        var url=request==null ? null : SafeUrl(Get(request,"url"));
                        if (url==null) return;
                        if (row!=null && row.state=="pending") { row.state="redirected"; row.elapsed=row.duration_ms; row.seq=++Cursor; }
                        Add(network,new NetworkEntry{seq=++Cursor,request_id=id,method=Short(Get(request,"method"),24),url=url,state="pending",started=DateTime.UtcNow});
                    } else if (row!=null) {
                        if (kind=="responseReceived") {
                            var response=ObjectAt(entry,"response");
                            if (response!=null) row.status=Convert.ToInt32(response["status"]);
                        } else {
                            row.elapsed=row.duration_ms;
                            row.state=kind=="loadingFinished" ? "completed" : entry.ContainsKey("canceled") && true.Equals(entry["canceled"]) ? "canceled" : "failed";
                            row.reason=kind=="loadingFailed" ? Short(Get(entry,"blockedReason") ?? Get(entry,"errorText"),120) : null;
                        }
                        row.seq=++Cursor;
                    }
                };
            }
            await DevTools(core,"Network.enable","{\"maxPostDataSize\":0}");
        }

        public async Task AttachConsole(CoreWebView2 core) {
            core.GetDevToolsProtocolEventReceiver("Runtime.consoleAPICalled").DevToolsProtocolEventReceived +=
                (sender, args) => ObserveConsole(args.ParameterObjectAsJson, false);
            core.GetDevToolsProtocolEventReceiver("Runtime.exceptionThrown").DevToolsProtocolEventReceived +=
                (sender, args) => ObserveConsole(args.ParameterObjectAsJson, true);
            try {
                await DevTools(core, "Runtime.enable", "{}");
                consoleAvailable = true;
            } catch (Exception) { consoleAvailable = false; }
        }

        void ObserveConsole(string json, bool exception) {
            if (json.Length > 256000) return;
            Dictionary<string, object> entry;
            try { entry = Json.Deserialize<Dictionary<string, object>>(json); }
            catch (ArgumentException) { return; }
            if (entry == null) return;
            if (exception) {
                var details = ObjectAt(entry, "exceptionDetails");
                if (details == null) return;
                var value = ObjectAt(details, "exception");
                string text = value == null ? null : Get(value, "description");
                Add(console, new ConsoleEntry { seq=++Cursor, level = "error", text = Short(text ?? Get(details, "text")), source = SafeUrl(Get(details, "url")) });
                return;
            }
            string kind = Get(entry, "type");
            string level = kind == "error" || kind == "assert" ? "error" : kind == "warning" ? "warn" : kind == "debug" ? "debug" : "info";
            object values;
            var arguments = entry.TryGetValue("args", out values) ? values as System.Collections.IList : null;
            if (arguments == null) return;
            var textParts = arguments.Cast<object>().Take(12).OfType<Dictionary<string, object>>().Select(value => {
                object primitive;
                if (value.TryGetValue("value", out primitive)) return Short(Convert.ToString(primitive), 200);
                return Short(Get(value, "description") ?? Get(value, "unserializableValue") ?? Get(value, "type"), 200);
            });
            Add(console, new ConsoleEntry { seq=++Cursor, level = level, text = Short(String.Join(" ", textParts)) });
        }

        public object ConsoleMessages(string level, int limit, int after) {
            if (!consoleAvailable) throw new Exception("此网页未启用 Console 记录。");
            return console.Where(entry => entry.seq > after && (level == null || entry.level == level)).Reverse().Take(limit).ToArray();
        }

        public object NetworkResponses(bool errorsOnly, int limit, int after) {
            return network.Where(entry => entry.seq > after && (!errorsOnly || entry.status >= 400 || entry.state=="failed" || entry.state=="canceled")).OrderByDescending(entry=>entry.seq).Take(limit)
                .Select(entry=>new {entry.seq,entry.request_id,entry.method,entry.url,entry.status,entry.started_at,entry.duration_ms,entry.state,entry.reason}).ToArray();
        }
    }

    static async Task<T> Within<T>(Task<T> operation, int milliseconds) {
        if (await Task.WhenAny(operation, Task.Delay(milliseconds)) != operation) throw new Exception("浏览器诊断操作超时。");
        return await operation;
    }

    static Task<string> DevTools(CoreWebView2 core, string method, string parameters) {
        return Within(core.CallDevToolsProtocolMethodAsync(method, parameters), 5000);
    }

    const string ElementStateScript = @"
        const visible = element => element.getClientRects().length > 0 &&
            getComputedStyle(element).visibility === 'visible' &&
            (!element.checkVisibility || element.checkVisibility({opacityProperty:true, contentVisibilityAuto:true}));
        const disabled = element => element.matches(':disabled') || !!element.closest('[inert],[aria-disabled=true]');
        const textInput = element => element instanceof win.HTMLInputElement &&
            ['text','search','tel','url','email','number'].includes(element.type);
        const editable = element => !disabled(element) && !element.closest('[aria-readonly=true]') &&
            ((textInput(element) || element instanceof win.HTMLTextAreaElement) ? !element.readOnly :
                element.isContentEditable === true && !element.parentElement?.isContentEditable);
    ";

    const string InspectScript = @"(selector, limit, resolved, describe, root, win) => {" + ElementStateScript + @"
        let matches;
        try { matches = resolved || root.querySelectorAll(selector ?? 'h1,h2,h3,h4,h5,h6,button,a,input,select,textarea,label,img,[role],[tabindex],[contenteditable]'); }
        catch { return {invalid_selector:true}; }
        const elements = [];
        const size = {width: win.innerWidth, height: win.innerHeight};
        let truncated = false;
        for (let index = 0; index < Math.min(matches.length, 3000); index++) {
            const element = matches[index];
            const isVisible = visible(element);
            if (!resolved && selector === null && !isVisible) continue;
            if (elements.length >= limit) { truncated = true; break; }
            const rect = element.getBoundingClientRect();
            const style = getComputedStyle(element);
            const text = element.closest('input,textarea,select,[contenteditable],script,style') ? '' : Array.from(element.childNodes).slice(0, 12)
                .filter(node => node.nodeType === 3).map(node => node.textContent.slice(0, 160)).join(' ').trim().slice(0, 160);
            const tag = element.localName;
            const attr = name => (element.getAttribute(name) || '').slice(0, 100);
            const role = attr('role') || (tag === 'a' && element.hasAttribute('href') ? 'link' :
                /^h[1-6]$/.test(tag) ? 'heading' : tag === 'textarea' ? 'textbox' : /^(button|img)$/.test(tag) ? tag : '');
            elements.push(describe(element,{tag:tag.slice(0, 40), id:attr('id'), class_name:attr('class'), name:attr('name'),
                type:(element instanceof win.HTMLInputElement || element instanceof win.HTMLButtonElement) ? element.type : attr('type'),
                role, text, placeholder:attr('placeholder'),
                label:(element.getAttribute('aria-label') || element.getAttribute('alt') || '').slice(0, 160),
                visible:isVisible, disabled:disabled(element), editable:editable(element),
                read_only:element.readOnly === true || !!element.closest('[aria-readonly=true]'),
                in_viewport:isVisible && rect.right > 0 && rect.bottom > 0 && rect.left < size.width && rect.top < size.height,
                bounds:{x:Math.round(rect.x),y:Math.round(rect.y),width:Math.round(rect.width),height:Math.round(rect.height)},
                style:{display:style.display,visibility:style.visibility,position:style.position,color:style.color,background:style.backgroundColor,font_size:style.fontSize}}));
        }
        return {viewport:size, elements, match_count:matches.length, truncated:truncated || matches.length > 3000};
    }";

    const string ElementActionScript = @"(field, value, win) => {" + ElementStateScript + @"
        const fail = error => ({error});
        if (!editable(field)) return fail('目标不是可填写的文本字段。');
        const native = textInput(field) || field instanceof win.HTMLTextAreaElement;
        if (native) {
            const prototype = textInput(field) ? win.HTMLInputElement.prototype : win.HTMLTextAreaElement.prototype;
            const setter = Object.getOwnPropertyDescriptor(prototype, 'value').set;
            const sample = field.cloneNode(false);
            setter.call(sample, value);
            if (sample.value !== value || (field.maxLength >= 0 && value.length > field.maxLength))
                return fail('填写内容不符合字段类型或长度限制。');
            setter.call(field, value);
        } else {
            field.textContent = value;
        }
        field.dispatchEvent(new InputEvent('input', {bubbles:true, composed:true, inputType:'insertReplacementText'}));
        return {filled:true, value_confirmed:field.isConnected && (native ? field.value : field.textContent) === value};
    }";

    static readonly string Elements = LoadElements();
    static string LoadElements() {
        using (var reader = new System.IO.StreamReader(typeof(PanelWindow).Assembly.GetManifestResourceStream("panel_elements.js"))) return reader.ReadToEnd();
    }

    static async Task<Dictionary<string,object>> Element(Page page, string op, Dictionary<string,object> message) {
        string script = "(" + Elements + ")(" + Json.Serialize(message) + "," + Json.Serialize(op) + "," + InspectScript + "," + ElementActionScript + ")";
        var raw = await Within(page.Core.ExecuteScriptAsync(script), 5000);
        var result = Json.Deserialize<Dictionary<string,object>>(raw);
        if (result == null) throw new Exception("页面已变化，未确认结果；请先检查，不要直接重试。");
        if (result.ContainsKey("error")) throw new Exception(Get(result,"error"));
        return result;
    }

    static Task<string> Mouse(Page page, string type, Dictionary<string,object> point, bool down) {
        return DevTools(page.Core,"Input.dispatchMouseEvent",Json.Serialize(new {type, x=point["x"],y=point["y"],
            button=type == "mouseMoved" ? "none" : "left", buttons=down ? 1 : 0, clickCount=type == "mouseMoved" ? 0 : 1}));
    }

    static async Task<Dictionary<string,object>> Pointer(Page page, string op, Dictionary<string,object> message) {
        var nav = page.NavigationId;
        var url = page.Core.Source;
        var location = await Element(page,op,message);
        if (location.ContainsKey("matched")) return location;
        var probe = new Dictionary<string,object>(message);
        probe.Remove("selector"); probe["ref"] = location["ref"]; probe["probe"] = true;
        if (op == "drag") { probe.Remove("destination_selector"); probe["destination_ref"] = location["destination_ref"]; }
        bool stable = false;
        for (int attempt=0; attempt<8 && !stable; attempt++) {
            await Task.Delay(60);
            var next = await Element(page,op,probe);
            if (next.ContainsKey("matched")) return next;
            stable = Json.Serialize(next) == Json.Serialize(location); location = next;
        }
        if (!stable) throw new Exception("目标位置不稳定，未执行操作。");
        ConfirmDocument(page,nav,url);
        var start = (Dictionary<string,object>)location["start"];
        await Mouse(page,"mouseMoved",start,false);
        if (op == "hover") return new Dictionary<string,object>{{"hovered",true}};
        var latest = await Element(page,op,probe);
        if (Json.Serialize(latest) != Json.Serialize(location)) throw new Exception("悬停后目标已变化。");
        ConfirmDocument(page,nav,url);
        if (op == "drag" && true.Equals(location["html_drag"])) return await Element(page,"html_drag",probe);
        var end = start;
        await Mouse(page,"mousePressed",start,true);
        Exception moveError = null;
        try {
            if (op == "drag") {
                await Mouse(page,"mouseMoved",new Dictionary<string,object>{{"x",Convert.ToDouble(start["x"])+2},{"y",start["y"]}},true);
                var destination = await Element(page,"drag_end_point",probe);
                end = (Dictionary<string,object>)destination["end"];
            }
            if (op == "drag") for (int step=1; step<=8; step++) {
                var point = new Dictionary<string,object>();
                foreach (string axis in new[]{"x","y"}) point[axis] = Convert.ToDouble(start[axis]) + (Convert.ToDouble(end[axis])-Convert.ToDouble(start[axis]))*step/8;
                await Mouse(page,"mouseMoved",point,true);
            }
        } catch (Exception error) { moveError = error; }
        await Mouse(page,"mouseReleased",end,false);
        if (moveError != null) throw new Exception("拖动中断，请检查页面。",moveError);
        if (op == "set_checked") {
            var state = await Element(page,"checked",probe); state["changed"] = true; return state;
        }
        return new Dictionary<string,object>{{op == "drag" ? "dragged" : "clicked",true}};
    }

    static bool FillPageChanged(Page page) {
        return page.FillRef!=null && (page.Core==null || page.NavigationId!=page.FillNavigation || page.Core.Source!=page.FillUrl || page.Busy || !page.Loaded);
    }
    static object FillHandoffFailure(Page page,string reason) {
        return new {tab_id=page.Id,matched=false,needs_review=true,reason,field_ref=page.FillRef};
    }

    static async Task<object> RunElementAction(Page page, string op, Dictionary<string, object> message) {
        bool guarded=op=="click" && (message.ContainsKey("approval_id") || page!=null && page.ReviewRequired);
        var rejected=new {clicked=false,needs_review=true,reason="审批缺失、失效或页面状态已变化，请重新评审。"};
        if (guarded) {
            if (page==null || page.ClickApproval==null || page.ClickApproval!=Get(message,"approval_id")) return rejected;
            page.ClickApproval=null;
            string expected=page.ReviewExpected; page.ReviewExpected=null;
            if (page.Core==null || page.Busy || !page.Loaded || page.ReviewDeadline<DateTime.UtcNow || page.NavigationId!=page.ReviewNavigation || page.Core.Source!=page.ReviewUrl ||
                Get(message,"ref")!=page.ReviewTarget || Json.Serialize(message.ContainsKey("scope")?message["scope"]:new object[0])!=page.ReviewScope) return rejected;
            message["field_ref"]=page.ReviewField; message["expected"]=expected;
        }
        if (Get(message, "tab_id") == null || page == null || page.Core == null || !page.Loaded || page.Busy || !Web(page.Core.Source))
            throw new Exception("指定网页标签不存在或尚未加载完成。");
        var core = page.Core;
        string url = core.Source;
        ulong navigation = page.NavigationId;
        int cursor = page.Diagnostics.Cursor;
        var completed = new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
        EventHandler<CoreWebView2NavigationCompletedEventArgs> end = (sender, args) => {
            if (args.NavigationId != navigation && args.NavigationId == page.NavigationId) completed.TrySetResult(args.IsSuccess);
        };
        core.NavigationCompleted += end;
        try {
            Dictionary<string,object> guardedResult=null;
            if (guarded) {
                guardedResult=await Element(page,"reviewed_click",message);
                if (guardedResult.ContainsKey("rejected")) return rejected;
                page.ReviewRequired=false;
            }
            var result = guarded ? guardedResult : op == "press_key" ? await PressKey(page,message) :
                op == "fill" || op == "select_option" || op == "select_multiple" ? await Element(page,op,message) : await Pointer(page,op,message);
            result["diagnostic_after"] = cursor;
            if (op=="fill" && true.Equals(result["filled"])) {
                page.FillRef=Get(result,"field_ref");page.FillUrl=url;page.FillNavigation=navigation;
                page.FillScope=Json.Serialize(message.ContainsKey("scope")?message["scope"]:new object[0]);
            }
            await Task.WhenAny(completed.Task, Task.Delay(400));
            if (page.Busy && page.NavigationId != navigation)
                await Task.WhenAny(completed.Task, Task.Delay(10000));
            result["tab_id"] = page.Id;
            result["url"] = Web(core.Source) ? core.Source : null;
            result["navigated"] = page.NavigationId != navigation || core.Source != url;
            result["loaded"] = page.Loaded && !page.Busy;
            if (op=="fill" && page.FillRef!=null) {
                result["handoff"] = new {tab_id=page.Id,field_ref=page.FillRef,scope=Json.DeserializeObject(page.FillScope)};
                if (FillPageChanged(page)) { result["needs_review"]=true;result["reason"]="page_changed_since_fill"; }
            }
            return result;
        } finally {
            core.NavigationCompleted -= end;
        }
    }

    static readonly Dictionary<string,int> KeyCodes = new Dictionary<string,int>{
        {"Tab",9},{"Enter",13},{"Escape",27},{"Space",32},{"ArrowLeft",37},{"ArrowRight",39},{"ArrowUp",38},{"ArrowDown",40},
        {"Home",36},{"End",35},{"PageUp",33},{"PageDown",34},{"Backspace",8},{"Delete",46}};

    static async Task<Dictionary<string,object>> PressKey(Page page, Dictionary<string,object> message) {
        string code = Get(message,"key"); int vk = KeyCodes[code];
        ulong navigation = page.NavigationId; string url = page.Core.Source;
        await Element(page,"press_key",message);
        ConfirmDocument(page,navigation,url);
        int modifiers = message.ContainsKey("shift") && true.Equals(message["shift"]) ? 8 : 0;
        var args = new Dictionary<string,object>{{"type","rawKeyDown"},{"code",code},{"key",code == "Space" ? " " : code},
            {"windowsVirtualKeyCode",vk},{"modifiers",modifiers}};
        if (code == "Enter" || code == "Space") { args["type"]="keyDown"; args["text"]=code=="Enter" ? "\r" : " "; }
        await DevTools(page.Core,"Input.dispatchKeyEvent",Json.Serialize(args));
        args.Remove("text"); args["type"]="keyUp";
        await DevTools(page.Core,"Input.dispatchKeyEvent",Json.Serialize(args));
        return new Dictionary<string,object>{{"pressed",true},{"key",code}};
    }

    static async Task<object> RunDiagnostic(Page page, string op, Dictionary<string, object> message) {
        if (op == "wait_for") {
            if (page == null || page.Core == null) throw new Exception("网页标签不存在。");
            bool strict=message.ContainsKey("verify_fill") && true.Equals(message["verify_fill"]) ||
                page.FillRef!=null && message.ContainsKey("worker_handoff") && true.Equals(message["worker_handoff"]);
            bool handoff=Get(message,"condition")=="value_equals" && page.FillRef!=null && (strict || Get(message,"ref")==page.FillRef);
            if (handoff && FillPageChanged(page)) return FillHandoffFailure(page,"page_changed_since_fill");
            if (strict && (!handoff || Get(message,"ref")!=page.FillRef || Json.Serialize(message.ContainsKey("scope")?message["scope"]:new object[0])!=page.FillScope))
                return FillHandoffFailure(page,"use_original_fill_ref");
            int timeout = message.ContainsKey("timeout_ms") ? Convert.ToInt32(message["timeout_ms"]) : 5000;
            var clock = System.Diagnostics.Stopwatch.StartNew();
            do {
                if (handoff && FillPageChanged(page)) return FillHandoffFailure(page,"page_changed_since_fill");
                if (page.Loaded && !page.Busy && Web(page.Core.Source)) {
                    Dictionary<string,object> state;
                    try { state=await Element(page,op,message); }
                    catch (Exception) { if (!handoff) throw; return FillHandoffFailure(page,FillPageChanged(page)?"page_changed_since_fill":"field_unavailable_reinspect"); }
                    if (handoff && FillPageChanged(page)) return FillHandoffFailure(page,"page_changed_since_fill");
                    if (true.Equals(state["matched"])) return new {tab_id=page.Id,matched=true};
                }
                if (clock.ElapsedMilliseconds >= timeout) break;
                await Task.Delay(100);
            } while (true);
            return new {tab_id=page.Id,matched=false,timed_out=true};
        }
        if (page == null || page.Core == null || !page.Loaded || page.Busy || !Web(page.Core.Source))
            throw new Exception("没有可诊断的网页。请先打开网页或等待加载完成。");
        var core = page.Core;
        var navigation = page.NavigationId;
        string url = core.Source;
        object value;
        int limit = message.TryGetValue("limit", out value) && value is int ? (int)value : 20;
        if (op == "reload") {
            await WaitForNavigation(core, core.Reload);
            return await ReadWeb(page, null);
        }
        int after = message.ContainsKey("after") ? Convert.ToInt32(message["after"]) : 0;
        if (op == "console") return new { tab_id = page.Id, cursor=page.Diagnostics.Cursor, entries = page.Diagnostics.ConsoleMessages(Get(message, "level"), limit, after) };
        if (op == "network") {
            bool errors = message.TryGetValue("errors_only", out value) && true.Equals(value);
            return new { tab_id = page.Id, cursor=page.Diagnostics.Cursor, entries = page.Diagnostics.NetworkResponses(errors, limit, after) };
        }
        if (op == "screenshot") {
            var settings = new Dictionary<string,object>{{"format","jpeg"},{"quality",60},{"captureBeyondViewport",false},{"fromSurface",true}};
            if (message.ContainsKey("selector") || message.ContainsKey("ref")) {
                settings["clip"] = (await Element(page,"clip",message))["clip"]; settings["captureBeyondViewport"] = true;
            }
            var json = await DevTools(core, "Page.captureScreenshot", Json.Serialize(settings));
            var data = Get(Json.Deserialize<Dictionary<string, object>>(json), "data");
            if (String.IsNullOrEmpty(data) || data.Length > 819200) throw new Exception("截图未生成或超过 600 KiB。请缩小右栏视口后重试。");
            ConfirmDocument(page, navigation, url);
            return new { tab_id = page.Id, mime_type = "image/jpeg", data = data };
        }
        var result = await Element(page,op,message);
        ConfirmDocument(page, navigation, url);
        if (result == null) throw new Exception("未能读取此网页的元素。");
        if (result.ContainsKey("invalid_selector")) throw new Exception("CSS 选择器无效。");
        result["tab_id"] = page.Id;
        return result;
    }

    static void ConfirmDocument(Page page, ulong navigation, string url) {
        if (!page.Loaded || page.Busy || page.NavigationId != navigation || page.Core.Source != url)
            throw new Exception("诊断期间网页发生变化，请重试。");
    }
}
