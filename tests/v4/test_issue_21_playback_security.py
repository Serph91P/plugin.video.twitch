"""Fork #21 playback boundaries: preserve verification and Kodi player options across a retry."""
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import xbmc
import xbmcgui
import xbmcplugin

from resources.lib.twitch import gql, http, livewatch, players, router

FIXTURE = Path(__file__).parents[1] / 'fixtures' / 'h264_only_master.m3u8'


@pytest.fixture
def live(monkeypatch):
    monkeypatch.setattr(xbmcgui, '_PROPERTIES', {})
    calls = []

    def token(text):
        calls.append(text)
        return {'streamPlaybackAccessToken': {'value': 'fixture', 'signature': 'signed-fixture'}}

    monkeypatch.setattr(gql, 'query', token)
    monkeypatch.setattr(http, 'request', lambda address, **kw: (200, FIXTURE.read_bytes()))
    return calls


def run(address):
    parts = urlsplit(address)
    router.run([parts._replace(query='').geturl(), '1', '?' + parts.query])
    ok, item = xbmcplugin.RESOLVED[-1]
    assert ok
    return item


def secure(item):
    assert item.path.startswith('https://') and 'verifypeer=false' not in item.path.casefold()
    assert 'verifypeer=false' not in str(item.properties).casefold()
    assert 'inputstream.adaptive.manifest_type' not in item.properties


@pytest.mark.parametrize('player', [0, 1])
def test_initial_master_and_direct_fallback_keep_tls_verification(monkeypatch, live, player):
    import xbmcaddon

    monkeypatch.setitem(xbmcaddon.SETTINGS, 'player', player)
    monkeypatch.setitem(xbmc.CONDITIONS, 'System.AddonIsEnabled(inputstream.ffmpegdirect)', True)
    item = run(router.url_for('play', live='runner', quality='Source'))
    secure(item)
    assert item.properties['inputstream'] == (players.FFMPEG_DIRECT if player else players.ADAPTIVE)


def test_playback_error_re_resolves_once_using_the_same_properties(monkeypatch, live):
    monkeypatch.setattr(xbmc.Player, 'PLAYED', [])
    original = run(router.url_for('play', live='runner', quality='Source'))
    monkeypatch.setattr(xbmc.Player, 'PLAYING', original.path)
    watcher = livewatch.LivePlayer()
    watcher.onAVStarted()
    watcher.onPlayBackError()
    continuation, = xbmc.Player.PLAYED
    assert continuation.startswith('plugin://plugin.video.twitch/play/')
    renewed = run(continuation)
    secure(original)
    secure(renewed)
    assert renewed.properties == original.properties and renewed.path == original.path
    watcher.onAVStarted()
    watcher.onPlayBackError()
    assert [continuation] == xbmc.Player.PLAYED and len(live) == 2


def test_normal_end_or_an_unrelated_player_failure_does_not_restart(monkeypatch, live):
    monkeypatch.setattr(xbmc.Player, 'PLAYED', [])
    original = run(router.url_for('play', live='runner'))
    monkeypatch.setattr(xbmc.Player, 'PLAYING', 'https://other.example/video')
    watcher = livewatch.LivePlayer()
    watcher.onAVStarted()
    watcher.onPlayBackError()
    assert xbmc.Player.PLAYED == []
    original = run(router.url_for('play', live='runner'))
    monkeypatch.setattr(xbmc.Player, 'PLAYING', original.path)
    watcher.onAVStarted()
    watcher.onPlayBackEnded()
    assert xbmc.Player.PLAYED == []
