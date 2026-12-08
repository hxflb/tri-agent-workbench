using System;
using System.Collections.Generic;
using System.IO;
using System.Security.Cryptography;
using System.Threading.Tasks;
using Microsoft.Web.WebView2.Core;

partial class PanelWindow {
    static bool LocalPreview(string url) {
        Uri uri;
        return Web(url) && Uri.TryCreate(url,UriKind.Absolute,out uri) && (uri.Host=="localhost" || uri.Host=="127.0.0.1" || uri.Host=="[::1]");
    }
    static bool Consume(Page page,string action) {
        if (page.Armed!=action || DateTime.UtcNow>page.ArmedUntil) return false;
        page.Armed=null; return true;
    }
    static void HandleDownload(Page page,CoreWebView2DownloadStartingEventArgs args) {
        var download=args.DownloadOperation;
        string source=page.Core.Source;
        Uri uri;
        if (!LocalPreview(source) || !Consume(page,"download") || !Uri.TryCreate(download.Uri.StartsWith("blob:") ? download.Uri.Substring(5) : download.Uri,UriKind.Absolute,out uri) ||
            uri.GetLeftPart(UriPartial.Authority)!=new Uri(source).GetLeftPart(UriPartial.Authority) || download.TotalBytesToReceive>8388608) { args.Cancel=true; return; }
        string target=Path.Combine(Path.GetTempPath(),"panel-export-"+Guid.NewGuid().ToString("N")+".tmp");
        args.ResultFilePath=target; args.Handled=true;
        page.Outcome=new {kind="download",state="receiving"};
        download.BytesReceivedChanged+=(sender,evt)=>{if (download.BytesReceived>8388608) download.Cancel();};
        download.StateChanged+=(sender,evt)=>{
            if (download.State==CoreWebView2DownloadState.InProgress) return;
            try {
                if (download.State!=CoreWebView2DownloadState.Completed) throw new IOException();
                using (var stream=File.OpenRead(target)) using (var hash=SHA256.Create()) {
                    if (stream.Length>8388608) throw new IOException();
                    page.Outcome=new {kind="download",state="completed",bytes=stream.Length,sha256=BitConverter.ToString(hash.ComputeHash(stream)).Replace("-","").ToLowerInvariant()};
                }
            } catch (IOException) { page.Outcome=new {kind="download",state="failed"}; }
            finally { try { File.Delete(target); } catch (IOException) {} }
        };
    }
    static void AttachReviewEvents(Page page) {
        var core=page.Core;
        core.ScriptDialogOpening+=(sender,args)=>{
            if (args.Kind!=CoreWebView2ScriptDialogKind.Confirm || args.Uri!=core.Source) return;
            bool accept=Consume(page,"confirm_accept");
            if (!accept && !Consume(page,"confirm_dismiss")) return;
            if (accept) args.Accept();
            page.Outcome=new {kind="confirm",accepted=accept};
        };
        core.GetDevToolsProtocolEventReceiver("Fetch.requestPaused").DevToolsProtocolEventReceived+=async (sender,args)=>{
            string requestId=null;
            try {
                var entry=Json.Deserialize<Dictionary<string,object>>(args.ParameterObjectAsJson);
                requestId=Get(entry,"requestId"); var request=(Dictionary<string,object>)entry["request"];
                Uri uri; string mode=page.FaultMode;
                if (mode!=null && LocalPreview(core.Source) && Uri.TryCreate(Get(request,"url"),UriKind.Absolute,out uri) &&
                    uri.GetLeftPart(UriPartial.Authority)==page.FaultOrigin && new Uri(core.Source).GetLeftPart(UriPartial.Authority)==page.FaultOrigin && uri.AbsolutePath==page.FaultPath && Get(request,"method")=="GET") {
                    if (mode=="slow") await Task.Delay(1000);
                    if (mode=="503") { await DevTools(core,"Fetch.fulfillRequest",Json.Serialize(new {requestId,responseCode=503,body=""})); return; }
                    if (mode=="offline") { await DevTools(core,"Fetch.failRequest",Json.Serialize(new {requestId,errorReason="InternetDisconnected"})); return; }
                }
                await DevTools(core,"Fetch.continueRequest",Json.Serialize(new {requestId}));
                return;
            } catch (Exception) { }
            if (requestId!=null) { try { await DevTools(core,"Fetch.continueRequest",Json.Serialize(new {requestId})); } catch (Exception) {} }
        };
    }
    static async Task<object> ReviewOperation(Page page,string op,Dictionary<string,object> message) {
        if (op=="approve_click" && page!=null && page.FillRef==Get(message,"field_ref") && FillPageChanged(page))
            return FillHandoffFailure(page,"page_changed_since_fill");
        if (page==null || !page.Loaded || page.Busy || !Web(page.Core.Source)) throw new Exception("需要已加载的现有标签。");
        var core=page.Core; string url=core.Source; ulong nav=page.NavigationId;
        if (op=="approve_click") {
            page.ReviewRequired=true; page.ClickApproval=null; page.ReviewExpected=null;
            var snapshot=await Element(page,op,message);
            ConfirmDocument(page,nav,url);
            page.ReviewTarget=Get(snapshot,"ref"); page.ReviewField=Get(message,"field_ref");
            page.ReviewExpected=Get(message,"expected"); page.ReviewScope=Json.Serialize(message.ContainsKey("scope") ? message["scope"] : new object[0]);
            page.ReviewUrl=url; page.ReviewNavigation=nav; page.ReviewDeadline=DateTime.UtcNow.AddMinutes(5);
            page.ClickApproval=Guid.NewGuid().ToString("N");
            return new {tab_id=page.Id,approval_id=page.ClickApproval, target_ref=page.ReviewTarget};
        }
        if (op=="emulate") {
            string action=Get(message,"action");
            if (action=="reset") {
                await DevTools(core,"Emulation.clearDeviceMetricsOverride","{}");
                await DevTools(core,"Emulation.setEmulatedMedia","{\"features\":[]}");
                page.EmulatedTheme=page.EmulatedMotion=null;
            } else if (action=="set") {
                if (message.ContainsKey("width")) await DevTools(core,"Emulation.setDeviceMetricsOverride",Json.Serialize(new {
                    width=message["width"],height=message["height"],deviceScaleFactor=1,mobile=false}));
                string theme=Get(message,"theme") ?? page.EmulatedTheme, motion=Get(message,"motion") ?? page.EmulatedMotion;
                var features=new List<object>();
                if (theme!=null) features.Add(new {name="prefers-color-scheme",value=theme});
                if (motion!=null) features.Add(new {name="prefers-reduced-motion",value=motion});
                await DevTools(core,"Emulation.setEmulatedMedia",Json.Serialize(new {features}));
                page.EmulatedTheme=theme;page.EmulatedMotion=motion;
            }
            if (action!="status") await DevTools(core,"Runtime.evaluate",Json.Serialize(new {expression="new Promise(resolve=>{requestAnimationFrame(()=>requestAnimationFrame(()=>resolve(true)));setTimeout(()=>resolve(true),180)})",awaitPromise=true,returnByValue=true}));
            var actual=Json.DeserializeObject(await core.ExecuteScriptAsync("({width:innerWidth,height:innerHeight,theme:matchMedia('(prefers-color-scheme: dark)').matches?'dark':'light',motion:matchMedia('(prefers-reduced-motion: reduce)').matches?'reduce':'no-preference',horizontal_overflow:document.documentElement.scrollWidth>document.documentElement.clientWidth})"));
            ConfirmDocument(page,nav,url);return new {tab_id=page.Id,environment=actual};
        }
        if (op=="history") {
            bool back=Get(message,"direction")=="back";
            if (back ? !core.CanGoBack : !core.CanGoForward) throw new Exception("无可用历史记录。");
            await WaitForNavigation(core,()=>{if(back) core.GoBack(); else core.GoForward();}); return await ReadWeb(page,null);
        }
        if (op=="arm") {
            var action=Get(message,"action"); if (action=="download" && !LocalPreview(url)) throw new Exception("仅允许本地导出。");
            page.Armed=action; page.ArmedUntil=DateTime.UtcNow.AddSeconds(30); page.Outcome=new {kind=action,state="armed"}; return page.Outcome;
        }
        if (op=="outcome") {
            if (page.Armed!=null && DateTime.UtcNow>page.ArmedUntil) {page.Outcome=new {kind=page.Armed,state="expired"};page.Armed=null;}
            return page.Outcome ?? new {state="none"};
        }
        if (op=="fault") {
            if (!LocalPreview(url)) throw new Exception("仅允许回环本地预览。");
            string mode=Get(message,"mode"); page.FaultMode=null;
            await DevTools(core,"Fetch.disable","{}");
            if (mode!="reset") {
                page.FaultOrigin=new Uri(url).GetLeftPart(UriPartial.Authority);page.FaultPath=Get(message,"path");
                await DevTools(core,"Fetch.enable",Json.Serialize(new {patterns=new[]{new {urlPattern=page.FaultOrigin+page.FaultPath+"*"}}}));
                ConfirmDocument(page,nav,url); page.FaultMode=mode;
            }
            return new {tab_id=page.Id,mode};
        }
        if (op=="upload") {
            if (!LocalPreview(url)) throw new Exception("仅允许本地预览上传测试文件。");
            var file=Get(message,"file"); var data=File.ReadAllBytes(file);
            return await Element(page,"upload",new Dictionary<string,object>{{"origin",new Uri(url).GetLeftPart(UriPartial.Authority)},{"selector",Get(message,"selector")},{"name",Path.GetFileName(file)},{"base64",Convert.ToBase64String(data)}});
        }
        int after=Convert.ToInt32(message["after"]);
        var assertion=(Dictionary<string,object>)message["assertion"];
        var result=await Element(page,"wait_for",assertion);
        var record=new Dictionary<string,object>{{"tab_id",page.Id},{"captured_at",DateTime.UtcNow.ToString("o")},{"url",new Uri(url).GetLeftPart(UriPartial.Path)},
            {"viewport",Json.DeserializeObject(await core.ExecuteScriptAsync("({width:innerWidth,height:innerHeight})"))},{"condition",Get(assertion,"condition")},{"result",result},
            {"console_errors",page.Diagnostics.ConsoleMessages("error",20,after)},{"network_errors",page.Diagnostics.NetworkResponses(true,20,after)},{"after",after},{"cursor",page.Diagnostics.Cursor}};
        foreach (string field in new[]{"scope","ref","selector","checked","count"}) if (assertion.ContainsKey(field)) record[field]=assertion[field];
        if (message.ContainsKey("screenshot") && true.Equals(message["screenshot"])) record["image"]=await RunDiagnostic(page,"screenshot",message);
        ConfirmDocument(page,nav,url); return record;
    }
}
