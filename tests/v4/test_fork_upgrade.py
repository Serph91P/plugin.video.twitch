"""Exercise the v3.1.11 profile as installed by the fork, without real credentials."""
import sqlite3
from pathlib import Path

import xbmcgui
import xbmcplugin

from resources.lib.twitch import auth, kodi, pages, router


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
