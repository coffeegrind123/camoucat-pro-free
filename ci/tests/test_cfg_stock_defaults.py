"""Prefs camoucat.cfg must leave at Firefox's own value, because a page can tell."""

import re
from pathlib import Path

CFG = Path(__file__).resolve().parents[2] / "browser" / "settings" / "camoucat.cfg"


def test_reader_parse_on_load_stays_at_stock():
    # Stock Firefox checks every page for Reader View after its first paint, and
    # the check defines DOMRectList and HTMLParagraphElement on the page's
    # window. With it off, a page that lists its window's names finds another
    # order than in stock.
    assert not re.search(r"""[pP]ref\(\s*["']reader\.parse-on-load\.enabled["']""", CFG.read_text())


def test_streaming_upload_stays_at_stock():
    # fetch-streaming-upload-rollout (release >= 159) is no longer served:
    # absent from Remote Settings and from Experimenter's live list on
    # 2026-12-20, and disable-fetch-streaming-upload-162 turns it off on 162.
    # Stock 159.0.1 release then has no Request.body or Request.duplex.
    assert not re.search(r'Pref\("dom\.fetch\.streaming_upload"', CFG.read_text())
