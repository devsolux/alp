"""The operator session: who may approve actions and manage ALP from chat.

The API key (``ALP_API_KEY``) identifies a client. It does not make the
client the operator: completion clients, scripts and channel bridges hold it
too. Operator authority comes from one place only, a short-lived session
exchanged for a distinct bootstrap credential:

* the local launcher (the desktop app, ``./dev.sh``) issues the credential and
  passes it in ``ALP_OPERATOR_TOKEN``; or
* in local mode without it, ``alp serve`` creates one and writes it to
  ``~/.alp/operator-token`` (mode 0600) for the launcher or the operator to
  read, and removes it on shutdown.

``POST /v1/operator/session`` exchanges the credential (in the body, never the
URL) for a session token. Clients send it in the ``X-ALP-Operator`` header.
The model never sees either value.

Before the launcher hands the credential to anyone, it checks that the server
on its port is the child it started: ``GET /health/operator-proof?nonce=<hex>``
answers ``HMAC-SHA256(credential, PROOF_CONTEXT + nonce)``, which only a
holder of the credential can compute. Another program that took the port
first cannot answer, and the answer never reveals the credential.

*Local mode* is derived from the server's own bind address, set by its
configuration or command line, never from a request: a loopback client
address, ``X-Forwarded-For`` or a reverse proxy on loopback do not make a
request local. Model control tools (``[server] control_tools``) are offered
only in local mode, and only to runs that an operator session started.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

OPERATOR_HEADER = "X-ALP-Operator"
OPERATOR_TOKEN_ENV = "ALP_OPERATOR_TOKEN"
TOKEN_FILE_NAME = "operator-token"
DEFAULT_SESSION_TTL = 8 * 3600.0
# Wrong credentials are counted per window only to warn the owner. They never
# lock the right credential out: anyone who can reach the route could then
# keep the operator from signing in, and online guessing is no threat to a
# credential of 24+ random characters (the server and the desktop app make
# 256-bit ones).
_FAILURE_WARNING_THRESHOLD = 10
_FAILURE_WINDOW = 60.0
_MIN_BOOTSTRAP_LENGTH = 24
OWNERSHIP_PROOF_PATH = "/health/operator-proof"
PROOF_CONTEXT = b"alp-operator-proof\n"
# A launcher's challenge: 32 random bytes as lowercase hex.
_PROOF_NONCE = re.compile(r"[0-9a-f]{64}")


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True)
class OperatorSession:
    operator_id: str
    created_at: float
    expires_at: float

    def to_json(self) -> dict[str, Any]:
        return {
            "operator_id": self.operator_id,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }


class OperatorAuthority:
    """Issues and checks operator sessions. See the module docstring."""

    def __init__(
        self,
        *,
        bootstrap: str | None,
        local: bool,
        control_tools: bool = False,
        session_ttl: float = DEFAULT_SESSION_TTL,
        token_path: Path | None = None,
        clock: Any = time.time,
    ) -> None:
        self._bootstrap_digest = _digest(bootstrap) if bootstrap else ""
        # Keyed once; only the HMAC state is kept, not the credential.
        self._proof_mac = (
            hmac.new(bootstrap.encode("utf-8"), digestmod=hashlib.sha256)
            if bootstrap
            else None
        )
        self._operator_id = f"op_{self._bootstrap_digest[:12]}" if bootstrap else ""
        self._local = bool(local)
        self._control_tools = bool(control_tools)
        self._ttl = float(session_ttl)
        self._token_path = token_path
        self._clock = clock
        self._sessions: dict[str, OperatorSession] = {}
        self._failure_window_start = 0.0
        self._failure_count = 0
        self._lock = threading.Lock()

    @classmethod
    def from_runtime(
        cls,
        config: Any,
        *,
        bind_host: str | None,
        config_dir: Path | None = None,
        environ: dict[str, str] | None = None,
    ) -> OperatorAuthority:
        """Build the authority for ``alp serve``.

        *bind_host* ``None`` (unknown) is treated as network-reachable. The
        launcher's credential is removed from the environment once read, so
        no subprocess (a shell tool, an MCP server, a connector helper) can
        inherit it.
        """
        from alp.server.auth_middleware import is_loopback_bind_host

        env = os.environ if environ is None else environ
        local = bind_host is not None and is_loopback_bind_host(bind_host)
        server = getattr(config, "server", None)
        control = bool(getattr(server, "control_tools", False))
        bootstrap = (env.pop(OPERATOR_TOKEN_ENV, "") or "").strip() or None
        if bootstrap is not None and len(bootstrap) < _MIN_BOOTSTRAP_LENGTH:
            logger.warning(
                "%s is shorter than %d characters; operator sessions are off",
                OPERATOR_TOKEN_ENV,
                _MIN_BOOTSTRAP_LENGTH,
            )
            bootstrap = None
        token_path = None
        if bootstrap is None and local:
            if config_dir is None:
                from alp.core.paths import get_config_dir

                config_dir = get_config_dir()
            token_path = Path(config_dir) / TOKEN_FILE_NAME
            bootstrap = secrets.token_urlsafe(32)
        authority = cls(
            bootstrap=bootstrap,
            local=local,
            control_tools=control,
            token_path=token_path,
        )
        if token_path is not None and bootstrap is not None:
            authority._write_token_file(bootstrap)
        return authority

    # ── Properties ───────────────────────────────────────────────

    @property
    def available(self) -> bool:
        """An operator session can be established on this server."""
        return bool(self._bootstrap_digest)

    @property
    def local(self) -> bool:
        return self._local

    @property
    def control_tools(self) -> bool:
        """Control tools may be offered (to operator runs, in local mode)."""
        return self._local and self._control_tools and self.available

    @property
    def token_path(self) -> Path | None:
        return self._token_path

    # ── Bootstrap file ───────────────────────────────────────────

    def _write_token_file(self, bootstrap: str) -> None:
        path = self._token_path
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(bootstrap + "\n")
            os.replace(tmp, path)
            os.chmod(path, 0o600)
        except OSError:
            logger.warning("Could not write the operator token file", exc_info=True)

    def remove_token_file(self) -> None:
        """Delete the token file, unless another server wrote it since."""
        path = self._token_path
        if path is None:
            return
        try:
            if _digest(path.read_text(encoding="utf-8").strip()) == (
                self._bootstrap_digest
            ):
                path.unlink()
        except FileNotFoundError:
            pass
        except (OSError, UnicodeDecodeError):
            logger.debug("Could not remove the operator token file", exc_info=True)

    # ── Launcher ownership proof ─────────────────────────────────

    def ownership_proof(self, nonce: str) -> str | None:
        """Prove to the launcher that this server holds its credential.

        Returns ``HMAC-SHA256(credential, PROOF_CONTEXT + nonce)`` as hex, or
        ``None`` when there is no credential, the server is not in local mode
        or *nonce* is not 64 lowercase hex characters. The launcher picks a
        fresh random nonce per check, so a recorded answer is useless, and an
        HMAC answer does not reveal its key.
        """
        if (
            self._proof_mac is None
            or not self._local
            or not isinstance(nonce, str)
            or not _PROOF_NONCE.fullmatch(nonce)
        ):
            return None
        mac = self._proof_mac.copy()
        mac.update(PROOF_CONTEXT + nonce.encode("ascii"))
        return mac.hexdigest()

    # ── Sessions ─────────────────────────────────────────────────

    def _record_failure(self, now: float) -> None:
        """Count a wrong credential; warn once a window when they pile up."""
        if now - self._failure_window_start >= _FAILURE_WINDOW:
            self._failure_window_start = now
            self._failure_count = 0
        self._failure_count += 1
        if self._failure_count == _FAILURE_WARNING_THRESHOLD:
            logger.warning(
                "%d wrong operator credentials within %d seconds; something "
                "may be guessing the operator credential",
                self._failure_count,
                int(_FAILURE_WINDOW),
            )

    def exchange(self, presented: str) -> tuple[str, OperatorSession] | None:
        """Exchange the bootstrap credential for a new session token.

        Returns ``None`` for a wrong credential. Other clients' wrong
        credentials never stop the right one from working.
        """
        if not self.available or not isinstance(presented, str):
            return None
        now = self._clock()
        with self._lock:
            if not secrets.compare_digest(
                _digest(presented.strip()), self._bootstrap_digest
            ):
                self._record_failure(now)
                return None
            self._sessions = {
                key: session
                for key, session in self._sessions.items()
                if session.expires_at > now
            }
            token = f"alp_op_{secrets.token_urlsafe(32)}"
            session = OperatorSession(
                operator_id=self._operator_id,
                created_at=now,
                expires_at=now + self._ttl,
            )
            self._sessions[_digest(token)] = session
        return token, session

    def verify(self, token: str | None) -> OperatorSession | None:
        if not token or not self.available:
            return None
        key = _digest(token.strip())
        now = self._clock()
        with self._lock:
            session = self._sessions.get(key)
            if session is None:
                return None
            if session.expires_at <= now:
                self._sessions.pop(key, None)
                return None
            return session

    def revoke(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            self._sessions.pop(_digest(token.strip()), None)

    def session_from_request(self, request: Any) -> OperatorSession | None:
        """The operator session a request carries, from its header only."""
        headers = getattr(request, "headers", None)
        if headers is None:
            return None
        return self.verify(headers.get(OPERATOR_HEADER))


def get_operator_authority(app_state: Any) -> OperatorAuthority | None:
    return getattr(app_state, "operator_authority", None)


def request_operator(request: Any) -> OperatorSession | None:
    """The operator session of *request*, or ``None``."""
    authority = get_operator_authority(request.app.state)
    if authority is None:
        return None
    return authority.session_from_request(request)


def require_operator(request: Any) -> OperatorSession:
    """The request's operator session, or an HTTP 401/403.

    Call it inside a route handler, not through ``Depends``: the parameter is
    untyped so this module does not import FastAPI.
    """
    from fastapi import HTTPException

    authority = get_operator_authority(request.app.state)
    if authority is None or not authority.available:
        raise HTTPException(
            status_code=403,
            detail="Operator sessions are not available on this server.",
        )
    session = authority.session_from_request(request)
    if session is None:
        raise HTTPException(
            status_code=401,
            detail="This action needs an operator session. Sign in as the "
            "operator in Settings.",
        )
    return session


def require_control(request: Any) -> OperatorSession:
    """Like :func:`require_operator`, on a server with control tools on."""
    from fastapi import HTTPException

    session = require_operator(request)
    authority = get_operator_authority(request.app.state)
    if authority is None or not authority.control_tools:
        raise HTTPException(
            status_code=403,
            detail="Control tools are off. Set [server] control_tools = true on "
            "a server bound to a loopback address.",
        )
    return session


__all__ = [
    "DEFAULT_SESSION_TTL",
    "OPERATOR_HEADER",
    "OPERATOR_TOKEN_ENV",
    "OWNERSHIP_PROOF_PATH",
    "PROOF_CONTEXT",
    "OperatorAuthority",
    "OperatorSession",
    "TOKEN_FILE_NAME",
    "get_operator_authority",
    "request_operator",
    "require_control",
    "require_operator",
]
