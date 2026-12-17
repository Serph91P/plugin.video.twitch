"""Fork #27: page-local enrichment, stable order and cancellation in v4 notifications."""
import json
from urllib.parse import parse_qs, urlsplit

import pytest
from samples import STREAM

from resources.lib.twitch import gql, http, livenotify


class Monitor:
    stopped = False

    def abortRequested(self):  # noqa: N802 (Kodi API)
        return self.stopped


def user(login):
    return {'login': login, 'displayName': login.title(), 'stream': STREAM}


def install(monkeypatch, responses, users, cancel=False):
    calls = []
    monitor = Monitor()
    pages = iter(responses)

    def transport(url, data=None, headers=None):
        if url == gql.URL:
            query = data['json']['query']
            names = json.loads(query.split('logins:', 1)[1].split(')', 1)[0])
            calls.append(names)
            if users is None:
                return {'data': {'users': None}}
            return {'data': {'users': [user(name) for name in reversed(names) if name in users]}}
        fields = parse_qs(urlsplit(url).query)
        assert fields['first'] == ['100'] and fields['user_id'] == ['42']
        assert headers['Authorization'] == 'Bearer tok'
        calls.append(fields.get('after', [None])[0])
        names, cursor = next(pages)
        monitor.stopped = cancel
        return {'data': [{'user_login': name} for name in names], 'pagination': {'cursor': cursor}}

    monkeypatch.setattr(http, 'request_json', transport)
    return monitor, calls


def test_two_pages_request_only_new_page_local_logins_and_preserve_first_seen_order(monkeypatch, signed_in):
    monitor, calls = install(monkeypatch, [(['one', 'missing', 'one', 'two'], 'next'), (['two', 'three'], None)],
                             {'one', 'two', 'three'})
    items = livenotify.followed_live(monitor)
    assert list(items) == ['one', 'two', 'three']
    assert items['one']['channel'] == 'One' and items['three']['game_title']
    assert calls == [None, ['one', 'missing', 'two'], 'next', ['three']]


@pytest.mark.parametrize('reply', [None, set()])
def test_missing_or_null_users_do_not_create_empty_items(monkeypatch, signed_in, reply):
    monitor, calls = install(monkeypatch, [(['one'], None)], reply)
    assert livenotify.followed_live(monitor) == {}
    assert calls == [None, ['one']]


def test_empty_page_does_not_request_user_details(monkeypatch, signed_in):
    monitor, calls = install(monkeypatch, [([], None)], {'one'})
    assert livenotify.followed_live(monitor) == {}
    assert calls == [None]


def test_abort_during_helix_pagination_avoids_enrichment_and_second_page(monkeypatch, signed_in):
    monitor, calls = install(monkeypatch, [(['one'], 'next')], {'one'}, cancel=True)
    assert livenotify.followed_live(monitor) is None
    assert calls == [None]


def test_repeated_cursor_stops_without_an_extra_request(monkeypatch, signed_in):
    _, calls = install(monkeypatch, [(['one'], 'next'), (['two'], 'next')], {'one', 'two'})
    assert list(livenotify.followed_live()) == ['one', 'two']
    assert calls == [None, ['one'], 'next', ['two']]
