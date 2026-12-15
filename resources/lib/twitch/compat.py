# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.twitch
"""The plugin addresses of earlier versions (plugin://plugin.video.twitch/?mode=...), translated to this one's.

Other add-ons play and list Twitch through them (Eventvods plays past broadcasts at a time with
?mode=play&video_id=...&seek_time=..., Rocket Beans plays and lists its channel by id), as do favourites,
.strm files and keymaps made with earlier versions. Channels named by id are looked up to their login."""
import re
from urllib.parse import parse_qs, urlsplit

from . import gql, lists

BROADCAST_TYPES = {'archive': 'ARCHIVE', 'highlight': 'HIGHLIGHT', 'upload': 'UPLOAD'}
SEARCH_LISTS = {'streams': 'search_streams', 'channels': 'search_channels', 'games': 'search_games'}
LIST_PAGES = {'following': 'following', 'followed': 'following', 'featured_streams': 'home', 'stream_list': 'home',
              'browse': 'home', 'games': 'categories'}  # old list modes -> this version's page


def login_of(params):
    """The channel's login from channel_name, else looked up from channel_id; '' when neither is given."""
    if params.get('channel_name'):
        return params['channel_name'].lower()
    if not params.get('channel_id'):
        return ''
    data = gql.query('query{user(id:%s){login}}' % lists.literal(params['channel_id']))
    user = data.get('user')
    if not user:
        raise gql.GQLError('no channel with id %s' % params['channel_id'])
    return user['login']


def _seconds(value):
    """seek_time as whole seconds; None for none, zero or a value that isn't a number."""
    try:
        seconds = int(float(value or 0))
    except ValueError:
        return None
    return seconds if seconds > 0 else None


def _play(params):
    """?mode=play: a past broadcast (video_id, at seek_time), a clip (slug) or a channel's live stream."""
    if params.get('video_id'):
        video_id = params['video_id'].lstrip('v')  # very old versions wrote 'v123'
        return 'play', {'video': video_id, 't': _seconds(params.get('seek_time'))}
    if params.get('slug'):
        return 'play', {'clip': params['slug']}
    return 'play', {'live': login_of(params)}


def _channel_page(params):
    """?mode=channel_videos: the channel's page."""
    if params.get('game'):
        return 'category_videos', {'game_id': params['game'], 'name': params.get('game_name')}
    login = login_of(params)
    return 'page', {'desc': {'page': 'channel', 'login': login, 'title': params.get('display_name') or login}}


def _channel_video_list(params):
    """?mode=channel_video_list: one kind of the channel's videos (the first, when several are named)."""
    first = (params.get('broadcast_type') or 'archive').split(',')[0].strip().lower()
    video_type = BROADCAST_TYPES.get(first, 'ARCHIVE')
    if params.get('game'):
        return _category_list('game_videos_by_type', params['game'], type=video_type)
    login = login_of(params)
    return 'page', {'desc': {'page': 'list', 'list': 'channel_videos', 'title': login,
                             'params': {'login': login, 'type': video_type}}}


def _clips_list(params):
    """?mode=clips_list: a channel's or category's clips."""
    if params.get('game_id'):
        return _category_list('game_clips', params['game_id'], period='ALL_TIME')
    if not (params.get('channel_id') or params.get('channel_name')):
        return '', {}
    login = login_of(params)
    return 'page', {'desc': {'page': 'list', 'list': 'channel_clips', 'title': login, 'params': {'login': login}}}


def _category_page(params):
    """?mode=game_streams (game) or ?mode=game_lists (game_name): the category's page."""
    game = params.get('game', '')
    if game.isascii() and game.isdecimal():
        return _category_list('game_streams', game)
    name = game or params.get('game_name') or ''
    if not name:
        return '', {}
    return 'page', {'desc': {'page': 'category', 'name': name, 'title': name}}


def _category_list(key, game_id, **params):
    return 'page', {'desc': {'page': 'list', 'list': key, 'params': dict(params, id=game_id)}}


