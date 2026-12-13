"""Fork cache contracts against the active v4 page and playback boundaries."""
import os
from pathlib import Path

import pytest
import xbmc
from samples import GAME, USER, connection

from resources.lib.twitch import gql, http, kodi, pages, playback


def files():
    return list(Path(kodi.CACHE_DIR).glob('*.json'))


def test_equivalent_nested_mapping_orders_share_one_cache_entry(monkeypatch):
    calls = []
    monkeypatch.setattr(gql, 'batch', lambda queries: calls.append(queries) or [{'searchCategories': connection([GAME])}])
    one = {'page': 'list', 'list': 'top_games', 'params': {'logged': {'b': True, 'a': 1}}}
    two = {'params': {'logged': {'a': 1, 'b': True}}, 'list': 'top_games', 'page': 'list'}
    assert pages.load(one) == pages.load(two)
    assert len(calls) == len(files()) == 1


def test_targeted_fresh_load_does_not_invalidate_unrelated_page(monkeypatch):
    calls = []

    def reply(queries):
        text, _ = queries[0]
        key = 'games' if 'games(' in text else 'user'
        calls.append(key)
        return [{key: connection([GAME]) if key == 'games' else dict(USER, stream=None)}]

    monkeypatch.setattr(gql, 'batch', reply)
    first = {'page': 'categories'}
    second = {'page': 'list', 'list': 'channel_live', 'params': {'login': 'runner'}}
    pages.load(first)
    pages.load(second)
    pages.load(first, use_cache=False)
    pages.load(second)
    assert calls == ['games', 'user', 'games']
    assert len(files()) == 2


def test_corrupt_json_is_removed_and_returns_a_miss_without_logging_payload():
    kodi.Cache.set('entry', 'value')
    path, = files()
    sentinel = 'do-not-log-cache-fixture'
    path.write_text('broken-' + sentinel)
    log_count = len(xbmc.LOG)
    assert kodi.Cache.get('entry', 120) is None
    assert not path.exists()
    assert all(sentinel not in line for _, line in xbmc.LOG[log_count:])


def test_expired_page_is_refetched_while_fresh_page_is_a_hit(monkeypatch):
    count = []
    monkeypatch.setattr(gql, 'batch', lambda queries: count.append(queries) or [{'games': connection([GAME])}])
    desc = {'page': 'categories'}
    pages.load(desc)
    pages.load(desc)
    assert len(count) == 1
    path, = files()
    os.utime(path, (0, 0))
    pages.load(desc)
    assert len(count) == 2


def test_failed_serialization_leaves_last_complete_entry_intact():
    kodi.Cache.set('entry', {'complete': True})
    path, = files()
    prior = path.read_bytes()
    with pytest.raises(TypeError):
        kodi.Cache.set('entry', {'incomplete': object()})
    assert path.read_bytes() == prior
    assert list(path.parent.iterdir()) == [path]


@pytest.mark.parametrize(('play', 'arg'), [(playback.live_master, 'runner'), (playback.video_master, '123'),
                                            (playback.clip_url, 'slug'), (playback.clip_files, 'slug')])
def test_repeated_playback_token_and_manifest_responses_are_never_cached(monkeypatch, play, arg):
    token = {'value': 'do-not-persist-playback-fixture', 'signature': 'signed-fixture'}
    calls = []
    urls = []

    def query(text):
        calls.append(text)
        if 'streamPlayback' in text:
            return {'streamPlaybackAccessToken': token}
        if 'videoPlayback' in text:
            return {'videoPlaybackAccessToken': token}
        return {'clip': {'playbackAccessToken': token,
                         'videoQualities': [{'sourceURL': 'https://cdn.example/clip.mp4', 'quality': '720'}]}}

    def playlist(url, **kwargs):
        urls.append(url)
        return 200, b'#EXTM3U'

    monkeypatch.setattr(gql, 'query', query)
    monkeypatch.setattr(http, 'request', playlist)
    for _ in range(2):
        assert play(arg)
    assert len(calls) == 2
    assert len(urls) == (2 if play in (playback.live_master, playback.video_master) else 0)
    assert all(token['value'] in url for url in urls)
    assert not files()
    assert not Path(kodi.PROFILE).exists()
