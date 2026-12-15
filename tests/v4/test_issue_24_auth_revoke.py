"""Fork #24: account removal and device-code throttling on the v4 runtime."""
import io
import json
from email.message import Message
from pathlib import Path
from urllib import error, parse, request

import pytest
import xbmcgui

from resources.lib.twitch import auth, http, kodi, signin


def test_success_clears_only_the_revoked_account_after_remote_confirmation(monkeypatch, signed_in):
    first, _ = auth.active_account()
    second = auth.add_account({'access_token': 'other-token', 'refresh_token': 'other-refresh'}, 'Other', '99')
    auth.set_active(first)
    path = Path(kodi.PROFILE) / auth.STORE
    prior = path.read_bytes()
    monkeypatch.setattr(xbmcgui.Dialog, 'yesno', lambda *args: True)
    calls = []

    def revoke(url, data):
        calls.append((url, data['token']))
        assert path.read_bytes() == prior
        assert auth.access_token() == 'tok'
        return 200, b''

    monkeypatch.setattr(http, 'request', revoke)
    assert signin.sign_out()
    assert calls == [(auth.REVOKE_URL, 'tok')]
    assert auth.active_account() == (None, None)
    assert auth.access_token() is None
    assert auth.accounts() == [(second, 'Other')]
    assert b'"tok"' not in path.read_bytes() and b'"ref"' not in path.read_bytes()
    assert len(xbmcgui.NOTIFICATIONS) == 1
    auth.set_active(second)
    assert auth.access_token() == 'other-token'


def test_failed_revoke_preserves_persisted_and_active_account(monkeypatch, signed_in, english):
    english(30191)
    active, _ = auth.active_account()
    path = Path(kodi.PROFILE) / auth.STORE
    prior = path.read_bytes()
    monkeypatch.setattr(xbmcgui.Dialog, 'yesno', lambda *args: True)
    calls = []

    def refuse(url, data):
        calls.append((url, data['token']))
        raise http.HTTPError(503)

    monkeypatch.setattr(http, 'request', refuse)
    assert not signin.sign_out()
    assert calls == [(auth.REVOKE_URL, 'tok')]
    assert path.read_bytes() == prior
    assert auth.active_account()[0] == active
    assert auth.access_token() == 'tok'
    assert auth.accounts() == [(active, 'Tester')]
    assert len(xbmcgui.NOTIFICATIONS) == 1
    assert xbmcgui.NOTIFICATIONS[0][1] == kodi.string(30191)


@pytest.mark.parametrize('action', ['switch', 'revoke', 'replace'])
@pytest.mark.parametrize('refused', [False, True])
def test_delayed_refresh_cannot_undo_a_confirmed_account_change(monkeypatch, signed_in, action, refused):
    first, _ = auth.active_account()
    second = auth.add_account({'access_token': 'other-token'}, 'Other', '99')
    auth.set_active(first)
    revoked = []
    monkeypatch.setattr(xbmcgui.Dialog, 'yesno', lambda *args: True)
    monkeypatch.setattr(http, 'request', lambda url, data: revoked.append((url, data['token'])))

    def finish_after_ui_change(url, data):
        assert url == auth.TOKEN_URL and data['refresh_token'] == 'ref'
        if action == 'switch':
            auth.set_active(second)
        elif action == 'revoke':
            assert signin.sign_out()
        else:
            assert auth.add_account({'access_token': 'new-sign-in'}, 'Tester', '42') == first
        if refused:
            raise http.HTTPError(400, b'{"message":"refused"}')
        return {'access_token': 'late-refresh', 'refresh_token': 'late-refresh-token'}

    monkeypatch.setattr(http, 'request_json', finish_after_ui_change)
    if refused:
        with pytest.raises(auth.AuthError):
            auth.access_token(force_refresh=True)
    else:
        assert auth.access_token(force_refresh=True) is None
    stored = kodi.load_json(auth.STORE)
    assert stored['active'] == {'switch': second, 'revoke': None, 'replace': first}[action]
    assert stored['accounts'][second]['access_token'] == 'other-token'
    if action == 'revoke':
        assert first not in stored['accounts']
        assert revoked == [(auth.REVOKE_URL, 'tok')]
    elif action == 'replace':
        assert stored['accounts'][first]['access_token'] == 'new-sign-in'


class Reply(io.BytesIO):
    status = 200
    headers = Message()


def poll(monkeypatch, responses, interval=2):
    waits, calls, logs = [], [], []
    replies = iter(responses)
    device_code = 'fixture-device-code'
    monkeypatch.setattr(signin.time, 'monotonic', lambda: 10)
    monkeypatch.setattr(signin, '_wait', lambda dialog, monitor, seconds: waits.append(seconds) or True)
    monkeypatch.setattr(kodi, 'log', logs.append)

    def send(req, *, timeout):
        assert req.full_url == auth.TOKEN_URL
        form = parse.parse_qs(req.data.decode())
        assert form['device_code'] == [device_code]
        assert form['client_id'] == [auth.CLIENT_ID]
        calls.append(req.full_url)
        status, retry_after, payload = next(replies)
        body = json.dumps(payload).encode()
        if status == 200:
            return Reply(body)
        headers = Message()
        if retry_after is not None:
            headers['Retry-After'] = retry_after
        raise error.HTTPError(req.full_url, status, 'fixture error', headers, io.BytesIO(body))

    monkeypatch.setattr(request, 'urlopen', send)
    code = {'device_code': device_code, 'interval': interval, 'expires_in': 600}
    return lambda: signin._poll_until_approved(code, object()), waits, calls, logs


@pytest.mark.parametrize(('retry_after', 'interval', 'delay'), [('7', 2, 7), ('bad', 4, 4), ('0', 0, 1)])
def test_rate_limit_retries_then_returns_the_token(monkeypatch, retry_after, interval, delay):
    run, waits, calls, _ = poll(monkeypatch, [(429, retry_after, {}), (200, None, {'access_token': 'access'})],
                               interval=interval)
    assert run() == {'access_token': 'access'}
    assert waits == [interval or 5, delay]
    assert len(calls) == 2


def test_retry_after_is_capped_and_exhaustion_is_controlled(monkeypatch):
    run, waits, calls, _ = poll(monkeypatch, [(429, '999', {})] * 4)
    with pytest.raises(auth.AuthError, match='rate limit'):
        run()
    assert waits == [2, 30, 30, 30]
    assert len(calls) == 4
    assert not auth.accounts()


def test_throttle_logging_does_not_expose_authentication_data(monkeypatch):
    sentinels = ('fixture-device-code', auth.CLIENT_ID, 'fixture-access', 'fixture-refresh', 'fixture-client-secret')
    run, _, _, logs = poll(monkeypatch, [
        (429, '2', {'message': ' '.join(sentinels)}),
        (200, None, {'access_token': 'fixture-access', 'refresh_token': 'fixture-refresh'}),
    ], interval=1)
    assert run()['access_token'] == 'fixture-access'
    assert any('HTTP 429' in log for log in logs)
    assert all(value not in '\n'.join(logs) for value in sentinels)


def test_pending_and_slow_down_use_the_updated_poll_interval(monkeypatch):
    run, waits, calls, _ = poll(monkeypatch, [
        (400, None, {'message': 'authorization_pending'}),
        (400, None, {'message': 'slow_down'}),
        (200, None, {'access_token': 'access'}),
    ], interval=3)
    assert run()['access_token'] == 'access'
    assert waits == [3, 3, 8]
    assert len(calls) == 3
