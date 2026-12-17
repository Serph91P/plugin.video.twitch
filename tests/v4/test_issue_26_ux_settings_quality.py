"""Fork #26 user-facing quality defaults and rerun highlighting in v4."""
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree as ET

import pytest
import xbmcaddon
import xbmcgui
from samples import STREAM

from resources.lib.twitch import gql, http, kodi, parser, quality, router

FIXTURE = Path(__file__).parents[1] / 'fixtures' / 'h264_only_master.m3u8'
ADDRESS = 'plugin://plugin.video.twitch/'


def run(route, **params):
    url = urlsplit(router.url_for(route, **params))
    router.run([url._replace(query='').geturl(), '-1', '?' + url.query])


@pytest.mark.parametrize(('kind', 'picked', 'saved'), [('live', 0, 'Adaptive'), ('video', 1, 'Source'),
                                                        ('clip', 0, '720p60')])
def test_save_and_remove_default_quality_through_routes(monkeypatch, kind, picked, saved, english):
    english(30121, 30122, 30360, 30361, 30362, 30363, 30364)
    selected = []

    def select(self, title, labels):
        selected.append((title, labels))
        return picked if len(selected) == 1 else 0

    monkeypatch.setattr(xbmcgui.Dialog, 'select', select)

    def query(text):
        token = {'value': 'fixture', 'signature': 'signed-fixture'}
        if 'clip(' in text:
            return {'clip': {'playbackAccessToken': token, 'videoQualities': [
                {'quality': '720', 'frameRate': 60, 'sourceURL': 'https://cdn.example/clip.mp4'},
            ]}}
        return {('stream' if kind == 'live' else 'video') + 'PlaybackAccessToken': token}

    monkeypatch.setattr(gql, 'query', query)
    monkeypatch.setattr(http, 'request', lambda address, **kw: (200, FIXTURE.read_bytes()))
    item = {'kind': kind, 'id': 'runner' if kind == 'live' else '42', 'login': 'runner', 'channel': 'Runner'}
    run('save_quality', **{kind: item['id']}, login='runner', name='Runner')
    params = parse_qs(urlsplit(router.play_url(item)).query)
    assert params['quality'] == [saved]
    assert any(label == 'Adaptive' for label in selected[0][1]) == (kind != 'clip')
    assert saved in xbmcgui.NOTIFICATIONS[-1][1]
    run('remove_quality', kind=kind)
    assert selected[-1][1] == [f'Runner [{saved}]']
    assert 'quality' not in parse_qs(urlsplit(router.play_url(item)).query)
    assert 'Runner' in xbmcgui.NOTIFICATIONS[-1][1]


def legacy_store(entries):
    path = Path(kodi.PROFILE) / 'storage.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries))
    return path


@pytest.mark.parametrize('bad', [{}, {'qualities': None}, {'qualities': {'video': 'bad'}},
                                 {'qualities': {'video': [None, {}, {'id': None}]}}])
def test_malformed_old_quality_lists_do_not_prompt_or_create_new_state(monkeypatch, bad):
    path = legacy_store(bad)
    original = path.read_bytes()
    monkeypatch.setattr(xbmcgui.Dialog, 'select', lambda *args: pytest.fail('unexpected picker'))
    run('remove_quality', kind='video')
    assert list(path.parent.iterdir()) == [path]
    assert path.read_bytes() == original


def test_removal_preserves_order_cancel_and_original_file(monkeypatch):
    path = legacy_store({'qualities': {'video': [{'1': {'name': 'First', 'quality': '720p60'}},
                                                 {'2': {'name': 'Second', 'quality': 'Source'}}]}})
    original = path.read_bytes()
    picks = iter([-1, 1])

    def select(self, title, labels):
        assert labels == ['First [720p60]', 'Second [Source]']
        return next(picks)

    first = {'kind': 'video', 'id': '100', 'login': 'first', 'channel_id': '1'}
    second = {'kind': 'video', 'id': '200', 'login': 'second', 'channel_id': '2'}
    monkeypatch.setattr(xbmcgui.Dialog, 'select', select)
    run('remove_quality', kind='video')
    assert list(path.parent.iterdir()) == [path]
    assert parse_qs(urlsplit(router.play_url(second)).query)['quality'] == ['Source']
    run('remove_quality', kind='video')
    assert parse_qs(urlsplit(router.play_url(first)).query)['quality'] == ['720p60']
    assert 'quality' not in parse_qs(urlsplit(router.play_url(second)).query)
    assert path.read_bytes() == original


def test_valid_highlight_values_and_legacy_numeric_indexes(monkeypatch):
    setting = ET.parse(Path(kodi.ADDON_PATH) / 'resources' / 'settings.xml').find(".//setting[@id='vodcast_highlight']")
    assert setting is not None
    assert setting.findtext('default') == 'red'
    for value in [option.text for option in setting.findall('./constraints/options/option')]:
        monkeypatch.setitem(xbmcaddon.SETTINGS, 'vodcast_highlight', value)
        assert quality.rerun_color() == value
    for number, name in [(0, 'aliceblue'), (9, 'blue'), (114, 'red'), (140, 'yellowgreen')]:
        monkeypatch.setitem(xbmcaddon.SETTINGS, 'vodcast_highlight', str(number))
        assert quality.rerun_color() == name


@pytest.mark.parametrize('invalid', ['', 'not-a-color', True, False, '-1', '999', None])
def test_invalid_rerun_colors_use_default_without_unsafe_markup(monkeypatch, invalid):
    monkeypatch.setitem(xbmcaddon.SETTINGS, 'vodcast_highlight', invalid)
    assert quality.rerun_color() == 'red'
    assert router.list_item(parser.live(dict(STREAM, type='rerun')))[0].label.startswith('[COLOR red]')
    assert not router.list_item(parser.live(dict(STREAM, type='live')))[0].label.startswith('[COLOR')


def test_settings_quality_controls_and_help_have_matching_english_and_german_strings():
    root = Path(kodi.ADDON_PATH) / 'resources'
    settings = ET.parse(root / 'settings.xml')
    pattern = r'msgctxt "#(\d+)"\nmsgid "([^"\n]+)"\nmsgstr "([^"\n]*)"'
    locales = []
    for language in ('en_gb', 'de_de'):
        text = (root / 'language' / f'resource.language.{language}' / 'strings.po').read_text(encoding='utf-8')
        locales.append({key: (msgid, msgstr) for key, msgid, msgstr in re.findall(pattern, text)})
    en, de = locales
    group = settings.find(".//group[@id='quality_defaults']")
    assert group is not None
    controls = group.findall('./setting')
    assert len(controls) == 6
    assert [element.get('help') for element in controls] == ['30337'] * 3 + ['30338'] * 3
    for string_id in [group.get('label'), *(e.get('label') for e in controls), '30222', '30336', '30337', '30338']:
        assert en[string_id][0] == de[string_id][0] and not en[string_id][1] and de[string_id][1]
