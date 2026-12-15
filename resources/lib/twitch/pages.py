# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.twitch
"""The add-on's pages as shelves (rows of items), shared by the plugin listings and the TV interface.

A page is described by a dict, {'page': 'home'} or {'page': 'channel', 'login': ...}, so it can travel in a
plugin URL. Loading it runs the first batch of every GraphQL shelf, and the page's own details, in one
request; the followed-channel shelves come from Helix on their own.

What Twitch answered is cached briefly (PAGE_TTL), per account, so coming back to a listing doesn't fetch
it again; the shelf titles are worded afresh each time, so a language change shows at once."""
import json
import sqlite3
from contextlib import closing
from pathlib import Path

from . import auth, gql, http, kodi, lists, parser

PAGE_TTL = 120  # seconds: back to a listing within this time shows it as it was
SEARCH_HISTORY = 25  # past searches kept by default
STATE = 'state.json'

# page -> [(list key, keys of the page's description passed on to the list, title string id, round pictures)]
# A key 'list:TYPE' passes TYPE as the list's 'type' parameter.
SHELVES = {
    'home': [('followed_live', (), 30010, False), ('top_streams', (), 30011, False), ('top_games', (), 30012, False)],
    'following': [('followed_live', (), 30013, False), ('follows', (), 30015, True),
                  ('followed_games', (), 30016, False)],
    'categories': [('top_games', (), 30012, False)],
    'category': [('game_streams', ('name',), 30018, False), ('game_clips', ('name',), 30019, False),
                 ('game_videos', ('name',), 30020, False)],
    'channel': [('channel_live', ('login',), 30021, False), ('channel_schedule', ('login',), 30103, False),
                ('channel_videos:ARCHIVE', ('login',), 30022, False),
                ('channel_videos:HIGHLIGHT', ('login',), 30023, False),
                ('channel_videos:UPLOAD', ('login',), 30024, False), ('channel_clips', ('login',), 30025, False)],
    'search': [('search_streams', ('q',), 30018, False), ('search_channels', ('q',), 30015, True),
               ('search_games', ('q',), 30003, False)],
}
TITLES = {'home': 30001, 'following': 30002, 'categories': 30003}  # pages whose title isn't in the description
SHELF_ERRORS = (http.HTTPError, auth.AuthError, gql.GQLError)
SEARCH_ERRORS = SHELF_ERRORS + (ValueError,)


# What a page has
def _split_key(key):
    """'channel_videos:ARCHIVE' -> ('channel_videos', {'type': 'ARCHIVE'})."""
    name, _, video_type = key.partition(':')
    return name, ({'type': video_type} if video_type else {})


def _list_page_spec(desc):
    """The one shelf of a 'list' page (a single list opened on its own)."""
    return [{'list': desc['list'], 'params': desc.get('params') or {}, 'title': desc.get('title') or '',
             'avatars': bool(desc.get('avatars'))}]


def shelf_specs(desc):
    """The shelves a page has: [{'list', 'params', 'title', 'avatars'}], leaving out the ones that need an
    account while signed out."""
    if desc['page'] == 'list':
        return _list_page_spec(desc)
    specs = []
    for key, wanted, title_id, avatars in SHELVES.get(desc['page'], []):
        name, params = _split_key(key)
        if lists.get(name).signed_in and not auth.signed_in():
            continue
        params.update({k: desc[k] for k in wanted})
        specs.append({'list': name, 'params': params, 'title': kodi.string(title_id), 'avatars': avatars})
    return specs


def title_of(desc):
    """The page's title: worded by the add-on for the main pages, else the name it was opened with."""
    if desc['page'] in TITLES:
        return kodi.string(TITLES[desc['page']])
    return desc.get('title') or desc.get('q') or desc.get('login') or desc.get('name') or ''


def empty_message(desc):
    """What a page with nothing on it says: the personal page needs an account."""
    if desc['page'] == 'following' and not auth.signed_in():
        return kodi.string(30017)
    return kodi.string(30027)


