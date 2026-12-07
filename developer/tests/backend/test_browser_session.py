import json
from unittest.mock import Mock, patch

import pytest

from backend.app.adapters.codex_cli import CodexAdapter, _tool_event
from backend.app.browser_session import BrowserSession, NAVIGATE, READ, origin


@pytest.mark.parametrize('url', ['file:///x', 'http://example.com', 'https://example.org@other.test',
                                'https://example.org:81', 'https://example.org\\@other.test'])
def test_invalid_site(url):
    with pytest.raises(ValueError):
        origin(url)


def test_scope_checks_before_launch():
    browser = BrowserSession('https://EXAMPLE.org/path')
    with patch.object(browser, '_start') as start:
        for name, args in [(READ, {}), (NAVIGATE, {'url':'https://sub.example.org'}),
                           ('browser_evaluate', {}), (READ, {'function':'anything'})]:
            with pytest.raises(ValueError):
                browser.call(name, args)
        start.assert_not_called()


def test_read_existing_window_and_refuse_cross_origin_result():
    browser = BrowserSession('https://example.org')
    browser.proc = Mock()
    evidence = {'url':'https://example.org/', 'title':'Test', 'text':'Known page'}
    replies = ['### Result\n' + json.dumps(json.dumps(evidence)), '### Result\nnull']
    with patch.object(browser, '_tool', side_effect=replies) as call, patch.object(browser, '_start') as start:
        assert browser.call(READ, {}) == evidence
        assert call.call_args.args[0] == 'browser_evaluate'
        with pytest.raises(ValueError, match='重定向'):
            browser.call(READ, {})
        assert browser.proc is None
        start.assert_not_called()


def test_tools_opt_in_and_evidence_output():
    adapter = CodexAdapter()
    def params(context):
        return adapter._thread_params(context, None, 'on-request', None, None, '.')
    assert 'dynamicTools' not in params({})
    assert [item['name'] for item in params({'browser':BrowserSession('https://example.org')})['dynamicTools']] == [NAVIGATE, READ]
    event = _tool_event({'type':'dynamicToolCall', 'tool':READ, 'success':False,
                         'contentItems':[{'type':'inputText','text':'未读取页面'}]}, 'item.completed')
    assert event.payload['status'] == 'failed' and event.payload['output'] == '未读取页面'
