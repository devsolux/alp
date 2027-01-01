"""Plain text from untrusted HTML, using only the standard library.

Mail and document bodies often arrive as HTML only. :func:`html_to_text`
keeps the readable text, drops scripts, styles and markup, and keeps block
boundaries as line breaks so the chunker still sees paragraphs. Gmail and
Outlook use it.
"""

from __future__ import annotations

import re
from html.parser import HTMLParser


class _HTMLTextExtractor(HTMLParser):
    """Strip HTML tags and return readable text using stdlib only.

    Skips <script>, <style> and <title> contents entirely so CSS rules and
    JS payloads don't pollute the text. Nothing else in a <head> has text, and
    HTML may leave out </head> and <body>, so the head itself is not skipped:
    its end could not be found. Inserts a newline at each block-level
    tag boundary so the downstream chunker still has paragraph-ish breaks
    to split on; without this, a single <div>-wrapped marketing email
    becomes one giant unsplittable chunk.
    """

    # Only tags that have an end tag: a void one (<meta>, <link>) would skip
    # the rest of the document.
    _SKIP_TAGS = {"script", "style", "title"}
    _BLOCK_TAGS = {
        "p",
        "div",
        "br",
        "li",
        "ul",
        "ol",
        "tr",
        "td",
        "table",
        "h1",
        "h2",
        "h3",
        "h4",
        "h5",
        "h6",
        "blockquote",
        "hr",
        "article",
        "section",
        "header",
        "footer",
        "pre",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth += 1
        elif tag in self._BLOCK_TAGS and self._skip_depth == 0:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0:
            self._parts.append(data)

    def get_text(self) -> str:
        text = "".join(self._parts)
        # Collapse runs of horizontal whitespace and excess blank lines so
        # the chunker sees clean paragraphs rather than walls of \n.
        text = re.sub(r"[ \t\r\f\v]+", " ", text)
        text = re.sub(r"\n[ \t]*", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()


def html_to_text(html: str) -> str:
    """Convert HTML to plain text. Malformed input returns best-effort output."""
    extractor = _HTMLTextExtractor()
    try:
        extractor.feed(html)
        extractor.close()
    except Exception:  # noqa: BLE001
        # Parser exceptions still leave partial output in self._parts.
        pass
    return extractor.get_text()


__all__ = ["html_to_text"]
