"""Release notes contract tests."""

import unittest
import xml.etree.ElementTree as ET
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class ReleaseNewsContractTests(unittest.TestCase):
    def test_addon_news_matches_current_changelog(self):
        manifest = ET.parse(ROOT / 'addon.xml').getroot()
        news = manifest.findtext('.//news') or ''
        self.assertTrue(news)

        changelog = (ROOT / 'changelog.txt').read_text(encoding='utf-8')
        version, release_notes = changelog.split('\n\n', 1)[0].split('\n', 1)
        self.assertEqual(version, manifest.get('version'))

        actual = [line.strip() for line in news.splitlines() if line.strip()]
        expected = [
            line.strip() for line in release_notes.splitlines() if line.strip()
        ]
        self.assertEqual(actual, expected)
