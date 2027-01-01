# Security Architecture

The security module is a cross-cutting concern that wraps the inference pipeline rather than replacing it. Scanners run on raw text strings independently of any model or agent, and the `GuardrailsEngine` decorator composes them around any `InferenceEngine` backend without changing the engine's public interface.

---

## Design Principles

- **Composable, not mandatory.** Security scanning is opt-in and composable. You wrap an engine with `GuardrailsEngine`; you do not configure a global interceptor.
- **Scanner-agnostic.** The `BaseScanner` ABC defines a two-method interface (`scan`, `redact`). Any scanner can be plugged in, including user-defined ones.
- **Fail-safe modes.** The three redaction modes (WARN, REDACT, BLOCK) cover a spectrum from visibility to enforcement, allowing gradual tightening without code changes.
- **Audit by default.** The `AuditLogger` records security events to SQLite so that findings are traceable after the fact.

---

## Scanner Pipeline

Each scan pass runs all registered scanners sequentially and merges their findings into a single `ScanResult`. The order of scanner execution does not affect correctness, only which patterns are reported first.

```mermaid
flowchart LR
    A[Raw Text] --> B[SecretScanner.scan]
    A --> C[PIIScanner.scan]
    B --> D{Merge findings}
    C --> D
    D --> E[ScanResult]
    E --> F{result.clean?}
    F -- Yes --> G[Return text unchanged]
    F -- No --> H{RedactionMode}
    H -- WARN --> I[Publish SECURITY_ALERT\nReturn text unchanged]
    H -- REDACT --> J[Run redact on all scanners\nReturn sanitized text]
    H -- BLOCK --> K[Publish SECURITY_BLOCK\nRaise SecurityBlockError]
```

The redaction step in REDACT mode applies each scanner's `redact()` method in sequence. Later scanners see the already-redacted output of earlier ones, so patterns do not interfere.

---

## GuardrailsEngine Wrapper Pattern

`GuardrailsEngine` implements the full `InferenceEngine` ABC and delegates every call to a wrapped engine instance. This means any engine — `OllamaEngine`, `VLLMEngine`, `LlamaCppEngine` — can be made security-aware without modifying the engine itself.

```mermaid
classDiagram
    class InferenceEngine {
        <<abstract>>
        +generate(messages, model) dict
        +stream(messages, model) AsyncIterator
        +list_models() list
        +health() bool
    }
    class OllamaEngine {
        +generate(...)
        +stream(...)
    }
    class GuardrailsEngine {
        -_engine InferenceEngine
        -_scanners list
        -_mode RedactionMode
        +generate(messages, model) dict
        +stream(messages, model) AsyncIterator
        +list_models() list
        +health() bool
    }
    InferenceEngine <|-- OllamaEngine
    InferenceEngine <|-- GuardrailsEngine
    GuardrailsEngine o-- InferenceEngine : wraps
```

Because `GuardrailsEngine` is itself an `InferenceEngine`, it can be nested arbitrarily (for example, wrapped again in an instrumented engine) or passed to any code that accepts an engine.

### generate() Call Sequence

```mermaid
sequenceDiagram
    participant C as Caller
    participant G as GuardrailsEngine
    participant S as Scanners
    participant E as Wrapped Engine

    C->>G: generate(messages, model)
    G->>S: scan(message.content) for each message
    S-->>G: ScanResult
    alt findings detected
        G->>G: _handle_findings(text, result, "input")
        note over G: WARN: publish event, pass through
        note over G: REDACT: run redact(), replace content
        note over G: BLOCK: raise SecurityBlockError
    end
    G->>E: generate(messages, model)
    E-->>G: response dict
    G->>S: scan(response["content"])
    S-->>G: ScanResult
    alt findings detected
        G->>G: _handle_findings(content, result, "output")
    end
    G-->>C: response dict (possibly sanitized)
```

### stream() Behavior

For streaming, the engine yields tokens to the caller in real time. The security layer accumulates the full output and scans it after the stream ends. Because the scan is post-hoc, BLOCK mode cannot prevent delivery of streamed tokens — it only applies to the input side.

```mermaid
sequenceDiagram
    participant C as Caller
    participant G as GuardrailsEngine
    participant E as Wrapped Engine
    participant S as Scanners

    C->>G: stream(messages, model)
    G->>S: scan inputs (before streaming)
    G->>E: stream(messages, model)
    loop each token
        E-->>G: token
        G-->>C: yield token
    end
    G->>S: scan(accumulated output)
    alt findings detected
        G->>G: publish SECURITY_ALERT (stream_post_hoc)
    end
```

---

## Event Flow

Security events flow through the `EventBus` using three event types:

| Event | When Published | Payload Keys |
|-------|----------------|--------------|
| `SECURITY_SCAN` | (Reserved for future use) | — |
| `SECURITY_ALERT` | Findings detected in WARN or REDACT mode | `direction`, `findings`, `mode` |
| `SECURITY_BLOCK` | Findings detected in BLOCK mode | `direction`, `findings`, `mode` |

The `direction` field is either `"input"` or `"output"`. The `findings` value is a list of dicts with keys `pattern`, `threat`, and `description`.

