import json
import os
from pathlib import Path
import sys
import socket
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock

import pytest

from backend.app.panel import PanelBridge, PanelSession, TASK_RUN, TASK_RESULT


def test_session_tasks_require_external_project_grant(tmp_path, monkeypatch):
    home, workspace = tmp_path/'home', tmp_path/'project'
    workspace.mkdir()
    grants = home/'.tri-agent-workbench'/'panel-task-grants.json'
    grants.parent.mkdir(parents=True)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    panel = PanelSession(Mock(), 'session', None, workspace, unified=True)
    other = PanelSession(Mock(), 'other', None, workspace, unified=True)
    with pytest.raises(ValueError):
        panel.call(TASK_RUN, {'task':'test'})
    grants.write_text(json.dumps({str(workspace):{'test':[sys.executable,'-c','print(123)']}}))
    with pytest.raises(ValueError):
        panel.call(TASK_RUN, {'task':'test','argv':['override']})
    ident = panel.call(TASK_RUN, {'task':'test'})['run_id']
    with pytest.raises(ValueError):
        other.call(TASK_RESULT, {'run_id':ident})
    for _ in range(100):
        result = panel.call(TASK_RESULT, {'run_id':ident})
        if result['status'] != 'running': break
        time.sleep(.05)
    assert (result['status'], result['exit_code'], result['tail'].strip()) == ('passed',0,'123')


def test_owned_preview_service(tmp_path,monkeypatch):
    workspace=tmp_path/'project'; workspace.mkdir()
    monkeypatch.setattr(Path,'home',classmethod(lambda cls: tmp_path))
    panel=PanelSession(Mock(),'session',None,workspace,unified=True)
    tool='workbench_preview_service'
    with pytest.raises(ValueError): panel.call(tool,{'action':'start'})
    with socket.socket() as listener:
        listener.bind(('127.0.0.1',0)); listener.listen(); port=listener.getsockname()[1]
        grants=tmp_path/'.tri-agent-workbench'/'panel-task-grants.json'; grants.parent.mkdir()
        grants.write_text(json.dumps({str(workspace):{'dev':[sys.executable,'-m','http.server',str(port),'--bind','127.0.0.1'], 'preview_url':f'http://127.0.0.1:{port}/'}}))
        with pytest.raises(ValueError,match='端口'): panel.call(tool,{'action':'start'})
    try:
        result=panel.call(tool,{'action':'start'}); ident=result['service_id']
        assert result['ready'],result
        assert panel.call(tool,{'action':'start'})['service_id']==ident
        assert panel.call(tool,{'action':'status','service_id':ident})['ready']
        with pytest.raises(ValueError): panel.call(tool,{'action':'stop','service_id':'other'})
        assert panel.call(tool,{'action':'stop','service_id':ident})['status']=='stopped'
    finally: panel.preview_service.close()


