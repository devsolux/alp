"""Tests for taint tracking system (Phase 14.5)."""

from __future__ import annotations

import time

import pytest

from alp.security.taint import (
    SINK_POLICY,
    TaintLabel,
    TaintSet,
    auto_detect_taint,
    check_taint,
    declassify,
    propagate_taint,
)


class TestTaintSet:
    def test_empty_taint(self):
        ts = TaintSet()
        assert not ts
        assert not ts.labels

    def test_from_labels(self):
        ts = TaintSet.from_labels(TaintLabel.PII, TaintLabel.SECRET)
        assert ts.has(TaintLabel.PII)
        assert ts.has(TaintLabel.SECRET)
        assert not ts.has(TaintLabel.EXTERNAL)

    def test_union(self):
        a = TaintSet.from_labels(TaintLabel.PII)
        b = TaintSet.from_labels(TaintLabel.SECRET)
        merged = a.union(b)
        assert merged.has(TaintLabel.PII)
        assert merged.has(TaintLabel.SECRET)

    def test_frozen(self):
        ts = TaintSet.from_labels(TaintLabel.PII)
        # TaintSet is frozen dataclass
        with pytest.raises(AttributeError):
            ts.labels = frozenset()

    def test_bool_true_when_has_labels(self):
        ts = TaintSet.from_labels(TaintLabel.PII)
        assert bool(ts)

    def test_bool_false_when_empty(self):
        ts = TaintSet()
        assert not bool(ts)


class TestCheckTaint:
    def test_clean_data_passes(self):
        ts = TaintSet()
        assert check_taint("web_search", ts) is None

    def test_pii_blocked_for_web_search(self):
        ts = TaintSet.from_labels(TaintLabel.PII)
        result = check_taint("web_search", ts)
        assert result is not None
        assert "pii" in result.lower()

    def test_secret_blocked_for_web_search(self):
        ts = TaintSet.from_labels(TaintLabel.SECRET)
        result = check_taint("web_search", ts)
        assert result is not None
        assert "secret" in result.lower()

    def test_secret_blocked_for_channel_send(self):
        ts = TaintSet.from_labels(TaintLabel.SECRET)
        result = check_taint("channel_send", ts)
        assert result is not None

    def test_external_allowed_for_web_search(self):
        ts = TaintSet.from_labels(TaintLabel.EXTERNAL)
        assert check_taint("web_search", ts) is None

    def test_unknown_tool_allowed(self):
        ts = TaintSet.from_labels(TaintLabel.PII, TaintLabel.SECRET)
        assert check_taint("calculator", ts) is None

    def test_sink_policy_has_expected_tools(self):
        assert "web_search" in SINK_POLICY
        assert "channel_send" in SINK_POLICY
        assert "code_interpreter" in SINK_POLICY


class TestDeclassify:
    def test_remove_label(self):
        ts = TaintSet.from_labels(TaintLabel.PII, TaintLabel.SECRET)
        result = declassify(ts, TaintLabel.PII, "User consent given")
        assert not result.has(TaintLabel.PII)
        assert result.has(TaintLabel.SECRET)

    def test_remove_nonexistent_label(self):
        ts = TaintSet.from_labels(TaintLabel.PII)
        result = declassify(ts, TaintLabel.SECRET, "Not present")
        assert result.has(TaintLabel.PII)


