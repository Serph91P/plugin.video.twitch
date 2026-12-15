"""Addresses of earlier versions (?mode=...), as other add-ons, favourites and .strm files use them."""
import json
from urllib.parse import parse_qs, urlsplit

import pytest
import xbmcgui
import xbmcplugin
from samples import CLIP, STREAM, VIDEO, connection

from resources.lib.twitch import compat, gql, http, pages, playback, players, router


@pytest.fixture
def user_ids(monkeypatch):
    """Channel ids GraphQL knows: 123 is runner."""
    asked = []

    def query(text, variables=None, anonymous=False):
        asked.append(text)
        return {'user': {'login': 'runner'} if 'id:"123"' in text else None}
    monkeypatch.setattr(gql, 'query', query)
    return asked


def test_eventvods_video_at_a_time():
    assert compat.translate({'mode': 'play', 'video_id': '2939600059', 'seek_time': '754'}) == \
        ('play', {'video': '2939600059', 't': 754})


def test_old_style_video_id_and_no_seek():
    route, params = compat.translate({'mode': 'play', 'video_id': 'v42', 'seek_time': '0'})
    assert (route, params) == ('play', {'video': '42', 't': None})


def test_live_by_name_and_clip():
    assert compat.translate({'mode': 'play', 'channel_name': 'Runner'}) == ('play', {'live': 'runner'})
    assert compat.translate({'mode': 'play', 'slug': 'FunnyClip'}) == ('play', {'clip': 'FunnyClip'})


def test_rocketbeans_live_by_channel_id(user_ids):
    assert compat.translate({'mode': 'play', 'channel_id': '123'}) == ('play', {'live': 'runner'})
    assert 'user(id:"123")' in user_ids[0]


def test_unknown_channel_id_is_an_error(user_ids):
    with pytest.raises(gql.GQLError):
        compat.translate({'mode': 'play', 'channel_id': '999'})


def test_rocketbeans_uploads(user_ids):
    route, params = compat.translate({'mode': 'channel_video_list', 'broadcast_type': 'upload', 'channel_id': '123'})
    assert route == 'page'
    assert params['desc'] == {'page': 'list', 'list': 'channel_videos', 'title': 'runner',
                              'params': {'login': 'runner', 'type': 'UPLOAD'}}


def test_pages_and_unknown_modes():
    assert compat.translate({'mode': 'channel_videos', 'channel_name': 'runner'})[1]['desc']['page'] == 'channel'
    assert compat.translate({'mode': 'game_streams', 'game': 'Chess'})[1]['desc'] == \
        {'page': 'category', 'name': 'Chess', 'title': 'Chess'}
    assert compat.translate({'mode': 'following'}) == ('page', {'desc': {'page': 'following'}})
    assert compat.translate({'mode': 'reset_cache'}) == ('', {})


def test_router_plays_an_old_address_and_seeks(monkeypatch):
    monkeypatch.setattr(playback, 'video_master',
                        lambda video_id, audio_only=False: ('https://usher/vod/%s.m3u8' % video_id, ''))
    seeks = []
    monkeypatch.setattr(players, 'start_at', lambda video_id, seconds: seeks.append((video_id, seconds)))
    router.run(['plugin://plugin.video.twitch/', '1', '?mode=play&video_id=42&seek_time=90'])
    assert xbmcplugin.RESOLVED[0][1].path == 'https://usher/vod/42.m3u8'
    assert seeks == [('42', 90.0)]


def test_router_lists_an_old_list_address(monkeypatch, user_ids):
    loaded = []
    monkeypatch.setattr(pages, 'load', lambda desc: loaded.append(desc) or
                        {'title': '', 'shelves': [], 'header': None, 'message': ''})
    router.run(['plugin://plugin.video.twitch/', '1',
                '?mode=channel_video_list&broadcast_type=upload&channel_id=123'])
    assert loaded == [json.loads(json.dumps({'page': 'list', 'list': 'channel_videos', 'title': 'runner',
                                             'params': {'login': 'runner', 'type': 'UPLOAD'}}))]


