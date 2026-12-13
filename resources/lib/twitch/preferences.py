# SPDX-License-Identifier: GPL-3.0-only
"""Per-channel playback quality defaults, preserving the previous fork's store for rollback."""
import xbmcgui

from . import kodi

STORE = 'quality-defaults.json'
OLD_TYPES = {'live': 'stream', 'video': 'video', 'clip': 'clip'}


def _valid(entry):
    return (isinstance(entry, dict) and isinstance(entry.get('name'), str) and
            isinstance(entry.get('quality'), str) and bool(entry['name'] and entry['quality']))


def _previous():
    previous = kodi.load_json('storage.json', {})
    groups = previous.get('qualities') if isinstance(previous, dict) else None
    if not isinstance(groups, dict):
        return {}
    result = {}
    for key, old in OLD_TYPES.items():
        stored = groups.get(old)
        if isinstance(stored, list):
            result[key] = {target: entry for row in stored if isinstance(row, dict)
                           for target, entry in row.items() if _valid(entry)}
    return result


def load():
    missing = object()
    data = kodi.load_json(STORE, missing)
    if data is missing:
        return _previous()
    if not isinstance(data, dict):
        return {}
    return {kind: {key: entry for key, entry in rows.items() if _valid(entry)}
            for kind, rows in data.items() if kind in OLD_TYPES and isinstance(rows, dict)}


def default(kind, login='', channel_id='', data=None):
    entries = (load() if data is None else data).get(kind, {})
    entry = entries.get(str(channel_id)) or entries.get((login or '').lower()) or {}
    return entry.get('quality')


def save(kind, key, name, preference):
    if kind not in OLD_TYPES or not key or not name or not preference:
        return False
    data = load()
    entries = data.setdefault(kind, {})
    value = {'name': name, 'quality': preference}
    if entries.get(key) == value:
        return False
    entries[key] = value
    kodi.save_json(STORE, data)
    return True


def remove(kind, clear=False):
    data = load()
    entries = data.get(kind)
    if not entries:
        return None
    dialog = xbmcgui.Dialog()
    if clear:
        if not dialog.yesno(kodi.string(30365), kodi.string(30338)):
            return None
        entries.clear()
        name = None
    else:
        keys = list(entries)
        picked = dialog.select(kodi.string(30362), ['%s [%s]' % (e['name'], e['quality']) for e in entries.values()])
        if not 0 <= picked < len(keys):
            return None
        name = entries.pop(keys[picked])['name']
    kodi.save_json(STORE, data)
    return name if name is not None else ''
