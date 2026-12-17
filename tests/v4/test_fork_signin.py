import io
import urllib.error
from email.message import Message

import pytest
import xbmcgui

from resources.lib.twitch import auth, http, kodi, signin


def test_expired_code_is_not_polled(english, monkeypatch):
    english(30064)
    monkeypatch.setattr(signin.time, 'monotonic', lambda: 10)
    waits = []
    monkeypatch.setattr(signin, '_wait', lambda dialog, monitor, seconds: waits.append(seconds) or True)
    sent = []
    monkeypatch.setattr(http, 'request_json', lambda url, **kw: sent.append(url) or {'access_token': 'fixture'})
    code = {'device_code': 'fixture-code', 'interval': 5, 'expires_in': 1}
    assert signin._poll_until_approved(code, object()) is None
    assert waits == [1]
    assert not sent
    assert len(xbmcgui.NOTIFICATIONS) == 1
    assert not auth.accounts()


def test_network_error_logs_neither_query_nor_exception_body(monkeypatch):
    records = []
    url = 'https://example.invalid/master.m3u8?token=fixture-only'

    def fail(_request, **kwargs):
        raise urllib.error.URLError('refused ' + url)

    monkeypatch.setattr(urllib.request, 'urlopen', fail)
    monkeypatch.setattr(kodi, 'log', records.append)
    with pytest.raises(http.HTTPError):
        http.request(url)
    assert records and 'fixture-only' not in ''.join(records)


def test_signin_uses_activation_code_then_validates_and_stores_the_account(monkeypatch, english):
    english(30061)
    calls = []

    def reply(url, data=None, headers=None):
        calls.append(url)
        if url == auth.DEVICE_URL:
            return {'device_code': 'device-fixture', 'user_code': 'TESTCODE', 'expires_in': 20, 'interval': 2}
        if url == auth.TOKEN_URL:
            assert data['device_code'] == 'device-fixture'
            return {'access_token': 'fixture-account', 'refresh_token': 'fixture-refresh'}
        if url == auth.VALIDATE_URL:
            assert headers == {'Authorization': 'OAuth fixture-account'}
            return {'login': 'runner', 'user_id': '42'}
        return {'data': {'user': {'displayName': 'Runner', 'profileImageURL': ''}}}

    monkeypatch.setattr(http, 'request_json', reply)
    monkeypatch.setattr(signin, '_wait', lambda *args: True)

    def image(address):
        assert address == 'https://www.twitch.tv/activate?device-code=TESTCODE'
        calls.append('qr')
        return 'qr.png'

    class Dialog:
        def __init__(self, path):
            assert path == 'qr.png'

        def create(self, title, message):
            assert 'twitch.tv/activate' in message and 'TESTCODE' in message

        def close(self):
            calls.append('closed')

    monkeypatch.setattr(signin.qr, 'image', image)
    monkeypatch.setattr(signin.qr, 'Dialog', Dialog)
    assert signin.sign_in()
    assert auth.user_id() == '42'
    assert auth.access_token() == 'fixture-account'
    assert calls[:5] == [auth.DEVICE_URL, 'qr', auth.TOKEN_URL, 'closed', auth.VALIDATE_URL]


def test_failed_revoke_keeps_selected_accounts_and_reports_failure(monkeypatch, signed_in):
    active, _ = auth.active_account()
    monkeypatch.setattr(xbmcgui.Dialog, 'yesno', lambda *args: True)

    def refuse(url, data):
        assert url == auth.REVOKE_URL
        assert data['token'] == 'tok'
        raise http.HTTPError(503)

    monkeypatch.setattr(http, 'request', refuse)
    assert not signin.sign_out()
    assert auth.active_account()[0] == active
    assert auth.accounts() == [(active, 'Tester')]
    assert len(xbmcgui.NOTIFICATIONS) == 1


@pytest.mark.parametrize(('retry_after', 'delay'), [('8', 8), ('0', 1), ('99999', 30), ('invalid', 2)])
def test_rate_limit_has_bounded_retry_delay_and_exhaustion(monkeypatch, retry_after, delay):
    monkeypatch.setattr(signin.time, 'monotonic', lambda: 10)
    waits, polls = [], []
    monkeypatch.setattr(signin, '_wait', lambda dialog, monitor, seconds: waits.append(seconds) or True)

    def rate_limited(request, **kwargs):
        assert request.full_url == auth.TOKEN_URL
        polls.append(request.full_url)
        headers = Message()
        headers['Retry-After'] = retry_after
        raise urllib.error.HTTPError(request.full_url, 429, 'wait', headers, io.BytesIO(b''))

    monkeypatch.setattr(urllib.request, 'urlopen', rate_limited)
    code = {'device_code': 'fixture-code', 'interval': 2, 'expires_in': 600}
    with pytest.raises(auth.AuthError, match='rate limit'):
        signin._poll_until_approved(code, object())
    assert waits == [2, delay, delay, delay]
    assert len(polls) == 4
    assert not auth.accounts()
