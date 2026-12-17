"""Exercise the v3.1.11 profile as installed by the fork, without real credentials."""
import sqlite3
from pathlib import Path

import pytest
import xbmcaddon
import xbmcgui
import xbmcplugin

from resources.lib.twitch import auth, gql, http, kodi, pages, router


def _legacy_history(name, value, timestamp):
    path = Path(kodi.PROFILE) / 'search' / (name + '_search.sqlite')
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE search_history_01 (value TEXT PRIMARY KEY, time TIMESTAMP)')
        db.execute('INSERT INTO search_history_01 VALUES (?, ?)', (value, timestamp))
    return path


def test_upgrade_preserves_old_profile_and_imports_searches_once():
    files = [_legacy_history(name, query, f'2026-07-17 00:0{i}:00') for i, (name, query) in enumerate((
        ('streams', 'Live Chess'), ('channels', 'Chess Club'), ('games', 'Chess'), ('id_url', '123456'),
    ))]
    settings = Path(kodi.PROFILE) / 'settings.xml'
    settings.write_text('<settings version="2"><setting id="oauth_token_helix">fixture-token</setting></settings>')
    watched = Path(kodi.PROFILE) / 'history' / 'watch_history.sqlite'
    watched.parent.mkdir()
    with sqlite3.connect(watched) as db:
        db.execute('CREATE TABLE watched (id TEXT)')
        db.execute("INSERT INTO watched VALUES ('fixture-video')")
    originals = {path: path.read_bytes() for path in [*files, settings, watched]}

    router.run(['plugin://plugin.video.twitch/', '1', ''])
    router.run(['plugin://plugin.video.twitch/', '1', ''])
    assert xbmcplugin.ENDED == [True, True]
    assert len(xbmcgui.NOTIFICATIONS) == 1
    assert 'str30190' in xbmcgui.NOTIFICATIONS[0]
    assert not auth.signed_in()
    assert not (Path(kodi.PROFILE) / 'accounts.json').exists()

    assert pages.searches() == ['123456', 'Chess', 'Chess Club', 'Live Chess']
    pages.forget_search('Chess')
    assert pages.searches() == ['123456', 'Chess Club', 'Live Chess']
    assert {path: path.read_bytes() for path in originals} == originals


def test_unreadable_history_is_not_imported_partially_and_retry_is_possible():
    good = _legacy_history('streams', 'Chess', '2026-07-17 00:01:00')
    bad = good.with_name('channels_search.sqlite')
    bad.write_bytes(b'fixture of an unreadable database')
    assert pages.searches() == []
    assert bad.read_bytes() == b'fixture of an unreadable database'
    bad.unlink()
    assert pages.searches() == ['Chess']


def test_fresh_install_has_no_upgrade_prompt_or_profile_writes():
    router.run(['plugin://plugin.video.twitch/', '1', ''])
    assert not xbmcgui.NOTIFICATIONS
    assert pages.searches() == []
    assert not Path(kodi.PROFILE).exists()


@pytest.mark.parametrize(('limit', 'expected'), [(0, []), (1, ['THIRD']), (2, ['THIRD', 'second'])])
def test_search_retention_is_configurable_and_newest_first(monkeypatch, limit, expected):
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'search_history_size', 10)
    for query in ('first', 'second', 'third'):
        pages.remember_search(query)
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'search_history_size', limit)
    pages.remember_search('THIRD')
    assert pages.searches() == expected


def test_search_update_commits_v4_state_once_without_writing_legacy_sqlite(monkeypatch):
    old_history = _legacy_history('streams', 'old', '2026-07-17 00:01:00')
    assert pages.searches() == ['old']
    original = old_history.read_bytes()
    writes = []
    save = kodi.save_json

    def save_state(name, state):
        writes.append(name)
        return save(name, state)

    def refuse_db(*args, **kwargs):
        pytest.fail('a v4 update reopened a legacy database')

    monkeypatch.setattr(kodi, 'save_json', save_state)
    monkeypatch.setattr(sqlite3, 'connect', refuse_db)
    pages.remember_search('new')
    assert writes == [pages.STATE] and pages.searches() == ['new', 'old']
    assert old_history.read_bytes() == original


@pytest.mark.parametrize('old_rows', [0, 1, 2])
@pytest.mark.parametrize('playing', [False, True])
def test_playback_does_not_create_migrate_or_modify_legacy_history(monkeypatch, old_rows, playing):
    watched = Path(kodi.PROFILE) / 'history' / 'watch_history.sqlite'
    if old_rows:
        watched.parent.mkdir(parents=True)
        with sqlite3.connect(watched) as db:
            db.execute('CREATE TABLE watched (id TEXT)')
            db.executemany('INSERT INTO watched VALUES (?)', [(str(i),) for i in range(old_rows)])
    original = watched.read_bytes() if old_rows else None
    fixture = Path(__file__).parents[1] / 'fixtures' / 'h264_only_master.m3u8'

    def token(text):
        return {'streamPlaybackAccessToken': {'value': 'fixture', 'signature': 'signed'} if playing else None}

    monkeypatch.setattr(gql, 'query', token)
    monkeypatch.setattr(http, 'request', lambda url, **kwargs: (200, fixture.read_bytes()))
    router.run(['plugin://plugin.video.twitch/play/', '1', '?live=runner'])
    assert len(xbmcplugin.RESOLVED) == 1 and xbmcplugin.RESOLVED[0][0] == playing
    assert (watched.read_bytes() if watched.exists() else None) == original
    assert not (Path(kodi.PROFILE) / pages.STATE).exists()
    assert list(watched.parent.glob('*')) == ([watched] if old_rows else [])