@pytest.mark.skipif(os.environ.get('PANEL_WEBVIEW_TEST') != '1', reason='requires interactive Windows WebView2')
def test_webview_review_interactions(tmp_path):
    session = uuid.uuid4().hex
    html = '''<!doctype html><meta charset=utf-8><form action="/done"><label>Search<input name=q></label><button>Go</button></form>
    <input id=box type=checkbox><input id=pw type=password><select><option>A</option><option>B</option></select>
    <div style="position:relative"><button id=under>Covered</button><i style="position:absolute;inset:0"></i></div>
    <div id=scroller style="width:50px;overflow:auto"><span id=wide style="display:block;width:100px">Content</span></div>
    <div id=source draggable=true>Source</div><div id=dest>Drop</div><output id=out>waiting</output>
    <button id=swap>Replace</button><script>swap.onclick=()=>swap.replaceWith(swap.cloneNode(true));
    dest.ondragover=e=>e.preventDefault();dest.ondrop=()=>out.textContent='dropped';
    source.onmouseenter=()=>{out.textContent='hovered';console.info('hover evidence');fetch('/evidence')};</script>'''
    html += '''<input id="duplicate"><input id="duplicate" hidden><input id="autoJump" oninput="setTimeout(()=>location.hash='unexpected',650)">
    <form id="reviewForm"><input id="city"><button id="send">Send</button></form><span id="submits">0</span>
    <script>reviewForm.onsubmit=e=>{e.preventDefault();submits.textContent=+submits.textContent+1};
    city.oninput=()=>{if(city.value==='redraw')send.replaceWith(send.cloneNode(true))};</script>
    <iframe id="frame" src="/frame"></iframe><iframe id="opaque" sandbox srcdoc="opaque"></iframe>
    <div id="closed"></div><div style="height:170vh"></div><div id="far">Far target</div>
    <script>closedHost=document.querySelector('#closed');closedHost.attachShadow({mode:'closed'});
    far.ondragover=e=>e.preventDefault();far.ondrop=()=>out.textContent='far drop';</script>'''
    frame_html = '''<div id="host"></div><script>const tree=host.attachShadow({mode:'open'});
    tree.innerHTML='<input id="field"><button>Next</button><select multiple><option>A</option><option>B</option><option disabled>C</option></select><output></output>';
    tree.querySelector('button').onfocus=()=>tree.querySelector('output').textContent='focused';
    tree.querySelector('button').onclick=()=>tree.querySelector('output').textContent='clicked';</script>'''
    html += '''<input type=file id=fixture><button id=ask onclick="out.textContent=confirm('Continue?')?'yes':'no'">Confirm</button>
    <button id=api onclick="fetch('/diagnose?secret=redacted',{cache:'no-store'}).then(r=>out.textContent=r.status).catch(()=>out.textContent='offline')">Fetch</button>
    <a id=popup href="/child" target="_blank">Child</a><a id=export download="fixture.txt" href="/export">Export</a>'''
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.end_headers()
            body = f'<script>window.chrome.webview.postMessage("{session}")</script>' if self.path == '/chat' else html
            self.wfile.write(('export body' if self.path=='/export' else frame_html if self.path == '/frame' else body).encode())
        def log_message(self,*args): pass
    server = ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    url = f'http://127.0.0.1:{server.server_port}/'
    bridge = PanelBridge(url+'chat', lambda *_:tmp_path)
    try:
        for _ in range(150):
            if bridge.ready: break
            time.sleep(.1)
        panel = PanelSession(bridge,session,None,tmp_path,unified=True)
        tab = panel.call('workbench_browser_open',{'url':url})['tab_id']
        def call(tool, **args): return panel.call('workbench_browser_'+tool, {'tab_id':tab, **args})
        city=call('inspect',selector='#city')['elements'][0]['ref']
        low=panel.for_turn(False)
        def approve(): return call('approve_click',selector='#send',field_ref=city,expected='北京时间')
        def execute(ticket): return low.call('workbench_browser_click',{'tab_id':tab,'ref':ticket['target_ref'],'approval_id':ticket['approval_id']})
        call('fill',ref=city,value='北京时间')
        with pytest.raises(ValueError): low.call('workbench_browser_approve_click',{'tab_id':tab,'selector':'#send','field_ref':city,'expected':'北京时间'})
        ticket=approve();call('fill',ref=city,value='北京时钟')
        assert execute(ticket)['needs_review'] and call('click',selector='#send')['needs_review']
        assert call('inspect',selector='#submits')['elements'][0]['text']=='0'
        call('fill',ref=city,value='北京时间');ticket=approve()
        call('fill',ref=city,value='redraw');call('fill',ref=city,value='北京时间')
        assert execute(ticket)['needs_review'] and call('inspect',selector='#submits')['elements'][0]['text']=='0'
        ticket=approve();assert execute(ticket)['reviewed'];assert execute(ticket)['needs_review']
        assert call('inspect',selector='#submits')['elements'][0]['text']=='1'
        original=call('emulate',action='status')['environment']
        for width in [390,1280]:
            environment=call('emulate',action='set',width=width,height=800,theme='dark',motion='reduce')['environment']
            assert (environment['width'],environment['height'],environment['theme'],environment['motion'])==(width,800,'dark','reduce')
        assert call('emulate',action='reset')['environment']==original
        assert call('inspect',selector='#under',view='layout')['blocked_by']['tag']=='i'
        layout=call('inspect',selector='#wide',view='layout')
        assert layout['clipped_by'][0]['element']['id']=='scroller' and layout['scroll_container']['id']=='scroller'
        ref = call('inspect',view='actions',selector='[name=q]')['elements'][0]['ref']
        assert call('fill',ref=ref,value='北京时间')['filled']
        assert call('wait_for',ref=ref,condition='value_equals',expected='北京时间')['matched']
        assert call('wait_for',selector='#missing',condition='visible',timeout_ms=0)['timed_out']
        with pytest.raises(ValueError): call('wait_for',selector='#pw',condition='value_equals',expected='')
        with pytest.raises(ValueError): call('click',selector='#under')
        assert call('set_checked',selector='#box',checked=True)['matched']
        assert not call('set_checked',selector='#box',checked=True)['changed']
        assert call('select_option',selector='select',value='B')['matched']
        hover = call('hover',selector='#source'); cursor = hover['diagnostic_after']
        assert call('wait_for',selector='output',condition='text_contains',expected='hovered')['matched']
        assert any('hover evidence' in item['text'] for item in call('console',after=cursor)['entries'])
        assert any('/evidence' in item['url'] for item in call('network',after=cursor)['entries'])
        assert call('drag',selector='#source',destination_selector='#dest',position='after')['dragged']
        assert call('wait_for',selector='output',condition='text_contains',expected='dropped')['matched']
        scope = [{'kind':'frame','selector':'#frame'},{'kind':'shadow','selector':'#host'}]
        def scoped(tool, **args): return call(tool,scope=scope,**args)
        nested = scoped('inspect',selector='#field')['elements'][0]['ref']
        assert scoped('fill',ref=nested,value='inner')['value_confirmed']
        with pytest.raises(ValueError): call('fill',ref=nested,value='wrong')
        for kind, host in [('frame','#opaque'),('shadow','#closed')]:
            with pytest.raises(ValueError): call('inspect',scope=[{'kind':kind,'selector':host}])
        assert scoped('press_key',ref=nested,key='Tab')['pressed']
        assert scoped('wait_for',selector='output',condition='text_contains',expected='focused')['matched']
        assert scoped('click',selector='button')['clicked']
        assert scoped('wait_for',selector='output',condition='text_contains',expected='clicked')['matched']
        assert scoped('select_multiple',selector='select',values=['A','B'])['matched']
        assert not scoped('select_multiple',selector='select',values=['B','A'])['changed']
        with pytest.raises(ValueError): scoped('select_multiple',selector='select',values=['C'])
        assert scoped('select_multiple',selector='select',values=[])['matched']
        assert call('drag',selector='#source',destination_selector='#far')['dragged']
        assert call('wait_for',selector='output',condition='text_contains',expected='far drop')['matched']
        assert call('screenshot',ref=ref)['data']
        assert call('wait_for',selector='#box',condition='checked',checked=True)['matched']
        assert call('wait_for',selector='#box',condition='count',count=1)['matched']
        assert scoped('wait_for',selector='select',condition='selected_values',values=[])['matched']
        fixtures=tmp_path/'panel-fixtures'; fixtures.mkdir(); (fixtures/'sample.txt').write_bytes(b'sample')
        assert call('upload',selector='#fixture',file='sample.txt')['selected']
        with pytest.raises(ValueError): call('upload',selector='#fixture',file='../sample.txt')
        call('arm',action='confirm_accept');call('click',selector='#ask');assert call('outcome')['accepted']
        for mode in ['slow','offline','503']:
            call('fault',mode=mode,path='/diagnose'); action=call('click',selector='#api')
            def requests(): return [row for row in call('network',after=action['diagnostic_after'])['entries'] if row['url'].endswith('/diagnose')]
            if mode=='slow': assert requests()[0]['state']=='pending'
            assert call('wait_for',condition='text_contains',selector='output',expected={'slow':'200','503':'503','offline':'offline'}[mode])['matched']
            row=requests()[0]; assert row['request_id'] and row['duration_ms']>=0
            if mode=='offline': assert row['state']=='failed'
            if mode=='503': assert row['status']==503
        call('fault',mode='reset')
        evidence=call('evidence',assertion={'condition':'text_contains','expected':'503','selector':'output'},after=action['diagnostic_after'],screenshot=True)
        assert evidence['result']['matched'] and evidence['network_errors']
        call('arm',action='download'); call('click',selector='#export')
        for _ in range(40):
            outcome=call('outcome')
            if outcome.get('state')=='completed': break
            time.sleep(.1)
        import hashlib
        assert outcome.get('sha256')==hashlib.sha256(b'export body').hexdigest(),outcome
        old = call('inspect',selector='#swap')['elements'][0]['ref']
        call('click',ref=old)
        with pytest.raises(ValueError): call('inspect',ref=old)
        assert call('click',selector='form[action="/done"] button')['navigated']
        with pytest.raises(ValueError): call('inspect',ref=ref)
        assert len(panel.call('workbench_browser_tabs', {})) == 1
        call('history',direction='back'); call('history',direction='forward'); call('history',direction='back')
        call('arm',action='popup');call('click',selector='#popup')
        for _ in range(40):
            outcome=call('outcome')
            if outcome.get('loaded'): break
            time.sleep(.1)
        assert outcome['tab_id']!=tab
        saved=panel.call('workbench_browser_evidence_read',{'evidence_id':evidence['evidence_id']})
        assert saved['image']['data'] and saved['result']['matched']
        filled=call('fill',selector='#duplicate:not([hidden])',value='北京时间')
        assert filled['field_ref']==filled['handoff']['field_ref']
        verify={'ref':filled['field_ref'],'scope':filled['handoff']['scope'],'condition':'value_equals','expected':'北京时间','verify_fill':True}
        assert call('wait_for',**verify)['matched']
        mistaken=low.call('workbench_browser_wait_for',{'tab_id':tab,'selector':'#duplicate','condition':'value_equals','expected':'北京时间'})
        assert mistaken['reason']=='use_original_fill_ref' and mistaken['field_ref']==filled['field_ref']
        with pytest.raises(ValueError): call('wait_for',selector='#duplicate',verify_fill=True,condition='value_equals',expected='北京时间')
        jump=call('fill',selector='#autoJump',value='北京时间')
        assert call('wait_for',condition='url_equals',expected=url+'#unexpected')['matched']
        stopped=call('wait_for',**{**verify,'ref':jump['field_ref']})
        assert stopped['needs_review'] and not stopped['matched'] and stopped['reason']=='page_changed_since_fill'
        refused=call('approve_click',selector='#send',field_ref=jump['field_ref'],expected='北京时间')
        assert refused['needs_review'] and 'approval_id' not in refused
    finally:
        bridge.stop(); server.shutdown(); server.server_close()
