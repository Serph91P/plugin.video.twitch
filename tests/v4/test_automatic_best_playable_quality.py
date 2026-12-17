"""Quality ranking uses manifest metadata and labels, never opaque signed URIs."""
from pathlib import Path

import pytest

from resources.lib.twitch import quality

FIXTURES = Path(__file__).parents[1] / 'fixtures'


def test_irregular_metadata_ranks_deterministically_and_excludes_nonvideo():
    master = (FIXTURES / 'irregular_master.m3u8').read_text()
    urls = [item['url'] for item in quality.renditions(master)]
    assert urls == [item['url'] for item in quality.renditions(master)]
    assert quality.best_single_rendition(master, 'h264').endswith('/1080p60-missing-codecs/index.m3u8')
    assert not any('/audio/' in address for address in urls)
    assert urls.index('https://video.example/h264/720p60-high/index.m3u8') < urls.index(
        'https://video.example/h264/720p60-low/index.m3u8')


def variant(tag, label, address):
    return '\n'.join([f'#EXT-X-MEDIA:TYPE=VIDEO,GROUP-ID="item",NAME="{label}"',
                      f'#EXT-X-STREAM-INF:BANDWIDTH=200000,VIDEO="item"{tag}', address])


@pytest.mark.parametrize('label,tag,expected', [
    ('2160p60 HEVC', ',RESOLUTION=1280x720,CODECS="avc1.64002A,mp4a.40.2"', (720, 'H.264')),
    ('720p60', ',RESOLUTION=broken', (720, '')),
    ('1280x720', '', (720, '')),
    ('1080p60_hevc', '', (1080, 'HEVC')),
    ('1080p60', '', (1080, '')),
])
def test_manifest_metadata_takes_precedence_then_falls_back_to_label(label, tag, expected):
    uri = 'https://video.example/3840x2160/9999p/hevc/index.m3u8'
    item, = quality.renditions('#EXTM3U\n' + variant(tag, label, uri))
    assert (item['height'], item['codec']) == expected


def test_url_alone_is_not_resolution_or_codec_metadata():
    master = '#EXTM3U\n' + variant('', 'Opaque', 'https://example.invalid/3840x2160/9999p/hevc/index.m3u8')
    assert quality.renditions(master) == []


@pytest.mark.parametrize('opaque', ['951p', '2358p', '3840x2160', 'h265', 'hevc', 'hvc1', 'hev1'])
def test_opaque_url_markers_do_not_change_source_rank_or_codec(opaque):
    source = variant(',RESOLUTION=1664x936,CODECS="avc1.4D402A,mp4a.40.2"', 'Source',
                     f'https://video.example/{opaque}/source.m3u8')
    lower = variant(',RESOLUTION=852x480,CODECS="avc1.4D402A,mp4a.40.2"', '480p',
                    f'https://video.example/{opaque}/low.m3u8')
    master = '#EXTM3U\n' + source + '\n' + lower.replace('"item"', '"lower"')
    assert quality.best_single_rendition(master, 'h264') == f'https://video.example/{opaque}/source.m3u8'


def test_lower_hevc_with_imposing_url_does_not_outrank_source():
    master = (FIXTURES / 'enhanced_master.m3u8').read_text()
    master += '\n' + variant(',RESOLUTION=1280x720,CODECS="hvc1.1.6.L123.B0"', '720p60 HEVC',
                              'https://video.example/9999p/hevc.m3u8')
    assert quality.best_single_rendition(master, 'h265,h264').endswith('/hevc/1440p60/index.m3u8')
