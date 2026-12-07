from email.message import Message
from io import BytesIO
from unittest.mock import MagicMock, Mock, patch

import pytest

from backend.app.browser_fetch import MAX_BYTES, MAX_CHARS, fetch_public
from backend.app.panel import validate_web_url


def _response(body, status=200, **headers):
    response = MagicMock(status=status)
    response.__enter__.return_value = response
    response.headers = Message()
    for name, value in headers.items():
        response.headers[name.replace('_', '-')] = value
    response.getheader.side_effect = response.headers.get
    response.read1 = Mock(side_effect=BytesIO(body).read1)
    return response


@pytest.mark.parametrize('headers', [{}, {'Content_Type': 'text/plain'}, {'Content_Type': 'application/json'}])
def test_fetch_json_with_or_without_content_type(headers):
    body = '{"list":["热搜"]}'
    response = _response(body.encode(), **headers)
    url = 'https://example.com/main/hotword'
    with patch('backend.app.browser_fetch._connect'), patch('http.client.HTTPConnection') as client:
        client.return_value.getresponse.return_value = response
        assert fetch_public(url, validate_web_url) == {'url': url, 'status': 200,
            'content_type': 'application/json', 'text': body, 'truncated': False}
        assert client.return_value.request.call_args.args == ('GET', '/main/hotword')
        assert 'Cookie' not in client.return_value.request.call_args.kwargs['headers']


def test_fetch_limits_text_and_does_not_read_pdf():
    text = _response(b'a' * (MAX_BYTES + 20), status=503, Content_Type='text/plain')
    pdf = _response(b'%PDF-1.7', Content_Type='application/pdf')
    with patch('backend.app.browser_fetch._connect'), patch('http.client.HTTPConnection') as client:
        client.return_value.getresponse.side_effect = [text, pdf]
        result = fetch_public('https://example.com/', validate_web_url)
        assert result['status'] == 503 and result['truncated'] and len(result['text']) == MAX_CHARS
        assert sum(call.args[0] for call in text.read1.call_args_list) == MAX_BYTES + 1
        assert fetch_public('https://example.com/book.pdf', validate_web_url)['text'] is None
        pdf.read1.assert_not_called()


@pytest.mark.parametrize('address', ['127.0.0.1', '10.0.0.1', '169.254.169.254', '::1', '::ffff:127.0.0.1'])
def test_fetch_blocks_nonpublic_redirect_before_connecting(address):
    response = _response(b'', status=302, Location='http://internal.example/')
    with patch('socket.getaddrinfo', side_effect=[[(2, 1, 6, '', ('8.8.8.8', 80))],
                                                  [(2, 1, 6, '', (address, 80))]]), \
            patch('socket.socket') as connect, patch('http.client.HTTPConnection') as client:
        client.return_value.getresponse.return_value = response
        with pytest.raises(ValueError, match='公开网络'):
            fetch_public('http://example.com/', validate_web_url)
        assert connect.call_count == 1
