"""Automatic codec selection based on observed Kodi decoding, not version guesses."""
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import pytest
import xbmc
import xbmcaddon
import xbmcgui
import xbmcplugin

from resources.lib.twitch import gql, http, kodi, livewatch, manifests, players, router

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


@pytest.mark.parametrize(('kind', 'token_field'), [
    ('live', 'streamPlaybackAccessToken'), ('video', 'videoPlaybackAccessToken'),
])
def test_adaptive_without_separate_audio_keeps_one_choice_and_one_master(monkeypatch, kind, token_field):
    monkeypatch.setattr(xbmcgui, '_PROPERTIES', {manifests.PORT_PROPERTY: '5000'})
    lines = (FIXTURES / H264).read_bytes().splitlines()
    master = b'\n'.join(lines[:1] + lines[4:])  # omit just the audio-only variant
    calls = []

    def token(text):
        assert token_field in text
        calls.append('token')
        return {token_field: {'value': 'fixture', 'signature': 'signed-fixture'}}

    def playlist(url, **kwargs):
        calls.append('master' if urlsplit(url).hostname == 'usher.ttvnw.net' else 'rendition')
        return 200, master

    def pick(self, title, labels):
        calls.append('choose')
        assert '1080p60' in labels[0]
        return 0

    monkeypatch.setattr(gql, 'query', token)
    monkeypatch.setattr(http, 'request', playlist)
    monkeypatch.setattr(xbmcgui.Dialog, 'select', pick)
    router.run(['plugin://plugin.video.twitch/play/', '1', f'?{kind}=42&quality=choose'])
    ok, item = xbmcplugin.RESOLVED[0]
    assert ok and item.path.endswith('/h264/source/index.m3u8')
    assert item.properties['inputstream'] == players.ADAPTIVE
    assert calls == ['token', 'master', 'choose']


@pytest.mark.parametrize('player_mode', [0, 1], ids=['adaptive', 'ffmpeg-direct'])
@pytest.mark.parametrize('delay', [0, 31], ids=['immediate', 'delayed'])
@pytest.mark.parametrize('startup_result', ['error', 'kodi-dialog', 'wrong-dialog', 'foreign', 'cancel', 'h264-only'])
def test_owned_automatic_hevc_startup_failure_retries_once(monkeypatch, startup_result, delay, player_mode):
    monkeypatch.setattr(xbmcgui, '_PROPERTIES', {})
    monkeypatch.setattr(xbmc.Player, 'PLAYED', [])
    monkeypatch.setattr(xbmc, 'BUILTINS', [])
    observe_kodi(monkeypatch, 'hevc')
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'player', player_mode)
    monkeypatch.setitem(xbmc.CONDITIONS, 'System.AddonIsEnabled(inputstream.ffmpegdirect)', True)
    monkeypatch.setattr(gql, 'query', lambda text: {
        'streamPlaybackAccessToken': {'value': 'fixture', 'signature': 'signed-fixture'},
    })
    codecs = []

    def playlist(url, **kwargs):
        codec = parse_qs(urlsplit(url).query)['supported_codecs'][0]
        codecs.append(codec)
        fixture = H264 if codec == 'h264' or startup_result == 'h264-only' else MASTER
        return 200, (FIXTURES / fixture).read_bytes()

    monkeypatch.setattr(http, 'request', playlist)
    now = 100.0
    monkeypatch.setattr(livewatch, 'time', SimpleNamespace(monotonic=lambda: now))
    router.run(['plugin://plugin.video.twitch/play/', '1', '?live=runner&quality=best'])
    ok, original = xbmcplugin.RESOLVED[-1]
    assert ok and codecs == ['h265,h264']
    if startup_result == 'h264-only':
        assert original.path.endswith('/h264/source/index.m3u8')
    elif player_mode:
        assert original.path.endswith('/hevc/1440p60/index.m3u8')
    else:
        assert parse_qs(urlsplit(original.path).query)['supported_codecs'] == ['h265,h264']

    player = livewatch.LivePlayer()
    foreign = 'https://other.example/video'
    monkeypatch.setattr(xbmc.Player, 'PLAYING', foreign if startup_result == 'foreign' else original.path)
    # VideoPlayer sends playback-started even when its input/demux open fails before any AV.
    player.onPlayBackStarted()
    now += delay
    player.check_startup_failure()  # The service polls before Kodi opens the error dialog, too.
    monkeypatch.setattr(xbmc.Player, 'PLAYING', '')
    if startup_result in ('kodi-dialog', 'wrong-dialog'):
        origin = 'plugin://plugin.video.twitch/play/?live=runner&quality=best'
        monkeypatch.setitem(xbmc.INFO_LABELS, 'Player.FilenameAndPath', origin)
        monkeypatch.setitem(xbmc.LOCALIZED, 16026, 'Playback failed')
        monkeypatch.setitem(xbmc.LOCALIZED, 16027, 'One or more items failed to play.')
        monkeypatch.setitem(xbmc.INFO_LABELS, 'Control.GetLabel(1)', 'Playback failed')
        message = 'One or more items failed to play.' if startup_result == 'kodi-dialog' else 'Other message'
        monkeypatch.setitem(xbmc.INFO_LABELS, 'Control.GetLabel(9)', message)
        monkeypatch.setitem(xbmc.CONDITIONS, 'Window.IsActive(12002)', True)
        player.check_startup_failure()
        expected_commands = ['Dialog.Close(12002)'] if startup_result == 'kodi-dialog' else []
        assert expected_commands == xbmc.BUILTINS
        player.onPlayBackStopped()
    elif startup_result == 'cancel':
        player.onPlayBackStopped()
    else:
        player.onPlayBackError()

    if startup_result not in ('error', 'kodi-dialog'):
        assert xbmc.Player.PLAYED == []
        return
    assert len(xbmc.Player.PLAYED) == 1
    retry, = xbmc.Player.PLAYED
    path = urlsplit(retry)
    assert parse_qs(path.query) == {'live': ['runner'], 'quality': ['best'], 'retry_h264': ['1']}
    router.run([path._replace(query='').geturl(), '1', '?' + path.query])
    ok, replacement = xbmcplugin.RESOLVED[-1]
    assert ok and replacement.path.endswith('/h264/source/index.m3u8')
    assert replacement.properties == original.properties
    assert codecs == ['h265,h264', 'h264']
    monkeypatch.setattr(xbmc.Player, 'PLAYING', replacement.path)
    player.onPlayBackStarted()
    player.onPlayBackError()
    assert len(xbmc.Player.PLAYED) == 1


