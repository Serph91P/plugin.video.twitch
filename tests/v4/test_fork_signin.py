import urllib.error

import xbmcgui

from resources.lib.twitch import auth, http, signin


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
    import pytest

    from resources.lib.twitch import kodi

    records = []
    url = 'https://example.invalid/master.m3u8?token=fixture-only'

    def fail(_request, **kwargs):
        raise urllib.error.URLError('refused ' + url)

    monkeypatch.setattr(urllib.request, 'urlopen', fail)
    monkeypatch.setattr(kodi, 'log', records.append)
    with pytest.raises(http.HTTPError):
        http.request(url)
    assert records and 'fixture-only' not in ''.join(records)
