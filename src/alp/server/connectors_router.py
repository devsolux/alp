"""FastAPI router for /v1/connectors — connector management endpoints."""

from __future__ import annotations

import logging
import secrets
import threading
import time
from dataclasses import dataclass
from functools import wraps
from typing import TYPE_CHECKING, Any

# ``Request`` must be importable at *module* scope so that FastAPI can resolve
# the stringized ``request: Request`` annotations on the OAuth endpoints below.
# Because this module uses ``from __future__ import annotations``, every
# annotation is a string that FastAPI evaluates against the module globals; a
# ``Request`` imported only inside ``create_connectors_router()`` is invisible
# there, which makes FastAPI mistake ``request`` for a required *query* param
# (HTTP 422 on /oauth/start) or inject ``None`` (AttributeError on
# /oauth/callback). Keep this import at top level. See issue #512.
if TYPE_CHECKING:
    from starlette.requests import Request
else:
    try:
        from starlette.requests import Request
    except ImportError:  # starlette ships with fastapi; absent only without it
        Request = Any  # type: ignore[assignment,misc]

logger = logging.getLogger(__name__)

# Module-level cache of connector instances (keyed by connector_id).
_instances: dict[str, Any] = {}
_SYNC_STOP_TIMEOUT_SECONDS = 5.0

# OAuth ``state`` values issued by ``POST /{id}/oauth/start``: state ->
# ``_OAuthFlow`` (provider, connector, redirect URI, PKCE verifier, monotonic
# expiry). The provider's browser redirect to the callback carries no API key,
# so a single-use state is what proves an authenticated client of this server
# started the flow. Without it, any page could make the server exchange an
# attacker's authorization code and connect the attacker's account.
_OAUTH_STATE_TTL_SECONDS = 600.0


@dataclass(frozen=True)
class _OAuthFlow:
    """A sign-in started by ``oauth_start``, kept under its ``state``."""

    # The ``OAuthProvider.name`` whose callback may redeem this state.
    provider: str
    # The card the user started the sign-in from.
    connector_id: str
    redirect_uri: str
    # The PKCE verifier for a provider that uses PKCE, else "". It stays in
    # this process: the consent URL carries only its challenge.
    code_verifier: str
    expires_at: float


_oauth_states: dict[str, _OAuthFlow] = {}
_oauth_states_lock = threading.Lock()


def _issue_oauth_state(
    provider: str, connector_id: str, redirect_uri: str, code_verifier: str = ""
) -> str:
    state = secrets.token_urlsafe(32)
    now = time.monotonic()
    with _oauth_states_lock:
        for key in [k for k, v in _oauth_states.items() if v.expires_at <= now]:
            del _oauth_states[key]
        _oauth_states[state] = _OAuthFlow(
            provider=provider,
            connector_id=connector_id,
            redirect_uri=redirect_uri,
            code_verifier=code_verifier,
            expires_at=now + _OAUTH_STATE_TTL_SECONDS,
        )
    return state


def _consume_oauth_state(state: str, provider: str) -> _OAuthFlow | None:
    """Return the sign-in *state* names if it is live for *provider*.

    A state is removed on first use, whatever the outcome.
    """
    if not state:
        return None
    with _oauth_states_lock:
        flow = _oauth_states.pop(state, None)
    if flow is None:
        return None
    if flow.provider != provider or time.monotonic() >= flow.expires_at:
        return None
    return flow


def _oauth_callback_url(request: Request, provider: str) -> str:
    """The redirect URI of this server's OAuth callback for *provider*.

    One URI per provider, not per connector: one Google sign-in connects every
    Google source, so an OAuth client registered from one Google card must
    work from all of them. The ``state`` records which card started the flow.

    ``POST /{id}/oauth/start`` sends it to the provider, and
    ``GET /{id}`` reports it so the UI can tell the user which redirect URI
    their OAuth app must allow. One helper keeps the two identical.
    """
    base_url = str(request.base_url).rstrip("/")
    return f"{base_url}/v1/connectors/oauth/{provider}/callback"


def _switches_source(connector_id: str, req: ConnectRequest) -> bool:
    """Whether *req* points a connected folder or mailbox connector elsewhere.

    False for a connector that is not set up yet, for the folder or the
    address it already reads (a new app password keeps the index), and for
    connectors whose saved credential does not name an account.
    """
    from alp.connectors._folder_settings import (
        folder_settings_path,
        load_folder,
        validate_folder,
    )
    from alp.connectors.oauth import _CONNECTORS_DIR, load_tokens

    folder = load_folder(folder_settings_path(connector_id))
    if folder:
        return bool(req.path) and str(validate_folder(req.path)) != folder

    saved = load_tokens(str(_CONNECTORS_DIR / f"{connector_id}.json")) or {}
    if req.email and req.password:
        email = req.email
    else:
        # A mail connector also takes "address:app password" as its code.
        email = (req.code or req.token or "").partition(":")[0]
    if not saved.get("email") or not email.strip():
        return False
    if email.strip().casefold() != str(saved["email"]).casefold():
        return True
    # Only the generic IMAP connector takes a server. Without one in the
    # request the address alone decides.
    host = (req.host or "").strip().casefold() if connector_id == "imap" else ""
    return bool(host) and host != str(saved.get("imap_host", "")).casefold()


