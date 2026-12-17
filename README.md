# Twitch on Kodi

![License](https://img.shields.io/badge/license-GPL--3.0--only-success.svg)

Watch Twitch live streams, past broadcasts, and clips in Kodi's video folders or the full-screen TV interface. This version requires **Kodi 21 (Omega) or newer** and InputStream Adaptive. InputStream FFmpeg Direct is optional for live streams.

## Sign in

Open **Twitch → Sign in**. On a phone or browser, scan the QR code or visit [twitch.tv/activate](https://www.twitch.tv/activate) and enter the code Kodi shows. Confirm in Twitch. No browser cookie, developer application, or manually copied token is needed. Use the same menu to switch accounts or sign out.

After upgrading from 3.x, sign in once through the new flow. The old credentials are not copied into the new account store. The add-on copies previous searches without deleting the old search databases. Local playback history is no longer shown or recorded; existing history files are not changed.

## Playback

Use **Play (choose quality)** in a stream, VOD, or clip's context menu to choose a rendition. Available renditions depend on Twitch, the broadcaster, your account, and the player's supported codecs. Signing in makes Twitch account benefits available to playback when your account has them.

## Development

The fork retains its deterministic package builder and publication channel. Run its existing regression suite with `python -m unittest discover`, and the v4 tests with `python -m pytest tests/v4`. These use Kodi stand-ins and do not replace playback and profile checks on a real Kodi client.

The v4 runtime is based on [anxdpanic/plugin.video.twitch at 28588c6](https://github.com/anxdpanic/plugin.video.twitch/tree/28588c6d9d08c0185256d03e4dfe6963e118f871). The fork retains its add-on ID and repository channel; no upstream publication workflows are used.

## Credits and license

Thanks to [the contributors](CONTRIBUTORS.md). GPL-3.0-only; see [LICENSE](LICENSE).