# The page's own details (a channel's or a category's)
def _header_query(desc):
    """The query for the page's own details; None for pages that have none."""
    if desc['page'] == 'channel':
        return 'query{user(login:%s){%s}}' % (lists.literal(desc['login']), lists.USER)
    if desc['page'] == 'category':
        return 'query{game(name:%s){%s}}' % (lists.literal(desc['name']), lists.GAME)
    return None


def _read_header(desc, data):
    """The page's own details as an item, from the reply to _header_query; None when Twitch has none."""
    if desc['page'] == 'channel' and data.get('user'):
        return parser.channel(data['user'])
    if desc['page'] == 'category' and data.get('game'):
        return parser.category(data['game'])
    return None


# Fetching
def _fetch_batched(desc, specs):
    """The first batches of the GraphQL shelves, and the page header, in one request:
    ({shelf index: [items, cursor]}, header item or None)."""
    indexing = [lists.get(spec['list']) for spec in specs]
    indexes = [i for i, adapter in enumerate(indexing) if adapter.batched
               and not (isinstance(adapter, lists.SearchList) and lists.uses_helix_search())]
    queries = [lists.get(specs[i]['list']).query(specs[i]['params']) for i in indexes]
    header_query = _header_query(desc)
    if header_query:
        queries.append(header_query)
    search_only = bool(indexes) and not header_query and all(isinstance(indexing[i], lists.SearchList) for i in indexes)
    try:
        batch_options = {'anonymous': True, 'timeout': lists.SEARCH_TIMEOUT} if search_only else {}
        replies = gql.batch([(text, None) for text in queries], **batch_options)
    except SEARCH_ERRORS:
        if not search_only or not auth.signed_in():
            raise
        return {i: _fetch_alone(specs[i], helix_search=True) for i in indexes}, None
    results = {i: list(lists.get(specs[i]['list']).read(data)) for i, data in zip(indexes, replies)}
    if search_only and auth.signed_in():
        for i, (items, _) in results.items():
            if not items:
                results[i] = _fetch_alone(specs[i], helix_search=True)
    return results, _read_header(desc, replies[-1]) if header_query else None


def _fetch_alone(spec, helix_search=False):
    """A shelf fetched on its own (the followed channels, from Helix). If it fails, it is left empty so the
    rest of the page still shows."""
    try:
        adapter = lists.get(spec['list'])
        fetch = adapter.fetch_helix if helix_search else adapter.fetch
        return list(fetch(spec['params']))
    except SHELF_ERRORS as exc:
        kodi.log('shelf %s failed: %s' % (spec['list'], exc))
        return [[], None]


def _fetch(desc, specs):
    """{'batches': [[items, cursor] per shelf], 'header': item or None}: what Twitch has for the page."""
    if not specs:
        return {'batches': [], 'header': None}
    results, header = _fetch_batched(desc, specs)
    batches = [results[i] if i in results else _fetch_alone(spec) for i, spec in enumerate(specs)]
    return {'batches': batches, 'header': header}


def _cache_key(*parts):
    """A cache key of the active account and the lists' language (pages differ with either) and the parts
    given."""
    return '%s:%s:%s' % (auth.active_account()[0] or 'guest', lists.language() or lists.ALL_LANGUAGES,
                         json.dumps(parts, sort_keys=True))


def _cached_fetch(desc, specs, use_cache):
    """_fetch, from the cache when it was done within PAGE_TTL for the same account and shelves."""
    search_helix = lists.uses_helix_search() and any(isinstance(lists.get(s['list']), lists.SearchList) for s in specs)
    key = _cache_key('page', desc, [s['list'] for s in specs], search_helix)
    fetched = kodi.Cache.get(key, PAGE_TTL) if use_cache else None
    if fetched is None:
        fetched = _fetch(desc, specs)
        if not any(isinstance(lists.get(s['list']), lists.SearchList) for s in specs) or any(
            items for items, _ in fetched['batches']
        ):
            kodi.Cache.set(key, fetched)
    return fetched


