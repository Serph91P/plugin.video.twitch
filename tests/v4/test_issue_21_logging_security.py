"""Fork #21: test the v4 HTTP log boundary with synthetic credentials."""
import io
from email.message import Message
from urllib import error, parse, request

import pytest
import xbmc

from resources.lib.twitch import http


def fail_request(monkeypatch, address, headers=None):
    start = len(xbmc.LOG)

    def fail(req, **kwargs):
        if headers:
            assert req.get_header('Authorization') == headers['Authorization']
        raise error.HTTPError(req.full_url, 403, 'fixture', Message(), io.BytesIO(b''))

    monkeypatch.setattr(request, 'urlopen', fail)
    with pytest.raises(http.HTTPError) as failure:
        http.request(address, headers=headers)
    assert failure.value.status == 403
    logs = '\n'.join(message for _, message in xbmc.LOG[start:])
    assert 'HTTP 403' in logs
    return logs


@pytest.mark.parametrize('auth_type', ['Bearer', 'OAuth'])
def test_authorization_is_used_but_never_logged(monkeypatch, auth_type):
    value = 'auth-value-fixture'
    logs = fail_request(monkeypatch, 'https://service.example/check', {'Authorization': f'{auth_type} {value}'})
    assert value not in logs


@pytest.mark.parametrize(('password', 'as_option'), [
    ('pw-fixture', False), ('pw-fixture', True), ('pw-fixture/part@extra', False), ('pw-fixture@part', True),
])
def test_proxy_credentials_are_not_logged(monkeypatch, password, as_option):
    proxy = f'http://user-fixture:{password}@proxy.example:8080'
    if as_option:
        address = 'https://video.example/live.m3u8|http-proxy=' + parse.quote_plus(proxy)
    else:
        address = proxy
    logs = fail_request(monkeypatch, address)
    assert 'user-fixture' not in logs and 'pw-fixture' not in logs
    assert ('video.example/live.m3u8' if as_option else 'proxy.example:8080') in logs


@pytest.mark.parametrize('parameter', ['token', 'sig'])
def test_signed_url_only_logs_its_location(monkeypatch, parameter):
    value = 'signed-parameter-fixture'
    address = f'https://usher.example/channel/index.m3u8?{parameter}={value}&allow_source=true'
    logs = fail_request(monkeypatch, address)
    assert value not in logs
    assert 'https://usher.example/channel/index.m3u8' in logs
