"""One stdio MCP server for every panel client; capability is scoped to one turn."""
import hmac
import json
import os
import secrets
import sys
import subprocess
import tempfile
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def tool_result(name, value):
    from .panel import SCREENSHOT

    if name=='workbench_browser_evidence_read' and value.get('image'):
        image=value['image']
        return {'content':[{'type':'text','text':json.dumps({key:entry for key,entry in value.items() if key!='image'},ensure_ascii=False)},
                           {'type':'image','mimeType':image['mime_type'],'data':image['data']}]}

    if name == SCREENSHOT:
        return {'content':[
            {'type':'text', 'text':json.dumps({'tab_id':value['tab_id'], 'mime_type':value['mime_type']})},
            {'type':'image', 'mimeType':value['mime_type'], 'data':value['data']},
        ]}
    return {'content':[{'type':'text','text':json.dumps(value,ensure_ascii=False)}]}


class PanelLease:
    def __init__(self, panel):
        token = secrets.token_urlsafe(32)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args): pass

            def do_POST(self):
                if not hmac.compare_digest(self.headers.get('Authorization',''), 'Bearer '+token):
                    self.send_error(403);return
                try:
                    size = int(self.headers.get('Content-Length','0'))
                    if not 0 < size <= 32000:raise ValueError('参数太大。')
                    msg = json.loads(self.rfile.read(size));method = msg['method']
                    if method == 'tools/list':
                        result = {'tools':[{k:v for k,v in tool.items() if k!='type'} for tool in panel.tools]}
                    else:
                        params = msg['params'];name = params['name']
                        result = tool_result(name, panel.call(name,params.get('arguments', {})))
                except (ValueError,OSError,KeyError,TypeError) as error:
                    result = {'isError':True,'content':[{'type':'text','text':str(error)}]}
                data=json.dumps(result).encode();self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)

        self.server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
        self.temp = tempfile.TemporaryDirectory(prefix='workbench-panel-mcp-')
        self.path = Path(self.temp.name)/'mcp.json'
        args = ['--panel-mcp'] if getattr(sys, 'frozen', False) else [str(Path(__file__).resolve())]
        spec = self.spec = {'command':sys.executable,'args':args, 'env':{
            'PANEL_PORT':str(self.server.server_port), 'PANEL_CAPABILITY':token}}
        self.path.write_text(json.dumps({'mcpServers':{'panel':spec}}),encoding='utf-8')
        self.dsh_patch = self.path.with_name('panel.yml')
        self.dsh_patch.write_text(json.dumps([{'insert':[{'id':'workbench-panel','name':'@deepseek-ai/dsh-mcp-client',
            'config':{'serverName':'panel','transport':'stdio',**spec}}]}]),encoding='utf-8')
        threading.Thread(target=self.server.serve_forever,daemon=True).start()

    def close(self):
        self.server.shutdown();self.server.server_close();self.temp.cleanup()

    def codex_args(self):
        spec = self.spec
        settings = {'command':spec['command'],'args':spec['args'],'env_vars':list(spec['env']),
                    'default_tools_approval_mode':'approve'}
        return [part for key,value in settings.items() for part in ('-c','mcp_servers.panel.'+key+'='+json.dumps(value))]


class StdioPanelClient:
    def __init__(self, lease):
        spec = lease.spec
        self.proc = subprocess.Popen([spec['command'],*spec['args']],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            env={**{key:value for key,value in os.environ.items() if key.upper() in ('SYSTEMROOT','WINDIR','TEMP','TMP','PATH')},**spec['env']},
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.sequence = 0
        try:
            self.request('initialize',{'protocolVersion':'2025-03-26','capabilities':{},'clientInfo':{'name':'workbench','version':'1'}})
            self.proc.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n'); self.proc.stdin.flush()
            self.tools = self.request('tools/list',{})['tools']
        except Exception:
            self.close();raise

    def request(self,method,params):
        self.sequence += 1
        timer = threading.Timer(55,self.proc.kill);timer.daemon=True;timer.start()
        try:
            self.proc.stdin.write(json.dumps(dict(jsonrpc='2.0',id=self.sequence,method=method,params=params)).encode()+b'\n');self.proc.stdin.flush()
            reply=json.loads(self.proc.stdout.readline())
            if reply.get('id')!=self.sequence or 'result' not in reply:raise ValueError('项目 MCP 没有返回有效结果。')
            return reply['result']
        finally:
            timer.cancel();timer.join()

    def call(self,name,args):
        result=self.request('tools/call',{'name':name,'arguments':args})
        text=result['content'][0]['text']
        if result.get('isError'):raise ValueError(text)
        return json.loads(text)

    def close(self):
        try:self.proc.stdin.close();self.proc.wait(timeout=3)
        except (OSError,subprocess.TimeoutExpired):self.proc.kill();self.proc.wait()
        finally:self.proc.stdout.close()


def main():
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for line in sys.stdin.buffer:
        message=json.loads(line)
        if 'id' not in message:continue
        method=message.get('method')
        try:
            if method=='initialize':result={'protocolVersion':message['params']['protocolVersion'],'capabilities':{'tools':{}},'serverInfo':{'name':'panel','version':'1'}}
            elif method=='ping':result={}
            elif method in ('tools/list','tools/call'):
                req=urllib.request.Request('http://127.0.0.1:'+os.environ['PANEL_PORT']+'/',data=line,headers={'Authorization':'Bearer '+os.environ['PANEL_CAPABILITY']})
                with opener.open(req,timeout=50) as response:result=json.load(response)
            else:raise ValueError('Unknown method')
            reply={'result':result}
        except Exception as error:reply={'error':{'code':-32603,'message':str(error)}}
        print(json.dumps(dict(reply,jsonrpc='2.0',id=message['id'])),flush=True)


if __name__=='__main__':main()
