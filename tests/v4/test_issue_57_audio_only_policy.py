"""Fork #57: video-only Usher request policy represented in the v4 runtime."""
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import pytest
import xbmcaddon
import xbmcplugin

from resources.lib.twitch import gql, http, kodi, playback, router

MASTER = Path(__file__).parents[1] / 'fixtures' / 'h264_only_master.m3u8'


@pytest.mark.parametrize('kind', ['live', 'video'])
@pytest.mark.parametrize('mode,codecs', [(0, 'h264'), (2, 'av1,h265,h264')])
def test_plain_video_playback_issues_one_private_signed_request_without_audio_only(monkeypatch, kind, mode, codecs):
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'codecs', mode)
    addresses = []
    calls = []

    def token(text):
        calls.append(text)
        field = 'streamPlaybackAccessToken' if kind == 'live' else 'videoPlaybackAccessToken'
        return {field: {'value': 'fixture-value', 'signature': 'fixture-signature'}}

    def request(url, **kwargs):
        addresses.append(url)
        return 200, MASTER.read_bytes()

    monkeypatch.setattr(gql, 'query', token)
    monkeypatch.setattr(http, 'request', request)
    router.run(['plugin://plugin.video.twitch/play/', '1', f'?{kind}=42&quality=best'])
    assert len(addresses) == len(calls) == 1
    parameters = parse_qs(urlsplit(addresses[0]).query)
    assert parameters['allow_audio_only'] == ['false']
    assert parameters['fast_bread'] == ['true']
    assert parameters['supported_codecs'] == [codecs]
    assert parameters['token'] == ['fixture-value'] and parameters['sig'] == ['fixture-signature']
    ok, item = xbmcplugin.RESOLVED[0]
    assert ok and item.path.endswith('/h264/source/index.m3u8')
    assert '/audio/' not in item.path
    assert not Path(kodi.CACHE_DIR).exists()


def test_internal_vod_rewrite_can_explicitly_request_an_audio_track(monkeypatch):
    monkeypatch.setattr(gql, 'query', lambda text: {
        'videoPlaybackAccessToken': {'value': 'fixture-value', 'signature': 'fixture-signature'},
    })
    seen = []
    monkeypatch.setattr(http, 'request', lambda address, **kw: seen.append(address) or (200, MASTER.read_bytes()))
    playback.video_master('42', audio_only=True)
    assert len(seen) == 1 and parse_qs(urlsplit(seen[0]).query)['allow_audio_only'] == ['true']


def test_manifest_records_the_audio_only_fix_and_requires_the_v4_player():
    addon = ET.parse(Path(kodi.ADDON_PATH) / 'addon.xml').getroot()
    imports = {element.get('addon'): element.get('version') for element in addon.findall('./requires/import')}
    assert imports['inputstream.adaptive'] == '21.0.0'
    assert 'script.module.python.twitch' not in imports
    assert '[fix] Exclude audio-only Twitch renditions from video playback' in addon.findtext('.//news')