The `AuditLogger` subscribes to all three event types and writes them to SQLite. This subscription is established at construction time:

```mermaid
flowchart TB
    A[GuardrailsEngine] -->|SECURITY_ALERT| B[EventBus]
    A -->|SECURITY_BLOCK| B
    B --> C[AuditLogger._on_event]
    C --> D[SQLite audit.db]
    B --> E[Other subscribers\ne.g. logging, alerting]
```

---

## File Policy Integration

The file policy (`file_policy.py`) operates independently of the scanner pipeline. It answers a single yes/no question: is this file path considered sensitive?

### Integration Points

**FileReadTool** calls `is_sensitive_file()` before reading any path. If the path matches a sensitive pattern, the tool returns an error rather than the file contents. This cannot be bypassed at the tool level.

**Write tools** (`file_write`, `apply_patch`, `browser_screenshot` and the `output_path` of `image_generate`) go through `write_path_error()` in `alp/tools/_paths.py`. It refuses a sensitive file, a path outside `allowed_dirs`, and any path with a `.git` component. The `.git` check compares names case-insensitively, also strips the Windows aliases (`git~1`, trailing dots and spaces, `:stream` suffixes), and runs on the resolved path as well, so a symlink into `.git` is refused too. The Rust `FileWriteTool` applies the same `.git` rule. A writable `.git/config` or hook would let the model choose the programs the next git command runs.

`is_sensitive_file()` matches three kinds of rule, and the Python list (`file_policy.py`) and the Rust list (`alp-security/src/file_policy.rs`) are kept equal:

- **File names** (`DEFAULT_SENSITIVE_PATTERNS`), such as `.env`, `id_rsa`, `operator-token` and `.vault_key`.
- **Locations** (`SENSITIVE_PATH_SUFFIXES`): the last path components of credential stores with ordinary names, such as `.kube/config`, `.docker/config.json`, `gh/hosts.yml` and `/proc/*/environ`.
- **ALP home secrets** (`ALP_HOME_SECRETS`): `config.toml`, `credentials.toml`, `.vault_key`, `operator-token`, `mcp-secrets.json` and `connectors/*.json`, relative to the ALP home (`ALP_HOME`, else `$XDG_DATA_HOME/alp`, else `~/.alp`, and always `~/.alp`).

Each rule is checked against the path as given, its canonical form and its absolute form, so `..` segments and symlinks do not slip past it. Names are compared as macOS and Windows compare them, without regard to case or to how an accented letter or a ligature is encoded, because `ID_RSA` and `id_rsa` are the same file there.

**Memory ingest path** (`memory/ingest.py`) uses `filter_sensitive_paths()` to remove sensitive files from a directory listing before indexing. Files matching sensitive patterns are silently skipped.

```mermaid
flowchart LR
    A[FileReadTool.execute] --> B{is_sensitive_file?}
    B -- Yes --> C[Return error: sensitive file blocked]
    B -- No --> D[Read and return file contents]

    E[memory ingest_path] --> F[glob directory]
    F --> G[filter_sensitive_paths]
    G --> H[Index remaining files]
```

The file policy does not publish events or use the event bus. It is a pure function — deterministic, stateless, and side-effect-free.

---

## Outbound Request Guard (SSRF)

