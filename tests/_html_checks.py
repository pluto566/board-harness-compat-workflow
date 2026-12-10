"""Shared structural validation for offline HTML reports."""

from __future__ import annotations

import unittest

from html.parser import HTMLParser


_VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})


class _HTMLStructureValidator(HTMLParser):
    """Lightweight HTML5 structural and zero-external-asset validator."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[str] = []
        self.errors: list[str] = []
        self.external_refs: list[str] = []
        self.viewer_json_chunks: list[str] = []
        self._in_viewer_json = False
        self._in_raw_tag: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in ("script", "link", "img", "iframe"):
            for key in ("src", "href"):
                val = attr_map.get(key, "").strip()
                if val and (val.startswith(("http://", "https://", "//")) or "cdn" in val.lower()):
                    self.external_refs.append(f"<{t} {key}={val!r}>")
        if t == "script" and attr_map.get("id") == "viewer-data":
            self._in_viewer_json = True
        if t in ("script", "style"):
            self._in_raw_tag = t
        if t not in _VOID_TAGS:
            self.stack.append(t)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t == "script" and self._in_viewer_json:
            self._in_viewer_json = False
        if t == self._in_raw_tag:
            self._in_raw_tag = None
        if t in _VOID_TAGS:
            return
        if not self.stack or self.stack[-1] != t:
            self.errors.append(f"Mismatched closing tag </{t}> (stack tail: {self.stack[-3:]})")
            return
        self.stack.pop()

    def handle_data(self, data: str) -> None:
        if self._in_viewer_json:
            self.viewer_json_chunks.append(data)
        if self._in_raw_tag == "style" and "@import" in data.lower() and "http" in data.lower():
            self.external_refs.append("CSS @import external URL")


def _assert_valid_offline_html(tc: unittest.TestCase, html_text: str) -> _HTMLStructureValidator:
    tc.assertTrue(html_text.lstrip().startswith("<!DOCTYPE html>"))
    validator = _HTMLStructureValidator()
    validator.feed(html_text)
    validator.close()
    tc.assertEqual(validator.errors, [], f"HTML structure errors: {validator.errors}")
    tc.assertEqual(validator.stack, [], f"Unclosed HTML tags: {validator.stack}")
    tc.assertEqual(validator.external_refs, [], f"External asset references found: {validator.external_refs}")
    for forbidden in ("cdnjs.", "unpkg.com", "jsdelivr", "fonts.googleapis.com"):
        tc.assertNotIn(forbidden, html_text.lower())
    return validator
