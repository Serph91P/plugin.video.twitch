# SPDX-License-Identifier: GPL-3.0-only
# Copyright (C) 2026 plugin.video.twitch
"""Ending playback of a live stream that has ended (the add-on's background service).

When a broadcaster ends a stream, Twitch's playlist stops growing. InputStream FFmpeg Direct (and at times
Adaptive) then waits for more of it for good, showing "Buffering..." instead of going back to the menu. The
plugin names the channel it starts playing (announce); the service checks every CHECK seconds whether that
channel is still live, and stops playback once Twitch says it is offline on OFFLINE_CHECKS checks in a row
and the position hasn't moved since the last check while not paused. A viewer behind live (FFmpeg Direct's
timeshift) keeps watching what is buffered until it runs out."""
import json
import time

import xbmc
import xbmcaddon
import xbmcgui

from . import auth, gql, http, kodi, lists, players

PROPERTY = 'twitch.live'  # home-window property: the channel the plugin just started playing
CHECK = 20  # seconds between checks while a live stream plays
OFFLINE_CHECKS = 2  # checks in a row that must find the channel offline
STALLED = 2.0  # seconds: moving less than this between checks counts as not playing
LOOKUP_ERRORS = (gql.GQLError, http.HTTPError, auth.AuthError)
ANNOUNCEMENT_WINDOW = 30  # only for matching a new start to a recent plugin resolution
STARTUP_TICK = 0.25
ERROR_DIALOG = 'Window.IsActive(12002)'


def announce(login, name, path='', retry='', startup_retry=False, origin=''):
    """From the plugin, as it resolves a live stream: the service watches this channel once it plays. `path`
    is the address Kodi is handed (a local rewritten playlist, see manifests, or Twitch's own)."""
    xbmcgui.Window(10000).setProperty(PROPERTY, json.dumps({
        'login': login.lower(), 'name': name or login, 'path': path, 'retry': retry,
        'startup_retry': startup_retry, 'origin': origin, 'announced_at': time.monotonic(),
    }))


def _announced(take=True):
    """Read the most recent resolution; consume it unless explicitly peeking."""
    window = xbmcgui.Window(10000)
    raw = window.getProperty(PROPERTY)
    if take:
        window.clearProperty(PROPERTY)
    try:
        return json.loads(raw) if raw else None
    except ValueError:
        return None


def is_live(login):
    """True or False as Twitch says; None when it couldn't be asked (then nothing is decided)."""
    try:
        data = gql.query('query{user(login:%s){stream{id}}}' % lists.literal(login))
    except LOOKUP_ERRORS as exc:
        kodi.log('live check for %s failed: %s' % (login, exc))
        return None
    return bool((data.get('user') or {}).get('stream'))


def _adaptive_manifest_error(heading, message):
    try:
        localized = xbmcaddon.Addon(players.ADAPTIVE).getLocalizedString
    except RuntimeError:
        return False
    if heading != localized(30300):
        return False
    detail = localized(30307)
    # Adaptive expands a localized template with an optional error-details section.
    text = localized(30301).replace('{error-details}', detail).replace('{', '').replace('}', '')
    return bool(detail and text) and text.replace('[CR]', '\n') == message.replace('[CR]', '\n')


class Watch:
    """What is known about the live stream being watched, check after check."""

    def __init__(self, login, name, path='', retry=''):
        self.login = login
        self.name = name
        self.path = path  # the address Kodi plays it from
        self.retry = retry
        self.offline = 0  # checks in a row that found the channel offline
        self.position = None  # where playback was at the last check

    def note(self, live, position, paused):
        """Take one check's findings; True when playback should be stopped: the channel is offline (on enough
        checks in a row) and playback is stuck."""
        if live is True:
            self.offline = 0
        elif live is False:
            self.offline += 1
        stuck = (not paused and self.position is not None and position - self.position < STALLED)
        self.position = position
        return self.offline >= OFFLINE_CHECKS and stuck