`check_ssrf()` (`alp/security/ssrf.py`, native `alp-security/src/ssrf.rs`) decides whether a tool may fetch a URL. The URL parser it uses and the HTTP client must read the same host out of the same text, or a URL such as `http://8.8.8.8\@127.0.0.1/` is checked as one host and fetched from another: WHATWG parsers (the Rust `url` crate, browsers) treat `\` as a path separator, while httpx (RFC 3986) treats everything before `@` as user info. Three rules close that gap:

1. **Canonicalise once, with the client's parser.** The Python tools call `httpx_url()` (`str(httpx.URL(url))`), check that string, and send exactly that string. Every redirect hop is joined with `response.url.join(location)`, canonicalised and checked the same way before it is requested. `http_request`, `web_search` and the MCP URL policy (`alp/mcp/policy.py`) follow this rule.
2. **Refuse text that parsers read differently.** Both backends reject ASCII control characters anywhere in the URL, a backslash, an `@` or whitespace in the authority, and any user info (`user:pass@`).
3. **Fail closed.** A host that does not resolve is blocked, in both backends. `ALP_SSRF_FAIL_OPEN=1` lets such a host pass the URL check, for example for the `browser` tool behind a proxy that resolves names itself. It changes nothing for the guarded clients below: they connect directly, so a name they cannot resolve cannot be reached.

Addresses are compared after normalisation, so IPv4-mapped (`::ffff:127.0.0.1`) and expanded IPv6 forms of private addresses are blocked like the IPv4 address.

### Connect-time guard

The URL check resolves the host, and the HTTP client resolves it again when it connects. A DNS server can answer the first lookup with a public address and the second with `127.0.0.1` or `169.254.169.254` (DNS rebinding). The clients that fetch a URL chosen by a model, a web page or a remote server therefore check the addresses they connect to, not an earlier answer:

- **Python:** `guarded_client()` returns an httpx client whose transport (`SSRFGuardTransport`) resolves the host once per connection, refuses the host when any answer is private, reserved or a cloud-metadata address, and opens the socket to one of the checked addresses. The URL keeps its host name, so the `Host` header, TLS SNI and the certificate check are unchanged. `http_request`, the page fetch in `web_search` and remote MCP servers in `restricted` mode (except hosts in `allowed_hosts`) use it.
- **Rust:** the `http_request` tool's reqwest client resolves through a resolver that runs `check_connect_addrs()` on the answers it hands to the connection, and runs `check_ssrf()` in its redirect policy for every hop.

These clients **ignore `HTTP_PROXY`, `HTTPS_PROXY` and `ALL_PROXY`**. A proxy resolves and connects on ALP's behalf, so neither check would see where the request goes. They also read at most a fixed number of response bytes: `read_capped()` stops at the limit (1 MB for `http_request`, 5 MB for a page fetched by `web_search`) and the request fails with an error that names it. The Rust `http_request` tool cuts the body at its limit instead.

---

## Results From Outside

The `InjectionScanner` reads every result of a tool that brings in text from outside (`is_local = False`: web pages, MCP servers, connectors). When it finds instructions aimed at the model with a high or critical threat level, ALP sends a `SECURITY_ALERT` event and puts the result between two markers that tell the model to treat it as data. Both markers carry a new random ID each time, such as `[END UNTRUSTED CONTENT 3f9a1c2b]`, so a page that contains such a marker cannot end its own block. Failed results are checked too, because the other side writes that text as well. The scanner knows patterns, so it can miss an attack: approvals and the rules below do not depend on it.

`auto_detect_taint()` then looks for secrets and personal data in every result. What it finds marks the whole run, and `SINK_POLICY` in `alp/security/taint.py` lists the tools that the run may no longer call. The scanner, the taint check, the log filter and the approval previews share one list of credential formats, `SecretScanner.PATTERNS`, so a new format is added only there.

---

## Git Tools

The git tools run git in a repository the model chooses, and a repository's config can name programs (`core.fsmonitor`, hooks, `diff.external`, filter and diff drivers, `gpg.program`). Both the Python tools (`alp/tools/git_tool.py`) and the Rust tools (`alp-tools/src/builtin/git_tools.rs`):

- start git with `-c core.fsmonitor=false -c core.hooksPath=<null device> -c diff.external= -c core.pager=cat -c safe.bareRepository=explicit -c gc.auto=0 -c maintenance.auto=false -c protocol.allow=never`, and with `GIT_CONFIG_NOSYSTEM=1`, `GIT_TERMINAL_PROMPT=0` and `GIT_OPTIONAL_LOCKS=0` (with `GIT_EXTERNAL_DIFF` and `GIT_PAGER` removed);
- pass `--no-ext-diff --no-textconv` to `diff` and `log`, `--no-show-signature` to `log`, and `--ignore-submodules=all` to `status` and `diff`;
- read the repository's config first (`git config --list --show-scope --includes`) and refuse to run when the local or worktree scope, or a file it includes, sets a `filter.*` key, a `diff.<driver>.command` or a `gpg.*program`. `git_commit` checks every repository nested in this one the same way, because git runs those programs too when it looks at them.

`git_status`, `git_diff` and `git_log` carry the `privileged` effect (`BUILTIN_EFFECTS` in `alp/security/effects.py`), so each call needs approval like `git_commit`.

---

## Audit Logging Architecture

`AuditLogger` maintains a single SQLite table (`security_events`) with the following schema:

| Column | Type | Description |
|--------|------|-------------|
| `id` | `INTEGER PRIMARY KEY` | Auto-increment row ID |
| `timestamp` | `REAL` | Unix timestamp of the event |
| `event_type` | `TEXT` | `SecurityEventType` value string |
| `findings_json` | `TEXT` | JSON-encoded list of `ScanFinding` dicts |
| `content_preview` | `TEXT` | Short preview of the scanned content |
| `action_taken` | `TEXT` | Mode string (`warn`, `redact`, `block`) |

The database is written in append-only mode. There is no built-in rotation or truncation — manage retention externally by deleting old entries with SQLite tooling or by using a path-per-session audit log.

The default path is `~/.alp/audit.db`, configurable via `security.audit_log_path` in `config.toml`.

---

## Relationship to Other Modules

| Module | How Security Integrates |
|--------|------------------------|
| Engine | `GuardrailsEngine` wraps any `InferenceEngine` |
| Tools | `FileReadTool` calls `is_sensitive_file()`; write tools call `write_path_error()`; URL tools call `httpx_url()` and `check_ssrf()` |
| Memory | Ingest path calls `filter_sensitive_paths()` |
| EventBus | Security events published to `SECURITY_ALERT`, `SECURITY_BLOCK` |
| Config | `SecurityConfig` dataclass loaded from `[security]` in `config.toml` |

---

## See Also

- [User Guide: Security](../user-guide/security.md) — how to configure and use the security system
- [API Reference: Security](../api-reference/alp/security/index.md) — complete class and function signatures
- [Architecture: Query Flow](query-flow.md) — where security sits in the overall request lifecycle