@pytest.mark.parametrize(('query', 'field', 'node', 'play'), [
    ('?mode=game_streams&game=743', 'streams', STREAM, 'live=runner'),
    ('?mode=clips_list&game_id=743', 'clips', CLIP, 'clip=FunnyClipSlug'),
    ('?mode=channel_video_list&broadcast_type=archive&game=743', 'videos', VIDEO, 'video=2939600059'),
])
def test_fork_category_bookmark_opens_the_saved_result_kind(monkeypatch, query, field, node, play):
    calls = []

    def reply(text, **kwargs):
        calls.append(text)
        assert 'game(id:"743")' in text and '%s(' % field in text
        nodes = [dict(node, broadcastType='HIGHLIGHT', id='7'), node] if field == 'videos' else [node]
        return {'game': {field: connection(nodes, more=True)}}

    monkeypatch.setattr(gql, 'query', reply)
    monkeypatch.setattr(gql, 'batch', lambda queries, **kwargs: [reply(text) for text, _ in queries])
    router.run(['plugin://plugin.video.twitch/', '1', query])
    assert len(calls) == 1 and xbmcplugin.ENDED == [True]
    address, _, folder = xbmcplugin.ITEMS[0]
    assert not folder and play in address
    assert len(xbmcplugin.ITEMS) == 2 and xbmcplugin.ITEMS[1][2]  # Next page


def test_fork_category_video_menu_links_to_each_kind(no_network, english):
    english(30022, 30023, 30024, 30025)
    router.run(['plugin://plugin.video.twitch/', '1', '?mode=channel_videos&game=743&game_name=Chess'])
    assert xbmcplugin.ENDED == [True]
    assert {li.label for _, li, _ in xbmcplugin.ITEMS} == {
        'Past broadcasts', 'Highlights', 'Uploads', 'Popular clips',
    }
    for address, _, folder in xbmcplugin.ITEMS:
        assert folder
        desc = json.loads(parse_qs(urlsplit(address).query)['desc'][0])
        assert desc['params']['id'] == '743'
    assert {json.loads(parse_qs(urlsplit(address).query)['desc'][0])['params'].get('type')
            for address, _, _ in xbmcplugin.ITEMS} == {'ARCHIVE', 'HIGHLIGHT', 'UPLOAD', None}


def test_fork_category_uploads_can_page_past_other_broadcast_types(monkeypatch, english):
    english(30028)

    def reply(text):
        assert 'game(id:"743")' in text and 'videos(' in text
        if 'after:"c0"' not in text:
            return {'game': {'videos': connection([VIDEO], more=True)}}
        return {'game': {'videos': connection([dict(VIDEO, broadcastType='UPLOAD', id='7')])}}

    monkeypatch.setattr(gql, 'query', reply)
    router.run(['plugin://plugin.video.twitch/', '1', '?mode=channel_video_list&broadcast_type=upload&game=743'])
    (address, item, folder), = xbmcplugin.ITEMS
    assert folder and item.label == 'Next page'
    target = urlsplit(address)
    xbmcplugin.reset()
    router.run([target._replace(query='').geturl(), '1', '?' + target.query])
    (address, _, folder), = xbmcplugin.ITEMS
    assert not folder and 'video=7' in address and xbmcplugin.ENDED == [True]


def test_router_without_mode_is_the_main_menu():
    router.run(['plugin://plugin.video.twitch/', '1', ''])
    assert xbmcplugin.ENDED == [True] and len(xbmcplugin.ITEMS) == 7


def test_fork_search_bookmark_preserves_query_and_content():
    route, params = compat.translate({'mode': 'search_results', 'content': 'games', 'query': 'Chess & Co'})
    assert route == 'page'
    assert params['desc']['list'] == 'search_games'
    assert params['desc']['params'] == {'q': 'Chess & Co'}