def video_lookup(query):
    """The fork's video ID or Twitch video URL, with an optional start offset."""
    query = query.strip()
    if re.fullmatch(r'v?[0-9]+', query):
        return {'video': query.lstrip('v'), 'q': query}
    try:
        parsed = urlsplit(query)
        twitch = parsed.hostname in ('www.twitch.tv', 'twitch.tv')
    except ValueError:
        return {}
    if not twitch or parsed.scheme not in ('http', 'https'):
        return {}
    match = re.fullmatch(r'/(?:videos|[^/]+/v)/([0-9]+)/?', parsed.path)
    if not match:
        return {}
    offset = parse_qs(parsed.query).get('t', [''])[0]
    timecode = re.fullmatch(r'(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?', offset)
    seconds = (sum(int(n or 0) * unit for n, unit in zip(timecode.groups(), (3600, 60, 1)))
               if timecode else 0)
    return {'video': match[1], 'q': query, 't': seconds or None}


def _search_results(params):
    query = params.get('query', '')
    if query and params.get('content') == 'id_url':
        return 'lookup_video', video_lookup(query)
    key = SEARCH_LISTS.get(params.get('content'))
    if key and query:
        after = params.get('after')
        if after and after not in ('MA=', 'MA=='):
            shelf = {'list': key, 'params': {'q': query}, 'title': query}
            return 'shelf', {'shelf': shelf, 'cursor': lists.HELIX_CURSOR + after}
        return 'page', {'desc': {'page': 'list', 'list': key, 'params': {'q': query}, 'title': query}}
    return 'search_list', {}


def _search(params):
    return _search_results(params) if params.get('query') else ('search_list', {})


def _edit_quality(params):
    kind = params.get('content_type') or params.get('list_type')
    kind = 'live' if kind == 'stream' else kind
    if kind not in ('live', 'video', 'clip'):
        return '', {}
    if params.get('list_name') == 'qualities':
        return 'remove_quality', {'kind': kind, 'clear': 'true'}
    if params.get('remove', '').lower() == 'true':
        return 'remove_quality', {'kind': kind}
    identifier = params.get({'live': 'name', 'video': 'video_id', 'clip': 'clip_id'}[kind])
    return 'save_quality', {kind: identifier, 'login': params.get('name'), 'name': params.get('name'),
                            'channel_id': params.get('target_id')}


MODES = {
    'play': _play,
    'channel_videos': _channel_page,
    'channel_video_list': _channel_video_list,
    'clips_list': _clips_list,
    'game_streams': _category_page,
    'game_lists': _category_page,
    'search': _search,
    'search_results': _search_results,
    'list_search': _search,
    'new_search': lambda params: ('search', {'content': params.get('content')}),
    'settings': lambda params: ('settings', {}),
    'refresh': lambda params: ('refresh', {}),
    'edit_qualities': _edit_quality,
    'clear_list': lambda params: _edit_quality(params) if params.get('list_name') == 'qualities' else ('', {}),
    'device_auth': lambda params: ('sign_in', {}),
    'device_auth_disconnect': lambda params: ('sign_out', {}),
    'revoke_token': lambda params: ('sign_out', {}),
}
LEGACY_MAIN = {'main', 'reset_cache', 'get_token_url', 'maintain', 'watch_history',
               'clear_watch_history', 'update_token'}


def translate(params):
    """(route, params) of this version for an earlier version's ?mode=... parameters. Modes with no
    counterpart (cache, token and quality maintenance) open the main menu."""
    mode = params.get('mode') or ''
    if mode in LIST_PAGES:
        return 'page', {'desc': {'page': LIST_PAGES[mode]}}
    handler = MODES.get(mode)
    if not handler:
        return ('', {}) if mode in LEGACY_MAIN or not mode else ('unknown', {})
    route, args = handler(params)
    if route == 'play':
        if params.get('ask', '').lower() == 'true':
            args['quality'] = 'choose'
        elif params.get('quality'):
            args['quality'] = params['quality']
    return route, args