def _filled_shelves(specs, batches):
    """The shelves with their first batch, leaving out the empty ones."""
    shelves = [dict(spec, items=items, cursor=cursor) for spec, (items, cursor) in zip(specs, batches)]
    return [s for s in shelves if s['items'] or (s['list'] == 'game_videos_by_type' and s['cursor'])]


def load(desc, use_cache=True):
    """{'title', 'shelves': [{'list', 'params', 'title', 'avatars', 'items', 'cursor'}], 'header', 'message'};
    `message` says why a page is empty, and is '' when it isn't."""
    specs = shelf_specs(desc)
    fetched = _cached_fetch(desc, specs, use_cache)
    shelves = _filled_shelves(specs, fetched['batches'])
    return {'title': title_of(desc), 'shelves': shelves, 'header': fetched['header'],
            'message': '' if shelves else empty_message(desc)}


def _fetch_more(shelf, cursor):
    """The batch after `cursor`; its cursor is None when Twitch hands back the same one (the list has ended)."""
    items, next_cursor = lists.get(shelf['list']).fetch(shelf['params'], after=cursor)
    return items, next_cursor if next_cursor != cursor else None


def more(shelf, cursor):
    """The next batch of a shelf: (items, cursor of the batch after it or None), cached like pages."""
    search_helix = not cursor and isinstance(lists.get(shelf['list']), lists.SearchList) and lists.uses_helix_search()
    key = _cache_key('more', shelf['list'], shelf['params'], cursor, bool(search_helix))
    cached = kodi.Cache.get(key, PAGE_TTL)
    if cached is not None:
        return cached[0], cached[1]
    items, next_cursor = _fetch_more(shelf, cursor)
    kodi.Cache.set(key, [items, next_cursor])
    return items, next_cursor


# Search history, newest first
def _state():
    state = kodi.load_json(STATE, {})
    if not state.get('fork_search_imported'):
        _import_fork_searches(state)
    return state


def _import_fork_searches(state):
    """Copy the fork's searches as text; leave the old databases usable for rollback."""
    folder = Path(kodi.PROFILE) / 'search'
    rows = []
    found = False
    try:
        for kind in ('streams', 'channels', 'games', 'id_url'):
            path = folder / (kind + '_search.sqlite')
            if not path.is_file():
                continue
            found = True
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                rows.extend(db.execute('SELECT value, time FROM search_history_01'))
        if not found:
            return
        history = list(state.get('search_history', []))
        seen = {query.casefold() for query in history}
        for value, _ in sorted(rows, key=lambda row: str(row[1] or ''), reverse=True):
            if isinstance(value, str) and value and value.casefold() not in seen:
                history.append(value)
                seen.add(value.casefold())
        imported = dict(state, search_history=history, fork_search_imported=True)
        kodi.save_json(STATE, imported)
    except (OSError, sqlite3.Error):
        kodi.log('Could not import the previous search history; will retry.')
        return
    state.update(imported)


def _save_history(history):
    state = _state()
    state['search_history'] = history
    kodi.save_json(STATE, state)


def searches():
    limit = _search_limit()
    return _state().get('search_history', [])[:limit] if limit else []


def _search_limit():
    try:
        return max(0, min(200, int(kodi.setting_string('search_history_size') or SEARCH_HISTORY)))
    except ValueError:
        return SEARCH_HISTORY


def remember_search(query):
    """Put a search at the top of the history, respecting the configured retention limit."""
    limit = _search_limit()
    if limit:
        state = _state()
        history = [q for q in state.get('search_history', []) if q.casefold() != query.casefold()]
        state['search_history'] = [query] + history[:limit - 1]
        kodi.save_json(STATE, state)


def forget_search(query):
    state = _state()
    state['search_history'] = [q for q in state.get('search_history', []) if q != query]
    kodi.save_json(STATE, state)


def clear_searches():
    _save_history([])