def _oauth_result_page(title: str, message: str, *, ok: bool) -> str:
    from html import escape

    color = "#22c55e" if ok else "#ef4444"
    style = "font-family:system-ui;text-align:center;padding:60px"
    return (
        f"<html><body style='{style}'>"
        f"<h2 style='color:{color}'>{escape(title)}</h2>"
        f"<p>{escape(message)}</p>"
        "<script>setTimeout(()=>window.close(),3000)</script>"
        "</body></html>"
    )


def _ensure_connectors_registered() -> None:
    """Ensure ConnectorRegistry is populated.

    If the registry has been cleared (e.g. by test fixtures) but connector
    modules are already cached in sys.modules, reload each submodule to
    re-execute their @ConnectorRegistry.register decorators.
    """
    import importlib
    import sys

    from alp.core.registry import ConnectorRegistry

    # First, try a normal import (works if modules haven't been imported yet).
    try:
        import alp.connectors  # noqa: F401
    except Exception:
        pass

    # If the registry is still empty, reload individual connector submodules
    # that are already present in sys.modules.
    if not ConnectorRegistry.keys():
        for mod_name in list(sys.modules):
            if (
                mod_name.startswith("alp.connectors.")
                and not mod_name.endswith("_stubs")
                and not mod_name.endswith("pipeline")
                and not mod_name.endswith("store")
                and not mod_name.endswith("chunker")
                and not mod_name.endswith("retriever")
                and not mod_name.endswith("sync_engine")
                and not mod_name.endswith("oauth")
                # These register nothing; reloading them would only swap out
                # their functions under anyone holding (or patching) them.
                and not mod_name.endswith("google_auth")
                and not mod_name.endswith("google_mcp")
                and not mod_name.endswith("embeddings")
                and not mod_name.endswith("_folder_settings")
                and not mod_name.endswith("purge")
                and not mod_name.endswith("html_text")
                and not mod_name.endswith("_apple")
                and not mod_name.endswith("_local_access")
                # A reload would define a second ConnectorTool class next to
                # the one live tools were built from.
                and not mod_name.endswith("agent_tools")
            ):
                try:
                    importlib.reload(sys.modules[mod_name])
                except Exception:
                    pass


# ---------------------------------------------------------------------------
# Pydantic request model — defined at module level so FastAPI can resolve
# the type annotation correctly when injecting request bodies.
# ---------------------------------------------------------------------------

try:
    from pydantic import BaseModel as _BaseModel

    class ConnectRequest(_BaseModel):
        """Credentials / connection parameters for a connector."""

        path: str | None = None
        token: str | None = None
        code: str | None = None
        email: str | None = None
        password: str | None = None
        # Connector-specific, non-secret setup values.  Keep credentials in
        # the dedicated fields above so callers do not accidentally log them
        # together with ordinary configuration.
        config: dict[str, Any] | None = None
        host: str | None = None
        port: int | None = None
        security: str | None = None

except ImportError:
    ConnectRequest = None  # type: ignore[assignment,misc]