class TestAutoDetect:
    def test_detect_email(self):
        ts = auto_detect_taint("Contact: user@example.com")
        assert ts.has(TaintLabel.PII)

    def test_detect_ssn(self):
        ts = auto_detect_taint("SSN: 123-45-6789")
        assert ts.has(TaintLabel.PII)

    def test_detect_api_key(self):
        ts = auto_detect_taint("Key: sk-abc123def456ghi789jkl012mno")
        assert ts.has(TaintLabel.SECRET)

    def test_detect_github_token(self):
        ts = auto_detect_taint("Token: ghp_abcdefghijklmnopqrstuvwxyz0123456789")
        assert ts.has(TaintLabel.SECRET)

    def test_clean_text(self):
        ts = auto_detect_taint("Hello, this is a normal message.")
        assert not ts

    def test_detect_private_key(self):
        ts = auto_detect_taint("-----BEGIN RSA PRIVATE KEY-----\nMIIE...")
        assert ts.has(TaintLabel.SECRET)

    @pytest.mark.parametrize(
        "secret",
        [
            "sk-proj-" + "aB3_" * 12,
            "sk-ant-api03-" + "aB3-" * 12,
            "AKIA" + "ABCDEFGH23456789",
            "xoxb-" + "123456789012-" + "aB3" * 8,
            "AIza" + "aB3_x" * 7,
            "hf_" + "aB3" * 11,
            "github_pat_" + "aB3_" * 20,
            "ghu_" + "aB3" * 12,
            "alp_op_" + "aB3" * 10,
            "alp_sk_" + "aB3" * 10,
            "sk_live_" + "aB3" * 8,
            "-----BEGIN OPENSSH " + "PRIVATE KEY-----\nb3BlbnNzaC1rZXk",
            "-----BEGIN ENCRYPTED " + "PRIVATE KEY-----\nMIIFHDBOBgkqhkiG",
            "postgresql://admin:" + "hunter2@db.internal/app",
            "password = correcthorse",
            "auth_token: 9f8e7d6c5b",
        ],
    )
    @pytest.mark.parametrize("around", ["{}", 'x "{}" y', "a%20{}", "line\\n{}"])
    def test_detects_every_credential_format(self, secret, around):
        assert auto_detect_taint(around.format(secret)).has(TaintLabel.SECRET)

    @pytest.mark.parametrize(
        "text",
        [
            "token=abc12345",
            # No digit: a passphrase, hyphenated or dotted words, base64.
            "token=synthetic-secret-value",
            "secret: correct-horse-battery-staple",
            "SECRET=correct.horse.battery.staple",
            "key = 'correcthorsebatterystaple'",
            'bearer="qWErtyUIopASdfGHjkLZ"',
            "api_key: abcdEFGH+ijkl/MNOPqrst==",
            "access_token=ABCDEFGHIJKLMNOPQRSTUVWX",
            "client_secret: pa$$word-with-symbols!",
        ],
    )
    def test_detects_a_value_assigned_to_a_secret_name(self, text):
        assert auto_detect_taint(f"before {text}\nafter").has(TaintLabel.SECRET)

    @pytest.mark.parametrize(
        "text",
        [
            "key: Anthropic, token: required",
            "api_key=YOUR_API_KEY",
            "api_key=YOUR_API_KEY_GOES_HERE",
            "API-KEY: YOUR-API-KEY-GOES-HERE",
            "token=<your-access-token-here>",
            "token: ${GITHUB_TOKEN_FROM_VAULT}",
            "token=$GITHUB_TOKEN_FROM_VAULT",
            "secret: {{ vault_secret_value }}",
            "token: your-access-token-goes-here",
            "token=insert-your-token-here",
            "secret=xxxxxxxxxxxxxxxxxxxxxxxx",
            "token: ************************",
            "token = self.configured_token_value",
            "token: process.env.SERVICE_TOKEN_VALUE",
            "key = load_signing_key_from_disk()",
            "Key::from_seed_and_params",
            "if (key === someOtherIdentifier)",
            "https://example.com/?key=abc&redirect=somewhere-else",
        ],
    )
    def test_a_placeholder_or_a_reference_is_no_value(self, text):
        assert not auto_detect_taint(text).has(TaintLabel.SECRET)

    def test_knows_every_format_of_the_secret_scanner(self):
        """Both must read one list: a format added to the scanner counts here."""
        from alp.security import taint
        from alp.security.scanner import SecretScanner

        used = {pattern.pattern for pattern in taint._SECRET_PATTERNS}
        narrowed = {"openai_key", "db_connection_string", "generic_api_key"}
        for name, (pattern, _, _) in SecretScanner.PATTERNS.items():
            assert name in narrowed or pattern in used, name

    @pytest.mark.parametrize(
        "text",
        [
            "/docs/risk-assessment-and-management-plan",
            "micromark-extension-gfm-task-list-items-extension",
            "REDIS_URL=redis://localhost:6379/0",
            'client = Client(api_key="YOUR_API_KEY")',
            "nf-timezone-api-getdynamictimezoneinformation",
            "Call (212) 555-0100 or write to user@example.com",
        ],
    )
    def test_ordinary_pages_hold_no_secret(self, text):
        assert not auto_detect_taint(text).has(TaintLabel.SECRET)

    @pytest.mark.parametrize(
        ("text", "found"),
        [
            ("<first.last+tag@mail.example.co.uk>", True),
            ("mailto:user@example.com?subject=x", True),
            ("user@example.c|", False),
            ("user@localhost", False),
        ],
    )
    def test_email_addresses(self, text, found):
        assert auto_detect_taint(text).has(TaintLabel.PII) is found

    @pytest.mark.parametrize(
        "unit",
        [
            *("a", "+1", "a.", "a@", "a@b.", "a@b-", "1 ", "sk-", "mysql://a:"),
            *("key=", "key=a", "key=A_", "key=x.", "key=aaaa", "key=your_", "key=a("),
        ],
    )
    def test_long_hostile_text_takes_linear_time(self, unit):
        """Regression: 200 kB of "+1" took half a minute."""
        text = unit * (200_000 // len(unit))
        started = time.process_time()
        auto_detect_taint(text)
        assert time.process_time() - started < 5


class TestSecretSinks:
    @pytest.mark.parametrize(
        "tool",
        [
            *("browser_navigate", "browser_type"),
            *("image_generate", "mcp_directory_search"),
            *("file_write", "apply_patch", "code_interpreter", "shell_exec"),
            "repl",
        ],
    )
    def test_only_secrets_are_blocked(self, tool):
        assert check_taint(tool, TaintSet.from_labels(TaintLabel.SECRET))
        assert check_taint(tool, TaintSet.from_labels(TaintLabel.PII)) is None

    def test_every_sink_is_a_real_tool(self):
        """Regression: "channel_tools" named a module, so it blocked nothing."""
        import re
        from pathlib import Path

        import alp

        source = "".join(
            path.read_text(encoding="utf-8")
            for path in Path(alp.__file__).parent.rglob("*.py")
        )
        registered = set(re.findall(r'ToolRegistry\.register\("(\w+)"\)', source))
        assert set(SINK_POLICY) <= registered


class TestPropagate:
    def test_propagate_input_taint(self):
        input_taint = TaintSet.from_labels(TaintLabel.EXTERNAL)
        result = propagate_taint(input_taint, "Normal output")
        assert result.has(TaintLabel.EXTERNAL)

    def test_propagate_detects_new_taint(self):
        input_taint = TaintSet()
        result = propagate_taint(input_taint, "Found: user@example.com")
        assert result.has(TaintLabel.PII)

    def test_propagate_merges(self):
        input_taint = TaintSet.from_labels(TaintLabel.EXTERNAL)
        result = propagate_taint(input_taint, "Key: sk-abc123def456ghi789jkl012mno")
        assert result.has(TaintLabel.EXTERNAL)
        assert result.has(TaintLabel.SECRET)
