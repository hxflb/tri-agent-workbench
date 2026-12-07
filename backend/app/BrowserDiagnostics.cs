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

        sealed class ConsoleEntry {
            public string level { get; set; }
            public string text { get; set; }
            public string source { get; set; }
        }

        sealed class NetworkEntry {
            public string method { get; set; }
            public string url { get; set; }
            public int status { get; set; }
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

        public void AttachNetwork(CoreWebView2 core) {
            core.WebResourceResponseReceived += (sender, args) => {
                string url = SafeUrl(args.Request.Uri);
                if (url != null)
                    Add(network, new NetworkEntry { url = url, method = Short(args.Request.Method, 24), status = args.Response.StatusCode });
            };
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
                Add(console, new ConsoleEntry { level = "error", text = Short(text ?? Get(details, "text")), source = SafeUrl(Get(details, "url")) });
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
            Add(console, new ConsoleEntry { level = level, text = Short(String.Join(" ", textParts)) });
        }

        public object ConsoleMessages(string level, int limit) {
            if (!consoleAvailable) throw new Exception("此网页未启用 Console 记录。");
            return console.Where(entry => level == null || entry.level == level).Reverse().Take(limit).ToArray();
        }

        public object NetworkResponses(bool errorsOnly, int limit) {
            return network.Where(entry => !errorsOnly || entry.status >= 400 && entry.status <= 599).Reverse().Take(limit).ToArray();
        }
    }

    static async Task<T> Within<T>(Task<T> operation, int milliseconds) {
        if (await Task.WhenAny(operation, Task.Delay(milliseconds)) != operation) throw new Exception("浏览器诊断操作超时。");
        return await operation;
    }

    static Task<string> DevTools(CoreWebView2 core, string method, string parameters) {
        return Within(core.CallDevToolsProtocolMethodAsync(method, parameters), 5000);
    }

    const string InspectScript = @"(selector, limit) => {
        let matches;
        try { matches = selector === null ? document.querySelectorAll('h1,h2,h3,h4,h5,h6,button,a,input,select,textarea,label,img,[role],[tabindex]') : document.querySelectorAll(selector); }
        catch (_) { return {invalid_selector: true}; }
        const elements = [];
        const size = {width: innerWidth, height: innerHeight};
        let truncated = false;
        for (let index = 0; index < Math.min(matches.length, 3000); index++) {
            const element = matches[index];
            const rect = element.getBoundingClientRect();
            const style = getComputedStyle(element);
            if (!rect.width || !rect.height || style.display === 'none' || style.visibility !== 'visible' || style.opacity === '0') continue;
            if (elements.length >= limit) { truncated = true; break; }
            const text = element.closest('input,textarea,select,[contenteditable]') ? '' : Array.from(element.childNodes).slice(0, 12)
                .filter(node => node.nodeType === 3).map(node => node.textContent.slice(0, 160)).join(' ').trim().slice(0, 160);
            const tag = element.localName;
            const role = element.getAttribute('role') || (tag === 'a' && element.hasAttribute('href') ? 'link' :
                /^h[1-6]$/.test(tag) ? 'heading' : tag === 'textarea' ? 'textbox' : /^(button|img)$/.test(tag) ? tag : '');
            elements.push({tag:tag.slice(0, 40), id:element.id.slice(0, 100), role:role.slice(0, 80), text,
                label:(element.getAttribute('aria-label') || element.getAttribute('alt') || '').slice(0, 160),
                disabled:element.matches(':disabled,[aria-disabled=true]'),
                in_viewport:rect.right > 0 && rect.bottom > 0 && rect.left < size.width && rect.top < size.height,
                bounds:{x:Math.round(rect.x),y:Math.round(rect.y),width:Math.round(rect.width),height:Math.round(rect.height)},
                style:{display:style.display,visibility:style.visibility,position:style.position,color:style.color,background:style.backgroundColor,font_size:style.fontSize}});
        }
        return {viewport:size, elements, truncated:truncated || matches.length > 3000};
    }";

    static async Task<object> RunDiagnostic(Page page, string op, Dictionary<string, object> message) {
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
        if (op == "console") return new { tab_id = page.Id, entries = page.Diagnostics.ConsoleMessages(Get(message, "level"), limit) };
        if (op == "network") {
            bool errors = message.TryGetValue("errors_only", out value) && true.Equals(value);
            return new { tab_id = page.Id, entries = page.Diagnostics.NetworkResponses(errors, limit) };
        }
        if (op == "screenshot") {
            var json = await DevTools(core, "Page.captureScreenshot", "{\"format\":\"jpeg\",\"quality\":60,\"captureBeyondViewport\":false,\"fromSurface\":true}");
            var data = Get(Json.Deserialize<Dictionary<string, object>>(json), "data");
            if (String.IsNullOrEmpty(data) || data.Length > 819200) throw new Exception("截图未生成或超过 600 KiB。请缩小右栏视口后重试。");
            ConfirmDocument(page, navigation, url);
            return new { tab_id = page.Id, mime_type = "image/jpeg", data = data };
        }
        string script = "(" + InspectScript + ")(" + Json.Serialize(Get(message, "selector")) + "," + limit + ")";
        var raw = await Within(core.ExecuteScriptAsync(script), 5000);
        ConfirmDocument(page, navigation, url);
        var result = Json.Deserialize<Dictionary<string, object>>(raw);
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
