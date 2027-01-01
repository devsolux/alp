"""Tests for html_to_text: readable text from untrusted HTML mail bodies."""

from __future__ import annotations

import pytest

from alp.connectors.html_text import html_to_text


def test_html_to_text_strips_basic_tags() -> None:
    """html_to_text() removes tags but preserves visible text content."""
    html = (
        "<html><body><p>Hello <b>world</b>!</p><p>Second paragraph.</p></body></html>"
    )
    text = html_to_text(html)
    assert "Hello" in text
    assert "world" in text
    assert "Second paragraph" in text
    assert "<" not in text and ">" not in text


def test_html_to_text_drops_script_and_style() -> None:
    """Content inside <script>/<style>/<head> is stripped, not rendered."""
    html = """
    <html>
      <head><style>.foo { color: red; }</style><title>Ignore me</title></head>
      <body>
        <script>alert('xss')</script>
        <p>Visible content here.</p>
      </body>
    </html>
    """
    text = html_to_text(html)
    assert "Visible content here" in text
    assert "color: red" not in text
    assert "alert" not in text
    assert "Ignore me" not in text


def test_html_to_text_decodes_entities() -> None:
    """Named and numeric HTML entities are decoded to their characters."""
    html = "<p>Tom &amp; Jerry &mdash; 50&nbsp;cents</p>"
    text = html_to_text(html)
    assert "Tom & Jerry" in text
    assert "—" in text  # &mdash;
    assert "50" in text and "cents" in text


def test_html_to_text_inserts_paragraph_breaks() -> None:
    """Block-level tags produce newlines so the chunker sees structure."""
    html = "<div>line one</div><div>line two</div><div>line three</div>"
    text = html_to_text(html)
    # Each block produces at least one newline boundary.
    assert text.count("\n") >= 2


@pytest.mark.parametrize(
    "html",
    [
        '<html><head><meta charset="utf-8"></head><body><p>Invoice 42</p></body>',
        '<head><link rel="stylesheet" href="x"></head><body><p>Invoice 42</p></body>',
        "<html><head><title>T</title><body><p>Invoice 42</p></body></html>",
        "<html><head><title>T</title><p>Invoice 42</p></html>",
        '<link rel="stylesheet" href="x"><p>Invoice 42</p>',
    ],
    ids=["meta", "link", "no-head-end", "no-head-end-no-body", "link-in-body"],
)
def test_html_to_text_keeps_the_body_after_the_head(html: str) -> None:
    """Regression: <meta> and <link> have no end tag, so everything after one
    was skipped and most HTML mail was indexed as an empty message."""
    assert html_to_text(html) == "Invoice 42"