class LivePlayer(xbmc.Player):
    """Follows Kodi's player: starts a Watch when a live stream the plugin announced starts playing."""

    def __init__(self):
        super().__init__()
        self.watch = None
        self.starting = None
        self.startup_error = None

    def onPlayBackStarted(self):  # noqa: N802
        self.watch = self.starting = None
        self.startup_error = None
        channel = _announced(take=False)
        if (channel and (path := self._opening_path()) and path in (channel['path'], channel['origin'])
                and time.monotonic() - channel['announced_at'] < ANNOUNCEMENT_WINDOW):
            self.starting = channel
            xbmcgui.Window(10000).clearProperty(PROPERTY)

    def _opening_path(self):
        try:
            playing = self.getPlayingFile()
        except RuntimeError:
            playing = ''
        # The GUI current item can still have the original plugin path when input open already failed.
        return playing or xbmc.getInfoLabel('Player.FilenameAndPath')

    def onAVStarted(self):  # noqa: N802 (Kodi API)
        players.note_decoder(self)
        channel = self.starting or _announced()
        self.starting = None
        self.startup_error = None
        watch = Watch(channel['login'], channel['name'], channel.get('path', ''), channel.get('retry', '')) \
            if channel else None
        self.watch = watch if watch and self._playing(watch) else None
        if self.watch:
            kodi.log('watching %s for the end of its stream' % self.watch.login)

    def onPlayBackStopped(self):  # noqa: N802
        # Kodi can deliver Stop while its core error dialog is visible, before the next service poll.
        if self.starting and not self.isPlaying():
            self.check_startup_failure(stopped=True)
        pending, self.starting = self.starting, None
        error, self.startup_error = self.startup_error, None
        self.watch = None
        if pending and error and not self.isPlaying():
            self._retry_startup(pending)

    def onPlayBackEnded(self):  # noqa: N802
        self.starting = self.watch = None
        self.startup_error = None

    def onPlayBackError(self):  # noqa: N802 (Kodi API)
        watch, self.watch = self.watch, None
        pending, self.starting = self.starting, None
        self.startup_error = None
        if pending and pending['startup_retry']:
            self._retry_startup(pending)
        elif watch and watch.retry:
            self.play(watch.retry)

    def _retry_startup(self, pending):
        if self._opening_path() in ('', pending['path'], pending['origin']) and not _announced(take=False):
            self.play(pending['retry'])

    def check_startup_failure(self, *, stopped=False):
        pending = self.starting
        if (not pending or not pending['startup_retry'] or self.startup_error == 'core'
                or not xbmc.getCondVisibility(ERROR_DIALOG)):
            return

        path = self._opening_path()
        if path not in ('', pending['path'], pending['origin']):
            return
        heading = xbmc.getInfoLabel('Control.GetLabel(1)')
        message = xbmc.getInfoLabel('Control.GetLabel(9)')
        if not heading or not message:
            return
        if heading == xbmc.getLocalizedString(16026) and message == xbmc.getLocalizedString(16027):
            # The core can clear the path before showing this error; the start was already bound.
            error = 'core'
        elif not stopped and path and not self.startup_error and _adaptive_manifest_error(heading, message):
            # Piers' Adaptive modal blocks input-open. Closing it lets Kodi report the failure/stop.
            error = 'adaptive'
        else:
            return
        if self.starting is pending and not _announced(take=False):
            self.startup_error = error
            xbmc.executebuiltin('Dialog.Close(12002)')

    def _playing(self, watch):
        """Whether what plays is the watched stream: the address the plugin handed Kodi, or the channel's own
        live playlist (usher's .../hls/<login>.m3u8)."""
        try:
            playing = self.getPlayingFile()
        except RuntimeError:
            return False
        return bool(watch.path) and playing == watch.path or '/hls/%s.m3u8' % watch.login in playing

    def _position(self):
        try:
            return self.getTime()
        except RuntimeError:
            return 0.0

    def check(self):
        """One check of the watched stream; stops playback, saying why, when it has ended."""
        watch = self.watch
        if not watch or not self._playing(watch):
            return
        paused = xbmc.getCondVisibility('Player.Paused')
        if watch.note(is_live(watch.login), self._position(), paused):
            kodi.log('%s is offline and playback stalled: stopping' % watch.login)
            self.watch = None
            self.stop()
            xbmcgui.Dialog().notification(kodi.ADDON.getAddonInfo('name'), kodi.formatted(30115, watch.name),
                                          xbmcgui.NOTIFICATION_INFO, 5000)


def run(monitor=None):
    """The service: check the watched stream every CHECK seconds until Kodi closes (`monitor`, a
    xbmc.Monitor, says when)."""
    player = LivePlayer()
    monitor = monitor or xbmc.Monitor()
    next_check = time.monotonic() + CHECK
    while not monitor.waitForAbort(STARTUP_TICK):
        player.check_startup_failure()
        if time.monotonic() >= next_check:
            player.check()
            next_check = time.monotonic() + CHECK