@pytest.mark.parametrize('sequence', [
    'omega-empty-path', 'omega-stop-before-poll', 'unrelated-dialog-at-stop', 'adaptive-dialog-at-stop',
    'piers-manifest', 'piers-stop-before-core-poll', 'piers-other-error', 'piers-unknown-path',
    'foreign-path', 'foreign-start', 'replaced-before-stop', 'new-resolution-before-stop', 'cancel',
])
def test_native_automatic_hevc_startup_failure(monkeypatch, sequence):
    origin = 'plugin://plugin.video.twitch/play/?live=qahevc&quality=best'
    foreign = 'https://other.example/video'
    monkeypatch.setattr(xbmcgui, '_PROPERTIES', {})
    monkeypatch.setattr(xbmc.Player, 'PLAYED', [])
    monkeypatch.setattr(xbmc, 'BUILTINS', [])
    observe_kodi(monkeypatch, 'hevc')
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'player', 0)
    monkeypatch.setattr(gql, 'query', lambda text: {
        'streamPlaybackAccessToken': {'value': 'fixture', 'signature': 'signed-fixture'},
    })
    codecs = []

    def playlist(url, **kwargs):
        codec, = parse_qs(urlsplit(url).query)['supported_codecs']
        codecs.append(codec)
        return 200, (FIXTURES / (MASTER if codec == 'h265,h264' else H264)).read_bytes()

    monkeypatch.setattr(http, 'request', playlist)
    now = 100.0
    monkeypatch.setattr(livewatch, 'time', SimpleNamespace(monotonic=lambda: now))
    url = urlsplit(origin)
    router.run([url._replace(query='').geturl(), '1', '?' + url.query])
    ok, original = xbmcplugin.RESOLVED[-1]
    assert ok and codecs == ['h265,h264']

    player = livewatch.LivePlayer()
    monkeypatch.setattr(xbmc.Player, 'PLAYING', origin if sequence == 'omega-stop-before-poll' else original.path)
    player.onPlayBackStarted()
    if sequence == 'foreign-start':
        monkeypatch.setattr(xbmc.Player, 'PLAYING', foreign)
        player.onPlayBackStarted()
    monkeypatch.setattr(xbmc.Player, 'PLAYING', '')
    now += 33.108 if sequence.startswith('piers-') else 33.084
    if sequence == 'cancel':
        player.check_startup_failure()
        player.onPlayBackStopped()
        assert xbmc.Player.PLAYED == xbmc.BUILTINS == []
        return

    monkeypatch.setitem(xbmc.CONDITIONS, 'Window.IsActive(12002)', True)
    monkeypatch.setitem(xbmc.LOCALIZED, 16026, 'Playback failed')
    monkeypatch.setitem(xbmc.LOCALIZED, 16027, 'One or more items failed to play.')
    if sequence.startswith('piers-') or sequence == 'adaptive-dialog-at-stop':
        monkeypatch.setitem(xbmcaddon.STRINGS, 30300, 'InputStream Adaptive error')
        monkeypatch.setitem(xbmcaddon.STRINGS, 30301, 'Unable to play the stream.{[CR]Error: {error-details}}')
        manifest_error = 'Cannot download the stream manifest file.'
        monkeypatch.setitem(xbmcaddon.STRINGS, 30307, manifest_error)
        detail = 'Cannot load Widevine CDM library.' if sequence == 'piers-other-error' else manifest_error
        monkeypatch.setitem(xbmc.INFO_LABELS, 'Control.GetLabel(1)', 'InputStream Adaptive error')
        monkeypatch.setitem(xbmc.INFO_LABELS, 'Control.GetLabel(9)', f'Unable to play the stream.\nError: {detail}')
        monkeypatch.setitem(xbmc.INFO_LABELS, 'Player.FilenameAndPath',
                            '' if sequence == 'piers-unknown-path' else origin)
        if sequence == 'adaptive-dialog-at-stop':
            player.onPlayBackStopped()
            player.check_startup_failure()
            assert xbmc.Player.PLAYED == xbmc.BUILTINS == []
            return
        player.check_startup_failure()
        if sequence in ('piers-other-error', 'piers-unknown-path'):
            assert xbmc.Player.PLAYED == xbmc.BUILTINS == []
            return
        player.check_startup_failure()
        assert xbmc.BUILTINS == ['Dialog.Close(12002)']
        assert xbmc.Player.PLAYED == []  # Adaptive blocks input-open until this modal closes.
        xbmc.BUILTINS.clear()

    # Once unblocked, Kodi's input-open error posts its core dialog followed by Stop.
    monkeypatch.setitem(xbmc.INFO_LABELS, 'Player.FilenameAndPath', foreign if sequence == 'foreign-path' else '')
    monkeypatch.setitem(xbmc.INFO_LABELS, 'Control.GetLabel(1)', 'Playback failed')
    message = 'Unrelated error.' if sequence == 'unrelated-dialog-at-stop' else 'One or more items failed to play.'
    monkeypatch.setitem(xbmc.INFO_LABELS, 'Control.GetLabel(9)', message)
    if sequence not in ('omega-stop-before-poll', 'piers-stop-before-core-poll', 'unrelated-dialog-at-stop'):
        player.check_startup_failure()
    if sequence == 'replaced-before-stop':
        monkeypatch.setattr(xbmc.Player, 'PLAYING', foreign)
        player.onPlayBackStarted()
        monkeypatch.setattr(xbmc.Player, 'PLAYING', '')
    if sequence == 'new-resolution-before-stop':
        router.run([url._replace(query='').geturl(), '1', '?live=replacement&quality=best'])
    player.onPlayBackStopped()
    player.check_startup_failure()
    if sequence in ('foreign-path', 'foreign-start', 'replaced-before-stop', 'new-resolution-before-stop',
                    'unrelated-dialog-at-stop'):
        if sequence in ('foreign-path', 'foreign-start', 'unrelated-dialog-at-stop'):
            assert xbmc.BUILTINS == []
        assert xbmc.Player.PLAYED == []
        return

    assert xbmc.BUILTINS == ['Dialog.Close(12002)']
    retry, = xbmc.Player.PLAYED
    path = urlsplit(retry)
    assert parse_qs(path.query) == {'live': ['qahevc'], 'quality': ['best'], 'retry_h264': ['1']}
    router.run([path._replace(query='').geturl(), '1', '?' + path.query])
    ok, replacement = xbmcplugin.RESOLVED[-1]
    assert ok and replacement.path.endswith('/h264/source/index.m3u8')
    assert codecs == ['h265,h264', 'h264']
    monkeypatch.setattr(xbmc.Player, 'PLAYING', replacement.path)
    player.onPlayBackStarted()
    player.check_startup_failure()
    player.onPlayBackError()
    player.onPlayBackStopped()
    assert len(xbmc.Player.PLAYED) == 1
    assert xbmc.BUILTINS == ['Dialog.Close(12002)']