def test_fork_game_search_bookmark_resumes_helix_pagination(monkeypatch, signed_in):
    calls = []

    def reply(url, headers, **kwargs):
        parts = urlsplit(url)
        assert parts.hostname == 'api.twitch.tv' and parts.path == '/helix/search/categories'
        assert headers['Authorization'] == 'Bearer tok'
        args = parse_qs(parts.query)
        assert args['query'] == ['Chess & Co'] and args['first'] == ['25']
        calls.append(args['after'][0])
        if calls[-1] == 'CURRENT':
            return {'data': [{'id': '1', 'name': 'Chess', 'box_art_url': 'https://img.example/chess.jpg'}],
                    'pagination': {'cursor': 'NEXT'}}
        return {'data': [{'id': '2', 'name': 'Go'}], 'pagination': {}}

    monkeypatch.setattr(http, 'request_json', reply)
    router.run(['plugin://plugin.video.twitch/', '1',
                '?mode=search_results&content=games&query=Chess+%26+Co&after=CURRENT'])
    assert calls == ['CURRENT']
    assert xbmcplugin.ENDED == [True]
    assert [li.label for _, li, _ in xbmcplugin.ITEMS][:1] == ['Chess']
    next_address = urlsplit(xbmcplugin.ITEMS[-1][0])
    xbmcplugin.reset()
    router.run([next_address._replace(query='').geturl(), '1', '?' + next_address.query])
    assert calls == ['CURRENT', 'NEXT']
    assert xbmcplugin.ENDED == [True]
    assert [li.label for _, li, _ in xbmcplugin.ITEMS] == ['Go']
    assert pages.searches() == ['Chess & Co']


def test_fork_id_url_bookmark_keeps_video_and_seek():
    assert compat.translate({
        'mode': 'search_results', 'content': 'id_url', 'query': 'https://www.twitch.tv/videos/42?t=1h2m3s',
    }) == ('lookup_video', {'video': '42', 'q': 'https://www.twitch.tv/videos/42?t=1h2m3s', 't': 3723})


def test_fork_play_ask_bookmark_keeps_quality_dialog():
    assert compat.translate({'mode': 'play', 'channel_name': 'Runner', 'ask': 'True'}) == \
        ('play', {'live': 'runner', 'quality': 'choose'})


def test_fork_video_lookup_lists_the_result_with_seek_and_remembers_it(monkeypatch):
    def query(text):
        assert 'video(id:"42")' in text
        return {'video': dict(VIDEO, id='42')}

    monkeypatch.setattr(gql, 'query', query)
    router.run(['plugin://plugin.video.twitch/', '1',
                '?mode=search_results&content=id_url&query=https%3A%2F%2Fwww.twitch.tv%2Fvideos%2F42%3Ft%3D3s'])
    assert xbmcplugin.ENDED == [True]
    assert xbmcplugin.ITEMS[0][0] == 'plugin://plugin.video.twitch/play/?video=42&t=3'
    assert pages.searches() == ['https://www.twitch.tv/videos/42?t=3s']


def test_fork_empty_game_results_offer_retry_without_adding_history(monkeypatch, english):
    english(30192)
    monkeypatch.setattr(gql, 'batch', lambda queries, **options: [{'searchCategories': connection([])}])
    router.run(['plugin://plugin.video.twitch/', '1', '?mode=search_results&content=games&query=missing'])
    assert xbmcplugin.ENDED == [True]
    assert [(address, li.label, folder) for address, li, folder in xbmcplugin.ITEMS] == [
        (router.url_for('refresh'), 'Refresh', False),
    ]
    assert not pages.searches()


@pytest.mark.parametrize('reply', [gql.GQLError('failed'), None, {}, [], {'video': None}, {'video': []}])
def test_fork_invalid_video_lookup_finishes_once_without_history(monkeypatch, reply):
    reads = []

    def query(text):
        reads.append(text)
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(gql, 'query', query)
    router.run(['plugin://plugin.video.twitch/', '1', '?mode=search_results&content=id_url&query=42'])
    assert len(reads) == 1 and 'video(id:"42")' in reads[0]
    assert xbmcplugin.ENDED == [True]
    assert not xbmcplugin.ITEMS and not pages.searches() and not xbmcplugin.RESOLVED


@pytest.mark.parametrize('mode', ['not_registered', 'collections'])
def test_unknown_or_removed_legacy_directory_reports_localized_failure(mode, english, no_network):
    english(30070)
    router.run(['plugin://plugin.video.twitch/', '1', '?mode=' + mode])
    assert xbmcplugin.ENDED == [False]
    assert not xbmcplugin.ITEMS
    title, message, *_ = xbmcgui.NOTIFICATIONS[0]
    assert title == 'Twitch' and message and not message.startswith('str')
