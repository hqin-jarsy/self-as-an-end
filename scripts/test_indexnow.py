#!/usr/bin/env python3
"""Unit tests for IndexNow key verification file and URL selection."""
from __future__ import annotations

import unittest

from push_indexnow import (
    HOST,
    INDEXNOW_KEY,
    KEY_FILE,
    KEY_LOCATION,
    build_payload,
    load_allowed_urls,
    relpath_to_canonical_url,
)


class IndexNowTests(unittest.TestCase):
    def test_key_file_exists_and_matches_protocol(self) -> None:
        self.assertTrue(KEY_FILE.is_file())
        self.assertRegex(INDEXNOW_KEY, r"^[0-9a-f]{32}$")
        self.assertEqual(KEY_FILE.read_text(encoding="utf-8").strip(), INDEXNOW_KEY)
        self.assertEqual(KEY_LOCATION, f"https://{HOST}/{INDEXNOW_KEY}.txt")

    def test_allowed_urls_cover_english_and_chinese_pages(self) -> None:
        urls = set(load_allowed_urls())
        self.assertGreater(len(urls), 1300)
        self.assertIn("https://self-as-an-end.net/", urls)
        self.assertIn("https://self-as-an-end.net/zh/", urls)

    def test_relpath_to_canonical_and_payload_shape(self) -> None:
        self.assertEqual(relpath_to_canonical_url("index.html"), "https://self-as-an-end.net/")
        self.assertEqual(relpath_to_canonical_url("zh/index.html"), "https://self-as-an-end.net/zh/")
        self.assertIsNone(relpath_to_canonical_url("style.css"))
        payload = build_payload(["https://self-as-an-end.net/"])
        self.assertEqual(payload["host"], "self-as-an-end.net")
        self.assertEqual(payload["key"], INDEXNOW_KEY)
        self.assertEqual(payload["keyLocation"], KEY_LOCATION)
        self.assertEqual(payload["urlList"], ["https://self-as-an-end.net/"])


if __name__ == "__main__":
    unittest.main()