def create_connectors_router():
    """Return an APIRouter with /connectors endpoints.

    Importing FastAPI inside the factory avoids a hard import-time
    dependency and mirrors the pattern used by other optional routers in
    this package.
    """
    try:
        from fastapi import APIRouter, HTTPException
    except ImportError as exc:
        raise ImportError(
            "fastapi and pydantic are required for the connectors router"
        ) from exc

    if ConnectRequest is None:
        raise ImportError("pydantic is required for the connectors router")

    from alp.core.registry import ConnectorRegistry
    from alp.server.operator import require_operator
    from alp.server.path_access import require_path_access

    router = APIRouter(prefix="/v1/connectors", tags=["connectors"])

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get_or_create(connector_id: str) -> Any:
        """Return a cached connector instance, creating it if needed."""
        if connector_id not in _instances:
            cls = ConnectorRegistry.get(connector_id)
            _instances[connector_id] = cls()
        return _instances[connector_id]

    def _connector_summary(connector_id: str, instance: Any) -> dict[str, Any]:
        """Build the dict returned by GET /connectors."""
        chunks = 0
        try:
            from alp.connectors.purge import connector_sources
            from alp.connectors.store import KnowledgeStore

            sources = connector_sources(connector_id, instance)
            placeholders = ", ".join("?" for _ in sources)
            with KnowledgeStore() as store:
                rows = store._conn.execute(
                    f"SELECT COUNT(*) FROM knowledge_chunks "
                    f"WHERE source IN ({placeholders})",
                    sources,
                ).fetchone()
                chunks = rows[0] if rows else 0
        except Exception:
            pass

        return {
            "connector_id": connector_id,
            "display_name": getattr(instance, "display_name", connector_id),
            "auth_type": getattr(instance, "auth_type", "unknown"),
            "connected": instance.is_connected(),
            "chunks": chunks,
            "syncs": bool(getattr(instance, "syncs", True)),
        }

    def _maybe_oauth_client_pair(
        connector_id: str, req: ConnectRequest
    ) -> dict[str, Any] | None:
        """Handle a pasted ``client_id:client_secret`` for an OAuth connector.

        Returns an ``oauth_required`` directive (and persists the client
        credentials to every credential file for the provider) when *req*
        carries a Google ``client_id:client_secret`` pair, so the caller can
        return early instead of triggering the silent background OAuth flow.
        Returns ``None`` when there is no such pair (the caller then falls
        through to the normal ``handle_callback`` / token path).

        Raises ``HTTPException(400)`` when the pair is present but malformed or
        the connector has no OAuth provider — per the silent-failure discipline
        in REVIEW.md, a bad credential surfaces an actionable error rather than
        a perpetual ``pending`` state.
        """
        from alp.connectors.oauth import (
            get_provider_for_connector,
            save_client_credentials,
        )

        raw = (req.code or req.token or "").strip()
        provider = get_provider_for_connector(connector_id)

        # Only the client-registration pair routes through the server flow;
        # a raw access token is handled by the connector's handle_callback
        # unchanged. Google's client IDs have a distinctive suffix, so a
        # colon-containing string is only treated as a Google credential
        # pair when it matches that format -- otherwise some other raw
        # token that happens to contain a colon could be misidentified.
        # Non-Google providers (Spotify, Strava, ...) have no such
        # ambiguity: every non-Google OAuth connector only ever expects a
        # client_id:client_secret pair through this path, so any
        # colon-containing string is enough to route here.
        is_google_pair = ".apps.googleusercontent.com" in raw
        is_non_google_pair = provider is not None and provider.name != "google"
        if ":" not in raw or not (is_google_pair or is_non_google_pair):
            return None

        if provider is None:
            raise HTTPException(
                status_code=400,
                detail=f"No OAuth provider configured for '{connector_id}'",
            )

        client_id, client_secret = raw.split(":", 1)
        client_id = client_id.strip()
        client_secret = client_secret.strip()
        if not client_id or not client_secret:
            raise HTTPException(
                status_code=400,
                detail=(
                    "Malformed credentials — expected 'CLIENT_ID:CLIENT_SECRET'. "
                    f"Create an OAuth client at: {provider.setup_url}"
                ),
            )

        save_client_credentials(provider, client_id, client_secret)
        # Cached instances may have resolved a stale credentials path before
        # these client creds existed; drop them so the OAuth callback rebuilds
        # them against the freshly written files.
        for cid in provider.connector_ids:
            _instances.pop(cid, None)

        return {
            "connector_id": connector_id,
            "connected": False,
            "status": "oauth_required",
            "oauth_start": f"/v1/connectors/{connector_id}/oauth/start",
            "sync_status": None,
        }

    # ------------------------------------------------------------------
    # Background-sync state tracking. Defined here (before the endpoints)
    # so that POST /connect can fire-and-forget into the same machinery
    # as POST /sync — a single source of truth for "is this connector
    # currently syncing", baseline_items, and error translation.
    # ------------------------------------------------------------------

    _sync_threads: dict[str, Any] = {}
    _sync_cancel_events: dict[str, threading.Event] = {}
    _sync_state: dict[str, dict[str, Any]] = {}
    _sync_lock = threading.Lock()
    _sync_generations: dict[str, int] = {}
    # Connector lifecycle mutations are rare and touch shared credential,
    # instance, checkpoint, and source-ownership state. Serializing them
    # globally keeps connect/disconnect/manual-sync decisions atomic,
    # including ownership checks for sources shared by multiple connectors.
    _lifecycle_lock = threading.RLock()

    def _disconnect_pending(connector_id: str) -> bool:
        """Whether a prior disconnect is waiting for its worker to stop."""
        with _sync_lock:
            cancel_event = _sync_cancel_events.get(connector_id)
            return (
                connector_id in _sync_threads
                and cancel_event is not None
                and cancel_event.is_set()
            )

    def _reject_pending_disconnect(connector_id: str) -> None:
        """Prevent credential/source changes while an old worker still owns them."""
        if _disconnect_pending(connector_id):
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Sync for '{connector_id}' is still stopping; "
                    "retry disconnect before reconnecting or syncing"
                ),
            )

    # Lifecycle endpoints are plain ``def`` handlers, so FastAPI runs them in
    # its threadpool: they validate credentials over the network, join sync
    # workers and open SQLite. Holding this thread lock on the event loop
    # instead would stall every request while another handler held it.
    def _serialized_sync(func):
        @wraps(func)
        def wrapped(*args, **kwargs):
            with _lifecycle_lock:
                return func(*args, **kwargs)

        return wrapped

    def _publish_sync_state(
        connector_id: str,
        generation: int,
        state: dict[str, Any],
    ) -> bool:
        """Publish worker state only while it still owns this lifecycle."""
        with _sync_lock:
            if _sync_generations.get(connector_id, 0) != generation:
                return False
            _sync_state[connector_id] = state
            return True

    def _sync_error_message(exc: Exception) -> str:
        """Map common backend exceptions to a short user-facing message.

        A :class:`ReconnectRequiredError` or :class:`SetupRequiredError` is
        already written for the user and is shown unchanged.
        """
        from alp.connectors.oauth import ReconnectRequiredError, SetupRequiredError

        raw = str(exc)
        if isinstance(exc, (ReconnectRequiredError, SetupRequiredError)):
            return raw
        if "401" in raw or "Unauthorized" in raw:
            return "Authentication failed — credentials may have expired."
        if "429" in raw or "Too Many Requests" in raw or "rate limited" in raw.lower():
            return "Rate limited — wait a minute and try again."
        if "403" in raw or "Forbidden" in raw:
            return "Permission denied — check API scopes."
        if "timeout" in raw.lower():
            return "Connection timed out."
        return raw

    @_serialized_sync
    def _start_sync(connector_id: str, instance: Any) -> str:
        """Spawn a background sync; returns ``"started"`` or ``"already_syncing"``.

        Records baseline items in ``_sync_state`` so GET /{id}/sync polls
        can compute "new this run" deltas, and translates exceptions into
        compact error strings. Both POST /connect (auto-ingest) and POST /sync (manual)
        route through here so they share guard, state, and error handling.
        """
        with _sync_lock:
            existing = _sync_threads.get(connector_id)
            if existing and existing.is_alive():
                return "already_syncing"
            # Detect a disconnect that completes while the checkpoint baseline
            # below is being read, before this start has published its thread.
            # Without a generation token that race can launch a writer after
            # disconnect has already purged the connector's indexed content.
            start_generation = _sync_generations.get(connector_id, 0)

        # Snapshot the prior checkpoint count so the GET handler can
        # report "X new this run" without each client tracking it.
        baseline_items = 0
        try:
            from alp.connectors.pipeline import IngestionPipeline
            from alp.connectors.store import KnowledgeStore
            from alp.connectors.sync_engine import SyncEngine

            with KnowledgeStore() as store:
                with SyncEngine(
                    pipeline=IngestionPipeline(store=store),
                ) as engine:
                    cp = engine.get_checkpoint(connector_id)
            if cp and cp.get("items_synced") is not None:
                baseline_items = int(cp["items_synced"])
        except Exception:  # noqa: BLE001
            baseline_items = 0

        cancel_event = threading.Event()

        def _run_sync() -> None:
            try:
                from alp.connectors.pipeline import IngestionPipeline
                from alp.connectors.store import KnowledgeStore
                from alp.connectors.sync_engine import SyncEngine
                from alp.tools.storage.embeddings import available_embedder

                with KnowledgeStore() as store:
                    with SyncEngine(
                        pipeline=IngestionPipeline(
                            store=store, embedder=available_embedder()
                        ),
                    ) as engine:
                        engine.sync(instance, cancel_event=cancel_event)
                final_state = "cancelled" if cancel_event.is_set() else "complete"
                logger.info("Sync %s for %s", final_state, connector_id)
                _publish_sync_state(
                    connector_id,
                    start_generation,
                    {
                        "state": final_state,
                        "error": None,
                        "baseline_items": baseline_items,
                    },
                )
            except Exception as exc:
                if cancel_event.is_set():
                    _publish_sync_state(
                        connector_id,
                        start_generation,
                        {
                            "state": "cancelled",
                            "error": None,
                            "baseline_items": baseline_items,
                        },
                    )
                    return
                error_msg = _sync_error_message(exc)
                logger.error("Sync failed for %s: %s", connector_id, error_msg)
                _publish_sync_state(
                    connector_id,
                    start_generation,
                    {
                        "state": "error",
                        "error": error_msg,
                        "baseline_items": baseline_items,
                    },
                )

        t = threading.Thread(target=_run_sync, daemon=True)
        with _sync_lock:
            if _sync_generations.get(connector_id, 0) != start_generation:
                return "cancelled"
            existing = _sync_threads.get(connector_id)
            if existing and existing.is_alive():
                return "already_syncing"
            _sync_state[connector_id] = {
                "state": "syncing",
                "error": None,
                "baseline_items": baseline_items,
            }
            _sync_cancel_events[connector_id] = cancel_event
            _sync_threads[connector_id] = t
            t.start()
        return "started"

    def _stop_sync(connector_id: str) -> bool:
        """Cancel the connector's sync and wait for it; whether one was running.

        Raises HTTP 409 when the worker has not stopped in time. The connector
        then stays in the "stopping" state, with its connection and indexed
        content as they were, until a disconnect completes.
        """
        with _sync_lock:
            _sync_generations[connector_id] = _sync_generations.get(connector_id, 0) + 1
            cancel_event = _sync_cancel_events.get(connector_id)
            sync_thread = _sync_threads.get(connector_id)
            if cancel_event is not None:
                cancel_event.set()
            running = sync_thread is not None and sync_thread.is_alive()
            if running:
                previous_state = _sync_state.get(connector_id, {})
                _sync_state[connector_id] = {
                    **previous_state,
                    "state": "stopping",
                    "error": None,
                }

        if running:
            sync_thread.join(timeout=_SYNC_STOP_TIMEOUT_SECONDS)
            if sync_thread.is_alive():
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Sync for '{connector_id}' is still stopping; "
                        "indexed content was not purged"
                    ),
                )
        return running

    def _forget_sync(connector_id: str) -> None:
        """Drop the state of a stopped sync, so that a new one can start."""
        with _sync_lock:
            _sync_cancel_events.pop(connector_id, None)
            _sync_threads.pop(connector_id, None)
            _sync_state.pop(connector_id, None)

    def _purge(connector_id: str, instance: Any) -> None:
        """Delete what the connector indexed and its sync checkpoint.

        The routine is shared with ``alp connect``; it keeps a source another
        connected connector also writes (Gmail OAuth and Gmail IMAP both
        write source='gmail'), judged by the cached instances here.
        """
        from alp.connectors.purge import purge_connector_data

        purge_connector_data(
            connector_id,
            instance,
            is_connected=lambda other_id: _get_or_create(other_id).is_connected(),
        )

    # ------------------------------------------------------------------
    # Endpoints
    # ------------------------------------------------------------------

    # The read endpoints are plain ``def`` handlers, so FastAPI runs them in
    # its threadpool: they open SQLite stores and call connector code that may
    # block (Apple Music's status runs osascript, OAuth setup reads the
    # keychain), which must not stall the event loop.

    @router.get("")
    def list_connectors():
        """List all registered connectors with their connection status."""
        _ensure_connectors_registered()
        results = []
        for key in sorted(ConnectorRegistry.keys()):
            try:
                instance = _get_or_create(key)
                results.append(_connector_summary(key, instance))
            except Exception:
                results.append(
                    {
                        "connector_id": key,
                        "display_name": key,
                        "auth_type": "unknown",
                        "connected": False,
                        "syncs": True,
                    }
                )
        return {"connectors": results}

    @router.get("/{connector_id}")
    def connector_detail(connector_id: str, request: Request):
        """Return detail for a single connector."""
        _ensure_connectors_registered()
        if not ConnectorRegistry.contains(connector_id):
            raise HTTPException(
                status_code=404,
                detail=f"Connector '{connector_id}' not found",
            )
        instance = _get_or_create(connector_id)

        # Try to get an OAuth URL if applicable; ignore errors for non-OAuth
        # connectors.
        auth_url: str | None = None
        try:
            auth_url = instance.auth_url()
        except (NotImplementedError, Exception):
            pass

        # The live tools agents get while the connector is connected. Listing
        # them may contact the service once (Google's MCP servers; cached).
        tools: list[dict[str, Any]] = []
        if instance.is_connected():
            try:
                for tool in instance.agent_tools():
                    spec = tool.spec
                    tools.append(
                        {
                            "name": spec.name,
                            "description": spec.description,
                            "writes": bool(spec.metadata.get("writes", False)),
                        }
                    )
            except Exception:
                logger.warning(
                    "Could not list the agent tools of %s", connector_id, exc_info=True
                )

        # Include OAuth provider setup info if applicable
        oauth_setup = None
        try:
            from alp.connectors.oauth import (
                get_client_credentials,
                get_provider_for_connector,
            )

            provider = get_provider_for_connector(connector_id)
            if provider:
                has_creds = get_client_credentials(provider) is not None
                oauth_setup = {
                    "provider": provider.name,
                    "setup_url": provider.setup_url,
                    "setup_hint": provider.setup_hint,
                    # The UI runs the server flow, so the OAuth app must allow
                    # this redirect URI (``setup_hint`` may describe the CLI's).
                    # It is the provider's, the same on every Google card.
                    "redirect_uri": _oauth_callback_url(request, provider.name),
                    "has_credentials": has_creds,
                }
        except Exception:
            pass

        return {
            "connector_id": connector_id,
            "display_name": getattr(instance, "display_name", connector_id),
            "auth_type": getattr(instance, "auth_type", "unknown"),
            "connected": instance.is_connected(),
            "auth_url": auth_url,
            "syncs": bool(getattr(instance, "syncs", True)),
            "tools": tools,
            "oauth_setup": oauth_setup,
        }

    @router.post("/{connector_id}/connect")
    @_serialized_sync
    def connect_connector(connector_id: str, req: ConnectRequest, request: Request):
        """Connect a connector using the supplied credentials.

        Choosing a folder needs the operator session or a workspace root
        (:func:`~alp.server.path_access.require_path_access`). A connector
        that reads an app or folder of this computer without a credential
        (iMessage, the Apple apps, iCloud Drive) needs the operator session:
        whoever connects it can read the content back through search and
        chat. Pointing a connected folder or mailbox connector at another one
        stops its sync and deletes what it indexed before the new source is
        synced, as a disconnect would.

        A plain ``def``: FastAPI runs it in its threadpool. Connecting
        validates credentials over the network (``set_token``,
        ``configure``, ``handle_callback``, IMAP login), resolves DNS, reads
        the filesystem and opens SQLite, none of which may block the event
        loop.
        """
        _ensure_connectors_registered()
        if not ConnectorRegistry.contains(connector_id):
            raise HTTPException(
                status_code=404,
                detail=f"Connector '{connector_id}' not found",
            )
        _reject_pending_disconnect(connector_id)
        instance = _get_or_create(connector_id)
        switching = False
        interrupted = False

        try:
            auth_type = getattr(instance, "auth_type", "unknown")

            if auth_type == "filesystem":
                if not req.path or not req.path.strip():
                    raise HTTPException(
                        status_code=400, detail="A folder path is required"
                    )
                require_path_access(request, req.path)
            elif auth_type == "local" and not getattr(instance, "public_source", False):
                require_operator(request)

            switching = _switches_source(connector_id, req)
            if switching:
                # The worker reads through this instance: it must not go on
                # with the old position in the new source.
                interrupted = _stop_sync(connector_id)
                _forget_sync(connector_id)

            if auth_type == "filesystem":
                # Filesystem connectors read one folder. ``set_path``
                # validates it (absolute, existing, no ``..``) and saves it
                # under the config dir, so it survives a restart.
                set_path = getattr(instance, "set_path", None)
                if not callable(set_path):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Connector '{connector_id}' does not take a folder",
                    )
                set_path(req.path)

            elif auth_type == "oauth":
                # A pasted ``client_id:client_secret`` pair is NOT a completed
                # OAuth credential — it is the app registration. Persist it and
                # hand the UI a directive to run the in-process browser consent
                # flow (/oauth/start → /oauth/{provider}/callback), which is the
                # only path that exchanges a code for an access_token. A connector-run
                # browser and callback server cannot complete inside the bundled
                # desktop app, so the connector would never connect (issue #512).
                directive = _maybe_oauth_client_pair(connector_id, req)
                if directive is not None:
                    return directive
                if (
                    req.email
                    and req.password
                    and hasattr(instance, "connect_with_credentials")
                ):
                    connection_options: dict[str, Any] = {}
                    # Only the generic IMAP connector accepts a user-selected
                    # network endpoint. Its connector implementation applies
                    # the server-side public-address policy and DNS pinning.
                    if connector_id == "imap":
                        connection_options = {
                            "imap_host": req.host or "",
                            "imap_port": req.port,
                            "imap_security": req.security or "",
                        }
                    instance.connect_with_credentials(
                        req.email,
                        req.password,
                        **connection_options,
                    )
                elif req.code or req.token:
                    # A pasted credential (the Notion secret, the Slack user
                    # token, the Granola API key, a Dropbox access token) or an
                    # authorization code from the CLI redirect (Google,
                    # Spotify, Strava). ``handle_callback`` checks it before
                    # anything touches disk; a refusal raises and becomes
                    # HTTP 400 below, leaving a saved credential intact.
                    instance.handle_callback(req.code or req.token)

            elif connector_id in {"github_notifications", "oura"}:
                if not req.token:
                    raise HTTPException(status_code=400, detail="A token is required")
                # These token connectors persist their credentials themselves;
                # they intentionally do not expose the OAuth-only ``_token``
                # attribute or ``handle_callback`` hook.
                instance.set_token(req.token)

            elif connector_id == "weather":
                if not req.token:
                    raise HTTPException(
                        status_code=400, detail="An OpenWeather API key is required"
                    )
                location = (req.config or {}).get("location")
                if not isinstance(location, str) or not location.strip():
                    raise HTTPException(
                        status_code=400, detail="A weather location is required"
                    )
                instance.configure(api_key=req.token, location=location)

            elif connector_id == "news_rss":
                feeds = (req.config or {}).get("feeds")
                if not isinstance(feeds, list):
                    raise HTTPException(
                        status_code=400, detail="At least one RSS feed URL is required"
                    )
                instance.configure(feeds)

            elif auth_type == "local":
                # Apple apps, iMessage, iCloud Drive and Hacker News take no
                # credential, so this click is the user's opt-in. It is
                # stored, then checked: when ALP can't read the connector the
                # opt-in is deleted again and the 400 says what to fix
                # (Full Disk Access, a missing app or database).
                from alp.connectors._local_access import connect_local

                connect_local(connector_id, instance)

            else:
                raise HTTPException(
                    status_code=400,
                    detail=f"Connector '{connector_id}' cannot be connected here",
                )

        except Exception as exc:
            if interrupted:
                # The old source is still the connected one: go on with it.
                _start_sync(connector_id, instance)
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(status_code=400, detail=str(exc))

        if switching:
            try:
                _purge(connector_id, instance)
            except Exception as exc:  # noqa: BLE001
                logger.exception("Cleanup of the old source of %s", connector_id)
                raise HTTPException(
                    status_code=500,
                    detail=(
                        "Connected, but deleting what was indexed from the "
                        f"previous source failed: {exc}. Disconnect and connect "
                        "again."
                    ),
                )

        # Auto-trigger a full backfill on a successful connect. Routed
        # through the same _start_sync helper that POST /sync uses so the
        # connection's progress is visible to GET /{id}/sync polling
        # immediately — the user shouldn't have to click "Sync Now". A
        # tools-only connector (``syncs = False``) has nothing to index.
        sync_status: str | None = None
        if instance.is_connected() and getattr(instance, "syncs", True):
            sync_status = _start_sync(connector_id, instance)

        return {
            "connector_id": connector_id,
            "connected": instance.is_connected(),
            "status": "connected" if instance.is_connected() else "pending",
            "sync_status": sync_status,
        }

    @router.post("/{connector_id}/disconnect")
    @_serialized_sync
    def disconnect_connector(connector_id: str):
        """Disconnect a connector and clear its credentials."""
        _ensure_connectors_registered()
        if not ConnectorRegistry.contains(connector_id):
            raise HTTPException(
                status_code=404,
                detail=f"Connector '{connector_id}' not found",
            )
        instance = _get_or_create(connector_id)
        _stop_sync(connector_id)

        # Only revoke/delete credentials after the worker has relinquished
        # the old connection.  A timeout must leave the connector usable and
        # reject reconnect attempts, rather than silently switching source
        # state underneath a still-running writer.
        try:
            instance.disconnect()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

        # Purge only now that the in-flight writer has stopped.
        try:
            _purge(connector_id, instance)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Disconnect cleanup failed for %s", connector_id)
            raise HTTPException(
                status_code=500,
                detail=f"Disconnected, but indexed-data cleanup failed: {exc}",
            )

        _forget_sync(connector_id)

        return {
            "connector_id": connector_id,
            "connected": False,
            "status": "disconnected",
        }

    @router.post("/{connector_id}/oauth/start")
    def oauth_start(connector_id: str, request: Request) -> dict[str, str]:
        """Return the provider's consent URL for this connector.

        A JSON call (not a browser navigation) so it carries the client's API
        key. The URL holds a single-use ``state``, which records this
        connector; the provider sends the browser back to the provider's
        callback, /v1/connectors/oauth/{provider}/callback, with it. For a
        PKCE provider it also holds the code challenge, and the verifier
        stays with the state until the callback redeems the code.
        """
        from alp.connectors.oauth import (
            consent_url,
            get_client_credentials,
            get_provider_for_connector,
            pkce_pair,
        )

        _ensure_connectors_registered()
        if not ConnectorRegistry.contains(connector_id):
            raise HTTPException(404, f"Connector '{connector_id}' not found")

        provider = get_provider_for_connector(connector_id)
        if not provider:
            raise HTTPException(400, f"No OAuth provider for '{connector_id}'")

        creds = get_client_credentials(provider)
        if not creds:
            raise HTTPException(
                400,
                f"No client credentials configured for {provider.display_name}. "
                f"Set up at: {provider.setup_url}",
            )

        client_id, _ = creds
        callback_url = _oauth_callback_url(request, provider.name)
        code_verifier, code_challenge = pkce_pair() if provider.pkce else ("", "")
        state = _issue_oauth_state(
            provider.name, connector_id, callback_url, code_verifier
        )
        return {
            "auth_url": consent_url(
                provider,
                client_id,
                callback_url,
                state=state,
                code_challenge=code_challenge,
            )
        }

    @router.get("/oauth/{provider_name}/callback")
    @_serialized_sync
    def oauth_callback(
        provider_name: str,
        code: str = "",
        error: str = "",
        state: str = "",
    ):
        """Handle the OAuth callback from *provider_name*.

        One callback per provider, whichever card started the sign-in: the
        ``state`` names that card. Exempt from API-key auth (the provider's
        redirect cannot carry it); the single-use ``state`` from
        ``oauth_start`` authenticates it instead, and only a state issued for
        this provider is accepted.
        """
        from html import escape

        from fastapi.responses import HTMLResponse

        from alp.connectors.oauth import (
            _CONNECTORS_DIR,
            _exchange_token,
            get_client_credentials,
            get_provider_for_connector,
            require_access_token,
            save_tokens,
        )

        _ensure_connectors_registered()

        flow = _consume_oauth_state(state, provider_name)
        if flow is None:
            return HTMLResponse(
                content=_oauth_result_page(
                    "Authorization Expired",
                    "This sign-in link is invalid or has expired. "
                    "Start the connection again from ALP.",
                    ok=False,
                ),
                status_code=400,
            )

        connector_id = flow.connector_id
        _reject_pending_disconnect(connector_id)

        # ``error`` and exception text are attacker-influenced (anyone can open
        # this URL) and the page allows inline script: always HTML-escape them.
        if error:
            _style = "font-family:system-ui;text-align:center;padding:60px"
            return HTMLResponse(
                content=(
                    f"<html><body style='{_style}'>"
                    f"<h2 style='color:#ef4444'>Authorization Failed</h2>"
                    f"<p>{escape(error)}</p>"
                    "<script>setTimeout(()=>window.close(),3000)</script>"
                    "</body></html>"
                ),
                status_code=400,
            )

        if not code:
            raise HTTPException(400, "Missing authorization code")

        provider = get_provider_for_connector(connector_id)
        if not provider:
            raise HTTPException(400, f"No OAuth provider for '{connector_id}'")

        creds = get_client_credentials(provider)
        if not creds:
            raise HTTPException(400, "No client credentials configured")

        client_id, client_secret = creds

        try:
            # Synchronous HTTP with a 30 s timeout; this handler runs in the
            # threadpool, off the event loop.
            tokens = _exchange_token(
                provider,
                code,
                client_id,
                client_secret,
                flow.redirect_uri,
                code_verifier=flow.code_verifier,
            )
            access_token = require_access_token(tokens)
        except Exception as exc:
            _style = "font-family:system-ui;text-align:center;padding:60px"
            return HTMLResponse(
                content=(
                    f"<html><body style='{_style}'>"
                    f"<h2 style='color:#ef4444'>Token Exchange Failed</h2>"
                    f"<p>{escape(str(exc))}</p>"
                    "</body></html>"
                ),
                status_code=500,
            )

        payload = {
            "access_token": access_token,
            "refresh_token": tokens.get("refresh_token", ""),
            "token_type": tokens.get("token_type", "Bearer"),
            "expires_in": tokens.get("expires_in", 3600),
            "client_id": client_id,
            "client_secret": client_secret,
        }

        # One Google sign-in connects every Google source: the token goes to
        # each of the provider's credential files.
        for filename in provider.credential_files:
            save_tokens(str(_CONNECTORS_DIR / filename), payload)

        # Drop the cached instances so they pick up the new credentials.
        for cid in provider.connector_ids:
            _instances.pop(cid, None)

        _style = "font-family:system-ui;text-align:center;padding:60px"
        return HTMLResponse(
            content=(
                f"<html><body style='{_style}'>"
                "<h2 style='color:#22c55e'>Connected!</h2>"
                "<p>You can close this tab and return to ALP.</p>"
                "<script>setTimeout(()=>window.close(),2000)</script>"
                "</body></html>"
            )
        )

    @router.post("/{connector_id}/sync")
    @_serialized_sync
    def trigger_sync(connector_id: str) -> dict[str, Any]:
        """Trigger a sync in the background and return immediately."""
        _ensure_connectors_registered()
        if not ConnectorRegistry.contains(connector_id):
            raise HTTPException(
                status_code=404,
                detail=f"Connector '{connector_id}' not found",
            )
        inst = _get_or_create(connector_id)
        _reject_pending_disconnect(connector_id)
        if not inst.is_connected():
            raise HTTPException(
                status_code=400,
                detail=f"Connector '{connector_id}' is not connected",
            )
        if not getattr(inst, "syncs", True):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"{getattr(inst, 'display_name', connector_id)} only gives "
                    "agents tools; it has nothing to sync"
                ),
            )
        status = _start_sync(connector_id, inst)
        return {"connector_id": connector_id, "status": status}

    @router.get("/{connector_id}/sync")
    def sync_status(connector_id: str):
        """Return the current sync status for a connector."""
        _ensure_connectors_registered()
        if not ConnectorRegistry.contains(connector_id):
            raise HTTPException(
                status_code=404,
                detail=f"Connector '{connector_id}' not found",
            )
        instance = _get_or_create(connector_id)
        try:
            status = instance.sync_status()
        except Exception as exc:
            raise HTTPException(status_code=500, detail=str(exc))

        # Override with router-level sync state (background thread tracking)
        bg = _sync_state.get(connector_id, {})
        bg_thread = _sync_threads.get(connector_id)
        is_bg_running = bg_thread is not None and bg_thread.is_alive()

        # Fall back to the SyncEngine's persistent checkpoint for items_synced
        # and last_sync. The connector's own sync_status() only reflects state
        # accumulated since the current connector instance was created, so a
        # fresh process / fresh `_get_or_create` flips back to zeros even when
        # tens of thousands of items have already been ingested historically.
        # The checkpoint table is the source of truth.
        checkpoint: dict[str, Any] | None = None
        oldest_item_date: str | None = None
        try:
            from alp.connectors.pipeline import IngestionPipeline
            from alp.connectors.store import KnowledgeStore
            from alp.connectors.sync_engine import SyncEngine

            with KnowledgeStore() as store:
                with SyncEngine(
                    pipeline=IngestionPipeline(store=store),
                ) as engine:
                    checkpoint = engine.get_checkpoint(connector_id)

                from alp.connectors.purge import connector_sources

                sources = connector_sources(connector_id, instance)
                placeholders = ", ".join("?" for _ in sources)
                row = store._conn.execute(
                    "SELECT MIN(timestamp) FROM knowledge_chunks "
                    f"WHERE source IN ({placeholders}) AND timestamp != '' "
                    "AND deleted_at IS NULL",
                    sources,
                ).fetchone()
                if row is not None and row[0]:
                    oldest_item_date = str(row[0])
        except Exception:  # noqa: BLE001
            checkpoint = None

        # Prefer the checkpoint's items_synced — it is the running cumulative
        # total across every sync this connector has ever run. The connector
        # instance's own counter only tracks what *this* in-memory run has
        # processed, so after a fresh sync of 30 new emails the connector
        # reports 30 while the checkpoint reflects the correct 8,626 total.
        if checkpoint and checkpoint.get("items_synced") is not None:
            items_synced = int(checkpoint["items_synced"])
        else:
            items_synced = status.items_synced
        # items_total reflects the connector's currently-known target for
        # this sync run (e.g. number of IMAP message IDs matched). Leave it
        # at 0 when unknown — the UI uses items_synced >= items_total > 0 as
        # the "complete inbox" signal, which would spuriously fire on every
        # page load if we masked the zero with items_synced as a fallback.
        items_total = status.items_total
        last_sync_str: str | None
        if status.last_sync:
            last_sync_str = status.last_sync.isoformat()
        elif checkpoint and checkpoint.get("last_sync"):
            last_sync_str = checkpoint["last_sync"]
        else:
            last_sync_str = None

        # Determine effective state
        if _disconnect_pending(connector_id):
            effective_state = "stopping"
        elif is_bg_running:
            effective_state = "syncing"
        elif bg.get("state") == "error":
            effective_state = "error"
        elif status.state != "idle":
            effective_state = status.state
        else:
            effective_state = status.state

        # Use the bg error if the connector doesn't have one
        effective_error = (
            status.error or bg.get("error") or (checkpoint or {}).get("error")
        )

        # Items processed during the *current* (or just-finished) run = total
        # minus the baseline captured when this sync was kicked off. This
        # lets the UI surface "30 new emails (8,623 total indexed)" without
        # the client having to track its own baseline.
        baseline_items = bg.get("baseline_items")
        new_items_synced: int | None = None
        if isinstance(baseline_items, int):
            new_items_synced = max(0, items_synced - baseline_items)

        return {
            "connector_id": connector_id,
            "state": effective_state,
            "items_synced": items_synced,
            "items_total": items_total,
            "new_items_synced": new_items_synced,
            "last_sync": last_sync_str,
            "oldest_item_date": oldest_item_date,
            "error": effective_error,
        }

    return router


__all__ = ["ConnectRequest", "create_connectors_router"]
