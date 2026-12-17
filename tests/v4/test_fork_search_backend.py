"""Fork search settings, fallback and backend-specific cursors against v4."""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import pytest
import xbmcaddon
from samples import GAME, connection

from resources.lib.twitch import gql, http, kodi, lists, pages

DESC = {'page': 'list', 'list': 'search_games', 'params': {'q': 'Chess'}, 'title': 'Chess'}


def test_search_backend_setting_keeps_its_integer_spinner():
    setting = ET.parse(Path(kodi.ADDON_PATH) / 'resources' / 'settings.xml').find(".//setting[@id='search_backend']")
    assert setting is not None
    assert setting.get('type') == 'integer' and setting.get('label') == '30333'
    assert setting.findtext('default') == '0'
    assert setting.find('control').get('type') == 'spinner'
    assert [(option.get('label'), option.text) for option in setting.findall('./constraints/options/option')] == [
        ('30334', '0'), ('30335', '1'),
    ]


@pytest.mark.parametrize('stored', ['1', 1, '0', 0, '', 'invalid', '2', '01', True, None])
def test_only_the_exact_setting_selects_helix(monkeypatch, signed_in, stored):
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'search_backend', stored)
    calls = []

    def reply(url, headers, **kwargs):
        calls.append(urlsplit(url).hostname)
        if url == gql.URL:
            assert 'Authorization' not in headers
            assert 'searchCategories' in kwargs['data']['json'][0]['query']
            return [{'data': {'searchCategories': connection([GAME])}}]
        assert headers['Authorization'] == 'Bearer tok'
        assert parse_qs(urlsplit(url).query)['query'] == ['Chess']
        return {'data': [{'name': 'Helix Chess'}]}

    monkeypatch.setattr(http, 'request_json', reply)
    shelf, = pages.load(DESC)['shelves']
    if str(stored) == '1':
        assert calls == ['api.twitch.tv'] and shelf['items'][0]['title'] == 'Helix Chess'
    else:
        assert calls == ['gql.twitch.tv'] and shelf['items'][0]['title'] == GAME['displayName']


def test_backend_switch_for_same_search_does_not_read_other_backend_cache(monkeypatch, signed_in):
    calls = []

    def reply(url, **kwargs):
        calls.append(urlsplit(url).hostname)
        if url == gql.URL:
            return [{'data': {'searchCategories': connection([GAME])}}]
        return {'data': [{'name': 'Helix Chess'}]}

    monkeypatch.setattr(http, 'request_json', reply)
    first = pages.load(DESC)
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'search_backend', 1)
    second = pages.load(DESC)
    assert pages.load(DESC) == second
    assert first != second
    assert calls == ['gql.twitch.tv', 'api.twitch.tv']


def test_failed_first_gql_page_falls_back_to_helix_without_a_duplicate_gql_request(monkeypatch, signed_in):
    calls = []

    def reply(url, **kwargs):
        calls.append(urlsplit(url).hostname)
        if url == gql.URL:
            raise http.HTTPError(503)
        assert urlsplit(url).path == '/helix/search/categories'
        assert 'after' not in parse_qs(urlsplit(url).query)
        return {'data': [{'name': 'Helix Chess'}], 'pagination': {'cursor': 'next'}}

    monkeypatch.setattr(http, 'request_json', reply)
    shelf, = pages.load(DESC)['shelves']
    assert calls == ['gql.twitch.tv', 'api.twitch.tv']
    assert shelf['items'][0]['title'] == 'Helix Chess'
    assert shelf['cursor'] == lists.HELIX_CURSOR + 'next'


def test_existing_gql_cursor_stays_gql_after_setting_change(monkeypatch, signed_in):
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'search_backend', 1)
    calls = []

    def reply(url, data, headers, **options):
        assert url == gql.URL and 'Authorization' not in headers
        calls.append(data['json']['query'])
        return {'data': {'searchCategories': connection([GAME])}}

    monkeypatch.setattr(http, 'request_json', reply)
    items, cursor = pages.more({'list': 'search_games', 'params': {'q': 'Chess'}}, 'current-gql-cursor')
    assert len(calls) == 1 and 'after:"current-gql-cursor"' in calls[0]
    assert items[0]['title'] == GAME['displayName'] and cursor is None
