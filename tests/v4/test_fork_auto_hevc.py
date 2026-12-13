"""Automatic codec selection based on observed Kodi decoding, not version guesses."""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import pytest
import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin

from resources.lib.twitch import gql, http, kodi, livewatch, players, router

FIXTURES = Path(__file__).parents[1] / 'fixtures'
MASTER = 'enhanced_master.m3u8'
H264 = 'h264_only_master.m3u8'


def test_fresh_install_defaults_to_automatic_codecs():
    setting = ET.parse(Path(kodi.ADDON_PATH) / 'resources' / 'settings.xml').find(".//setting[@id='codecs']")
    assert setting is not None
    assert setting.findtext('default') == '3'
    assert {option.text for option in setting.findall('./constraints/options/option')} >= {'0', '3'}


def observe_kodi(monkeypatch, state):
    monkeypatch.setitem(xbmc.INFO_LABELS, 'VideoPlayer.VideoCodec', 'hevc' if state != 'h264' else 'h264')
    monkeypatch.setitem(xbmc.CONDITIONS, 'Player.Process(VideoHWDecoder)', state != 'software')
    monkeypatch.setattr(xbmc.Player, 'PLAYING', '' if state == 'unknown' else 'fixture.mkv')
    livewatch.LivePlayer().onAVStarted()


@pytest.mark.parametrize(('decoder', 'fixture', 'override', 'expected_codecs', 'ending'), [
    ('hevc', MASTER, None, 'h265,h264', '/hevc/1440p60/index.m3u8'),
    ('hevc', H264, None, 'h265,h264', '/h264/source/index.m3u8'),
    ('unknown', H264, None, 'h264', '/h264/source/index.m3u8'),
    ('h264', H264, None, 'h264', '/h264/source/index.m3u8'),
    ('software', H264, None, 'h264', '/h264/source/index.m3u8'),
    ('hevc', H264, 0, 'h264', '/h264/source/index.m3u8'),
])
def test_automatic_live_resolves_video_with_one_token_and_one_master(monkeypatch, decoder, fixture, override,
                                                                expected_codecs, ending):
    with monkeypatch.context() as m:
        m.setattr(xbmcgui, '_PROPERTIES', {})
        observe_kodi(m, decoder)
        if override is not None:
            m.setitem(xbmcaddon.SETTINGS, 'codecs', override)
        m.setitem(xbmcaddon.SETTINGS, 'player', 1)
        m.setitem(xbmc.CONDITIONS, 'System.AddonIsEnabled(inputstream.ffmpegdirect)', True)
        tokens, urls = [], []

        def query(text):
            tokens.append(text)
            return {'streamPlaybackAccessToken': {'value': 'fixture', 'signature': 'signed-fixture'}}

        def playlist(url, **kwargs):
            urls.append(url)
            return 200, (FIXTURES / fixture).read_bytes()

        m.setattr(gql, 'query', query)
        m.setattr(http, 'request', playlist)
        router.run(['plugin://plugin.video.twitch/play/', '1', '?live=runner&quality=best'])
        ok, item = xbmcplugin.RESOLVED[0]
        assert ok and item.path.endswith(ending)
        assert item.properties['inputstream'] == players.FFMPEG_DIRECT
        assert len(tokens) == len(urls) == 1
        params = parse_qs(urlsplit(urls[0]).query)
        assert params['supported_codecs'] == [expected_codecs]
        assert params['allow_audio_only'] == ['false']


@pytest.mark.parametrize('status', [406, 403])
def test_auto_codec_negotiation_can_fall_back_once_but_does_not_retry_forbidden(monkeypatch, status):
    monkeypatch.setattr(xbmcgui, '_PROPERTIES', {})
    observe_kodi(monkeypatch, 'hevc')
    calls = []

    def query(text):
        calls.append('token')
        return {'streamPlaybackAccessToken': {'value': 'fixture', 'signature': 'signed-fixture'}}

    def playlist(url, **kwargs):
        codecs = parse_qs(urlsplit(url).query)['supported_codecs'][0]
        calls.append(codecs)
        if codecs != 'h264':
            raise http.HTTPError(status)
        return 200, (FIXTURES / H264).read_bytes()

    monkeypatch.setattr(gql, 'query', query)
    monkeypatch.setattr(http, 'request', playlist)
    router.run(['plugin://plugin.video.twitch/play/', '1', '?live=runner&quality=best'])
    ok, item = xbmcplugin.RESOLVED[0]
    if status == 406:
        assert calls == ['token', 'h265,h264', 'h264']
        assert ok and item.path.endswith('/h264/source/index.m3u8')
    else:
        assert calls == ['token', 'h265,h264']
        assert not ok


def test_auto_adaptive_preserves_hevc_and_h264_variants_in_the_master(monkeypatch):
    monkeypatch.setattr(xbmcgui, '_PROPERTIES', {})
    observe_kodi(monkeypatch, 'hevc')
    urls = []
    monkeypatch.setattr(gql, 'query', lambda text: {
        'streamPlaybackAccessToken': {'value': 'fixture', 'signature': 'signed-fixture'},
    })
    monkeypatch.setattr(http, 'request', lambda url, **kw: urls.append(url) or (200, (FIXTURES / MASTER).read_bytes()))
    router.run(['plugin://plugin.video.twitch/play/', '1', '?live=runner'])
    assert len(urls) == 1
    ok, item = xbmcplugin.RESOLVED[0]
    assert ok and item.path == urls[0] and item.properties['inputstream'] == players.ADAPTIVE
    assert parse_qs(urlsplit(urls[0]).query)['supported_codecs'] == ['h265,h264']
