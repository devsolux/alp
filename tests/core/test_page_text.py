"""Tests for the language and texts of the pages Python renders."""

from __future__ import annotations

import re

import pytest

from alp.core import page_text
from alp.core.page_text import LANGUAGES, page_texts, preferred_language, result_page


@pytest.mark.parametrize(
    ("header", "language"),
    [
        ("it-IT, de-AT, fr-FR", "de"),
        ("es-MX", "es"),
        ("ar-EG", "ar"),
        ("tr-TR", "tr"),
        ("DE-de", "de"),
        ("zh-Hant-TW, fr-CA;q=0.5", "fr"),
        # The weight decides, not the position; equal weights keep their order.
        ("en;q=0.5, fr;q=0.9", "fr"),
        ("tr;q=0.8, de;q=0.8", "tr"),
        # Refused, wildcard and malformed entries are skipped.
        ("de;q=0, fr;q=0.1", "fr"),
        ("*, tr;q=0.2", "tr"),
        ("de_AT, ;;, de;q=9, en-, fr;q=x, ar;q=0.3", "ar"),
        ("it-IT, nl", "en"),
        ("english", "en"),
        ("", "en"),
        (None, "en"),
    ],
)
def test_the_header_decides_in_order_of_weight(
    header: str | None, language: str
) -> None:
    assert preferred_language(header) == language


def test_a_valid_choice_beats_the_header() -> None:
    assert preferred_language("de-DE", "en") == "en"
    assert preferred_language("de-DE", "ar") == "ar"


@pytest.mark.parametrize("choice", ["it", "system", "", "DE", "de-AT", None])
def test_an_invalid_choice_leaves_it_to_the_header(choice: str | None) -> None:
    assert preferred_language("tr-TR", choice) == "tr"


def test_every_page_text_exists_in_every_language_with_the_same_fields() -> None:
    for key, row in page_text._TEXTS.items():
        assert len(row) == len(LANGUAGES), key
        fields = [sorted(re.findall(r"\{\w+\}", text)) for text in row]
        assert all(text.strip() for text in row), key
        assert all(found == fields[0] for found in fields), key


def test_result_page_carries_language_and_direction() -> None:
    arabic = result_page("ar", "connected", "connected_text", ok=True, close_after=2)
    assert '<html lang="ar" dir="rtl">' in arabic
    assert page_texts("ar")["connected_text"] in arabic
    assert "window.close(),2000" in arabic
    spanish = result_page("es", "expired", "expired_text")
    assert '<html lang="es-ES" dir="ltr">' in spanish
    assert "window.close" not in spanish


def test_result_page_escapes_text_from_outside() -> None:
    page = result_page("de", "failed", "<script>alert(1)</script>")
    assert "<script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
