import asyncio
import socket

import httpx
import pytest
import uvicorn

import test_dispatcher as legacy
import test_mcp_delegation as mcp
from backend.app.a2a_low import PATH
from backend.app.main import create_app
from backend.app.store import WorkbenchStore


@pytest.fixture
def app_factory(tmp_path, monkeypatch):
    store = WorkbenchStore(tmp_path / 'pilot.db')

    def build(port=8765, enabled=True):
        monkeypatch.setenv('WORKBENCH_A2A_LOW', '1' if enabled else '0')
        return create_app(store=store, token='test', static_dir=tmp_path,
                          mcp_base_url=f'http://127.0.0.1:{port}')

    yield build
    store.close()


@pytest.mark.parametrize('case,name', [
    (legacy.DispatcherTest, 'test_stopping_current_worker_can_resume_without_repeating_the_parent'),
    (legacy.DispatcherTest, 'test_json_parent_reviews_are_matched_to_parallel_result_receipts'),
    (legacy.DispatcherTest, 'test_parallel_subtasks_use_isolated_adapters_sessions_and_usage'),
    (legacy.DispatcherTest, 'test_worker_failure_returns_to_parent_without_automatic_retry'),
    (mcp.McpDispatcherTest, 'test_rejection_reworks_only_the_same_task_and_requires_new_approval'),
])
def test_existing_contract_over_a2a(app_factory, monkeypatch, case, name):
    app = app_factory()
    agent = app.state.service.a2a_low
    agent.transport = httpx.ASGITransport(app=app)
    observed = []
    original = legacy.Dispatcher.__init__

    def init(dispatcher, *args, **kwargs):
        original(dispatcher, *args, a2a_low=agent, **kwargs)

    @app.middleware('http')
    async def count(request, call_next):
        observed.append(request.url.path)
        return await call_next(request)

    monkeypatch.setattr(legacy.Dispatcher, '__init__', init)
    getattr(case(name), name)()
    assert observed and set(observed) == {PATH}
    assert not agent.pending


def test_real_loopback_send(app_factory):
    async def scenario():
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            app = app_factory(listener.getsockname()[1])
            server = uvicorn.Server(uvicorn.Config(app, log_level='error', lifespan='off'))
            serving = asyncio.create_task(server.serve(sockets=[listener]))
            try:
                async with asyncio.timeout(8):
                    while not server.started:
                        await asyncio.sleep(.01)
                    agent = app.state.service.a2a_low
                    async with httpx.AsyncClient(trust_env=False) as client:
                        assert (await client.post(agent.url, json={})).status_code == 401
                    async def execute(text):
                        return {'result': text, 'status': 'done'}
                    assert await agent.send('session', '你好', execute) == {'result': '你好', 'status': 'done'}
            finally:
                server.should_exit = True
                await serving
    asyncio.run(scenario())


def test_disabled_has_no_endpoint(app_factory):
    app = app_factory(enabled=False)
    assert app.state.service.a2a_low is None
    assert PATH not in {route.path for route in app.routes}


def test_ui_history_matches_direct_route(app_factory):
    async def scenario(enabled):
        app = app_factory(enabled=enabled)
        service = app.state.service
        transport = httpx.ASGITransport(app=app)
        if enabled:
            service.a2a_low.transport = transport
        sid = service.store.create_session(workspace='.', task='test', topology='two', high_order_mode='',
                                           level='L1', state='done')
        def record(slot, event):
            service.store.append_event(sid, slot, event.kind, event.payload)
        class Worker(legacy.DeltaAdapter):
            async def stream_turn(self, prompt, **kwargs):
                for phase in ('item.started', 'item.completed'):
                    yield legacy.StreamEvent('tool_call', {'tool': 'Read', 'callId': 'example', 'phase': phase})
                async for event in super().stream_turn(prompt, **kwargs):
                    yield event
        dispatcher = legacy.build(legacy.Topology.TWO, {'Top': [legacy.delegate(('T1', 'read')), legacy.respond('OK')]},
                                  [], on_event=record, a2a_low=service.a2a_low)
        dispatcher.adapters['Low'] = Worker(['ab'], [], 'Low')
        assert await dispatcher.run('test') == 'OK'
        async with httpx.AsyncClient(transport=transport, base_url='http://localhost',
                                     headers={'Authorization': 'Bearer test'}) as client:
            url = '/api/sessions/' + sid
            events = (await client.get(url)).json()['events']
            assert events == (await client.get(url)).json()['events']
        assert len({event['seq'] for event in events}) == len(events)
        low = [event for event in events if event['slot'] == 'Low']
        assert [e['payload']['text'] for e in low if e['kind'] == 'message' and e['payload'].get('delta')] == ['a', 'b']
        assert [e['payload']['phase'] for e in low if e['kind'] == 'tool_call'] == ['item.started', 'item.completed']
        return [(e['slot'], e['kind'], e['payload'].get('phase'), e['payload'].get('worker_id')) for e in events]
    assert asyncio.run(scenario(False)) == asyncio.run(scenario(True))
