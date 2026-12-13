"""Fork fuzzy-search result mapping, malformed replies and bounded anonymous requests."""
import io
import json
from urllib import error, request

import pytest
from samples import GAME, STREAM, USER, connection

from resources.lib.twitch import gql, http, pages


def desc(kind):
    return {'page': 'list', 'list': 'search_' + kind, 'params': {'q': 'needle'}, 'title': 'needle'}


def results(monkeypatch, kind, field, nodes):
    calls = []

    def reply(url, **kwargs):
        assert url == gql.URL
        calls.append(kwargs)
        return [{'data': {field: connection(nodes)}}]

    monkeypatch.setattr(http, 'request_json', reply)
    shelf, = pages.load(desc(kind))['shelves']
    assert len(calls) == 1
    return shelf['items']


def test_channel_search_maps_live_and_offline_art_and_metadata(monkeypatch):
    live_user = dict(USER, stream=STREAM)
    offline = dict(USER, login='off', displayName='Offline', stream=None)
    live, ended = results(monkeypatch, 'channels', 'searchUsers', [live_user, offline])
    assert live['login'] == USER['login'] and live['title'] == USER['displayName']
    assert live['live'] and live['viewers'] == STREAM['viewersCount']
    assert live['game_title'] == STREAM['game']['displayName']
    assert live['avatar'] == live['thumb'] == USER['profileImageURL']
    assert live['fanart'] == USER['offlineImageURL']
    assert not ended['live'] and ended['viewers'] == 0 and not ended['game_title']


def test_stream_search_skips_nonplaying_or_broadcasterless_nodes(monkeypatch):
    nodes = [None, dict(STREAM, broadcaster=None), {'id': 'offline', 'broadcaster': None}, dict(STREAM, language='en')]
    items = results(monkeypatch, 'streams', 'searchStreams', nodes)
    stream, = items
    assert stream['login'] == STREAM['broadcaster']['login']
    assert stream['title'] == STREAM['title'] and stream['fanart']
    assert stream['viewers'] == STREAM['viewersCount'] and stream['language'] == 'en'


def test_game_search_maps_name_fallback_and_box_art(monkeypatch):
    first, second = results(monkeypatch, 'games', 'searchCategories', [GAME, {'displayName': 'Second'}])
    assert first['id'] == GAME['name'] and first['thumb'] == GAME['boxArtURL']
    assert second['title'] == second['id'] == 'Second' and not second['thumb']


def test_malformed_edges_are_ignored_without_losing_valid_results(monkeypatch):
    nodes = [None, 42, {'id': 'bad', 'login': 'missing-display'}, USER]
    item, = results(monkeypatch, 'channels', 'searchUsers', nodes)
    assert item['login'] == USER['login']


class Response(io.BytesIO):
    status = 200
    headers = {}


def test_fuzzy_search_is_anonymous_batched_and_bounded(monkeypatch, signed_in):
    calls = []

    def reply(req, *, timeout):
        calls.append(req.full_url)
        assert timeout == 15
        assert req.get_header('Authorization') is None and req.get_header('Client-id')
        payload = json.loads(req.data)
        assert len(payload) == 1 and 'searchUsers(userQuery:"needle",first:24)' in payload[0]['query']
        return Response(json.dumps([{'data': {'searchUsers': connection([USER])}}]).encode())

    monkeypatch.setattr(request, 'urlopen', reply)
    assert pages.load(desc('channels'))['shelves'][0]['items'][0]['id'] == USER['login']
    assert calls == [gql.URL]


@pytest.mark.parametrize('bad', [[], 'not an envelope', [{'errors': [{'message': 'failed'}]}], [{'data': None}],
                                  [{'data': {'searchUsers': []}}], [{'data': {'searchUsers': {'edges': 'bad'}}}],
                                  [{'data': {'searchUsers': connection([])}}],
                                  [{'data': {'searchUsers': connection([{'id': 'broken'}])}}]])
def test_empty_or_malformed_search_tries_helix(monkeypatch, signed_in, bad):
    calls = []

    def reply(url, **kwargs):
        calls.append(url)
        if url == gql.URL:
            return bad
        return {'data': [{'broadcaster_login': 'backup', 'display_name': 'Backup'}]}

    monkeypatch.setattr(http, 'request_json', reply)
    assert pages.load(desc('channels'))['shelves'][0]['items'][0]['login'] == 'backup'
    assert len(calls) == 2 and 'search/channels?' in calls[1]


@pytest.mark.parametrize('failure', [http.HTTPError(503), ValueError('invalid JSON'), error.URLError('timeout')])
def test_search_transport_errors_fall_back(monkeypatch, signed_in, failure):
    def reply(req, *, timeout):
        if req.full_url == gql.URL:
            if isinstance(failure, ValueError):
                return Response(b'not JSON')
            if isinstance(failure, http.HTTPError):
                raise error.HTTPError(req.full_url, failure.status, 'fixture', {}, io.BytesIO(b''))
            raise failure
        return Response(b'{"data":[{"broadcaster_login":"backup"}]}')

    monkeypatch.setattr(request, 'urlopen', reply)
    assert pages.load(desc('channels'))['shelves'][0]['items'][0]['login'] == 'backup'
