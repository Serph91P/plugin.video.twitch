# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.twitch
"""Play (choose quality): the renditions Twitch offers for a stream, video or clip, listed for the viewer to pick
one, whatever the player setting. A live stream or past broadcast is then played from that rendition's own
playlist (which either inputstream add-on plays as it is), a clip from that rendition's file."""
import xbmcgui

from . import hls, kodi, playback

CODEC_NAMES = (('av01', 'AV1'), ('hvc1', 'HEVC'), ('hev1', 'HEVC'), ('avc1', 'H.264'))
SOURCE_GROUP = 'chunked'  # Twitch's name for the rendition that is the broadcaster's own


class Cancelled(Exception):
    """The viewer closed the quality list without picking one."""


def _codec(codecs):
    """'H.264', 'HEVC' or 'AV1', from a rendition's CODECS."""
    return next((name for prefix, name in CODEC_NAMES if prefix in codecs), '')


def _rendition(info, names, url):
    """A rendition from its #EXT-X-STREAM-INF attributes, the names of the video groups, and its address."""
    group = info.get('VIDEO', '')
    height = int((info.get('RESOLUTION') or 'x0').split('x')[-1] or 0)
    return {'name': names.get(group) or group, 'height': height, 'fps': float(info.get('FRAME-RATE') or 0),
            'bandwidth': int(info.get('BANDWIDTH') or 0), 'codec': _codec(info.get('CODECS', '')),
            'source': group == SOURCE_GROUP, 'url': url}


def renditions(master):
    """The video renditions of a master playlist, best first: [{'name', 'height', 'fps', 'bandwidth', 'codec',
    'source', 'url'}]. Audio-only ones (no resolution) are left out."""
    names = {group.get('GROUP-ID', ''): group.get('NAME', '') for group in map(hls.unquoted, hls.media(master))}
    found = [_rendition(info, names, url) for info, url in
             ((hls.unquoted(attrs), url) for attrs, url in hls.variants(master)) if info.get('RESOLUTION')]
    return sorted(found, key=lambda r: (r['height'], r['fps'], r['bandwidth']), reverse=True)


def _megabits(bandwidth):
    return '%.1f Mbps' % (bandwidth / 1e6)


def label(rendition):
    """'1080p60 (source) • HEVC • 8.0 Mbps' for the quality list. Twitch names live sources '1440p60 (source)'
    itself, but not every source."""
    source = rendition['source'] and 'source' not in rendition['name'].lower()
    name = rendition['name'] + (' (%s)' % kodi.string(30122) if source else '')
    parts = [name, rendition.get('codec'), _megabits(rendition['bandwidth']) if rendition.get('bandwidth') else '']
    return ' • '.join(p for p in parts if p)


def _pick(options):
    """The option the viewer picks from the list; raises Cancelled when they close it."""
    picked = xbmcgui.Dialog().select(kodi.string(30121), [label(o) for o in options])
    if picked < 0:
        raise Cancelled()
    return options[picked]


def _preferred(options, preference):
    """The viewer's choice or an older bookmark's quality name, when it is offered."""
    if not options:
        return None
    if preference == 'choose':
        return _pick(options)
    name = preference.casefold()
    return next((option for option in options if name in option['name'].casefold()
                 or (name == 'source' and option.get('source'))), None)


def choose_from(master, preference='choose'):
    """The chosen rendition's address, or None when no rendition matches."""
    options = renditions(master)
    selected = _preferred(options, preference)
    return selected['url'] if selected else None


def _clip_option(quality, url):
    """A clip file as a rendition: '1080p60' and its signed address."""
    height = int(quality.get('quality') or 0)
    fps = int(float(quality.get('frameRate') or 0))
    return {'name': '%dp%s' % (height, fps if fps > 30 else ''), 'height': height, 'fps': fps, 'bandwidth': 0,
            'codec': '', 'source': False, 'url': url}


def choose_clip(slug, preference='choose'):
    """The named or chosen clip quality, falling back to the best file when no name matches."""
    options = [_clip_option(q, url) for q, url in playback.clip_files(slug)]
    return (_preferred(options, preference) or options[0])['url']
