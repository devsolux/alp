"""Tests for the shared inbound sender check (alp.channels.allowlist)."""

from __future__ import annotations

import logging
import tomllib
from types import SimpleNamespace

import pytest

from alp.channels.allowlist import (
    allowed_senders,
    check_sender,
    normalize_sender,
)
from alp.core.config import ChannelConfig, detect_hardware, generate_default_toml


def _config(channel: str, entries) -> SimpleNamespace:
    return SimpleNamespace(**{channel: SimpleNamespace(allowed_senders=entries)})


class TestNormalizeSender:
    @pytest.mark.parametrize(
        ("channel", "sender", "expected"),
        [
            # Phone numbers become E.164.
            ("twilio", "+1 (555) 123-4567", "+15551234567"),
            ("twilio", "whatsapp:+15551234567", "+15551234567"),
            ("twilio", "WhatsApp:+15551234567", "+15551234567"),
            # The WhatsApp Cloud API sends the number without "+".
            ("whatsapp", "15551234567", "+15551234567"),
            # Baileys sends JIDs, on linked devices with a device suffix.
            ("whatsapp_baileys", "15551234567@s.whatsapp.net", "+15551234567"),
            ("whatsapp_baileys", "15551234567:12@s.whatsapp.net", "+15551234567"),
            ("whatsapp_baileys", "15551234567@c.us", "+15551234567"),
            ("whatsapp_baileys", "123456789@lid", "123456789@lid"),
            # Email addresses: the parsed address, case-insensitive.
            ("email", "Owner <Owner@Example.COM>", "owner@example.com"),
            ("email", '"owner@example.com" <evil@example.net>', "evil@example.net"),
            ("bluebubbles", "Owner@iCloud.com", "owner@icloud.com"),
            # Platform user IDs are compared exactly.
            ("telegram", "123456789", "123456789"),
            ("discord", "1098765432109876543", "1098765432109876543"),
            ("slack", "U012AB3CD", "U012AB3CD"),
            ("telegram", 123456789, "123456789"),
        ],
    )
    def test_forms(self, channel, sender, expected):
        assert normalize_sender(channel, sender) == expected

    def test_two_addresses_in_one_from_header_match_nothing(self):
        assert normalize_sender("email", "a@example.com, b@example.com") == ""


class TestAllowedSenders:
    def test_missing_section_or_config_is_empty(self):
        assert allowed_senders(None, "telegram") == []
        assert allowed_senders(SimpleNamespace(), "telegram") == []
        assert allowed_senders(ChannelConfig(), "line") == []

    def test_toml_list_and_string_forms(self):
        assert allowed_senders(_config("sms", ["+1555", 42]), "sms") == [
            "+1555",
            "42",
        ]
        assert allowed_senders(_config("sms", "+1555, owner@x.org ,"), "sms") == [
            "+1555",
            "owner@x.org",
        ]


class TestCheckSender:
    def test_empty_list_denies_everyone(self):
        assert not check_sender(_config("telegram", []), "telegram", "111")
        assert not check_sender(None, "telegram", "111")

    def test_star_allows_anyone(self):
        config = _config("telegram", ["*"])
        assert check_sender(config, "telegram", "111")
        assert check_sender(config, "telegram", "")

    def test_listed_sender_is_allowed_and_others_are_not(self):
        config = _config("twilio", ["+1 555 123 4567"])
        assert check_sender(config, "twilio", "+15551234567")
        assert check_sender(config, "twilio", "whatsapp:+15551234567")
        assert not check_sender(config, "twilio", "+15559990000")

    def test_email_entries_match_case_insensitively(self):
        config = _config("email", ["Owner@Example.com"])
        assert check_sender(config, "email", "owner@example.com")
        assert check_sender(config, "email", "The Owner <OWNER@example.com>")
        assert not check_sender(config, "email", "owner@example.com.evil.net")

    def test_baileys_jid_matches_a_phone_entry(self):
        config = _config("whatsapp_baileys", ["+15551234567"])
        assert check_sender(config, "whatsapp_baileys", "15551234567:3@s.whatsapp.net")
        assert not check_sender(
            config, "whatsapp_baileys", "15550000000@s.whatsapp.net"
        )

    def test_an_unparsable_sender_is_never_allowed(self):
        config = _config("email", ["a@example.com"])
        assert not check_sender(config, "email", "a@example.com, b@example.com")

    def test_one_info_line_names_channel_and_sender(self, caplog):
        with caplog.at_level(logging.INFO, logger="alp.channels.allowlist"):
            assert not check_sender(_config("twilio", []), "twilio", "+1 555 999 0000")
        records = [r for r in caplog.records if r.name == "alp.channels.allowlist"]
        assert len(records) == 1
        assert records[0].levelno == logging.INFO
        message = records[0].getMessage()
        assert "twilio" in message
        assert "'+15559990000'" in message
        assert "[channel.twilio] allowed_senders" in message

    def test_log_false_is_silent(self, caplog):
        with caplog.at_level(logging.INFO, logger="alp.channels.allowlist"):
            check_sender(_config("twilio", []), "twilio", "+15559990000", log=False)
        assert not [r for r in caplog.records if r.name == "alp.channels.allowlist"]


_INBOUND_CHANNELS = (
    "telegram",
    "discord",
    "slack",
    "email",
    "gmail",
    "whatsapp",
    "whatsapp_baileys",
    "bluebubbles",
    "twilio",
    "sendblue",
    "twitter",
)


def test_full_config_documents_allowed_senders_for_every_inbound_channel():
    text = generate_default_toml(detect_hardware())
    tomllib.loads(text)  # still valid TOML
    for channel in _INBOUND_CHANNELS:
        section = text.split(f"# [channel.{channel}]\n", 1)
        assert len(section) == 2, channel
        block = section[1].split("\n\n", 1)[0]
        assert "# allowed_senders = []" in block, channel
    assert "# webhook_secret = " in text.split("# [channel.sendblue]\n", 1)[1]
    assert "allowed_chat_ids" not in text
