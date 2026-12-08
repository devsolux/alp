"""Apple Music connector -- reads tracks from the local Music.app via JXA.

Uses ``osascript -l JavaScript`` to query Music.app on macOS. No API keys or
network access; everything stays local. The library is found by its source
kind (``library``), not by the playlist's name, which macOS localizes
("Mediathek" on a German Mac). Each track property is read for the whole
library in one Apple event, and dates come back as ISO 8601, so the user's
date format does not matter.

The sync reads the library only while Music is running: it never opens the
app. The agent tools search the library, show what is playing, and play or
pause.

Requires macOS and the Automation permission for Music (System Settings >
Privacy & Security > Automation).
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

from alp.connectors import _apple, _local_access
from alp.connectors._stubs import BaseConnector, Document, SyncStatus, to_utc
from alp.core.registry import ConnectorRegistry

logger = logging.getLogger(__name__)

_APP = "Music"

# ---------------------------------------------------------------------------
# JXA scripts (static; values arrive as JSON in argv[0])
# ---------------------------------------------------------------------------

# Music's scripting dictionary (sdef /System/Applications/Music.app): a
# ``source`` of kind ``library`` holds the ``library playlist``; ``track`` has
# ``name``, ``artist``, ``album``, ``duration``, ``genre``, ``played count``,
# ``played date`` and ``database ID``; the application has ``player state``,
# ``current track``, ``player position`` and the ``search``, ``play`` and
# ``pause`` commands.
_JS_COMMON = r"""
function library(M) {
  var sources = M.sources();
  for (var i = 0; i < sources.length; i++) {
    if (sources[i].kind() === "library") return sources[i].libraryPlaylists[0];
  }
  throw new Error("ALP:Music has no library.");
}
function trackInfo(t) {
  return {database_id: t.databaseID(), name: t.name(), artist: t.artist(),
          album: t.album(), duration: t.duration()};
}
function nowPlaying(M) {
  if (!M.running()) return {running: false};
  var out = {running: true, state: M.playerState()};
  if (out.state !== "stopped") {
    try {
      out.track = trackInfo(M.currentTrack());
      out.position = M.playerPosition();
    } catch (e) {}
  }
  return out;
}
"""

_JS_LIBRARY = (
    _JS_COMMON
    + r"""
function run(argv) {
  var M = Application("Music");
  if (!M.running()) {
    throw new Error("ALP:Music is not running. Open the Music app, then sync again.");
  }
  var t = library(M).tracks;
  var cols = {
    name: t.name(), artist: t.artist(), album: t.album(), duration: t.duration(),
    genre: t.genre(), played_count: t.playedCount(), played_date: t.playedDate()
  };
  var n = cols.name.length;
  for (var key in cols) {
    if (cols[key].length !== n) {
      throw new Error("ALP:The Music library changed while ALP read it. Try again.");
    }
  }
  return JSON.stringify(cols);
}
"""
)

_JS_SEARCH = (
    _JS_COMMON
    + r"""
function run(argv) {
  var p = JSON.parse(argv[0]);
  var M = Application("Music");
  var found = M.search(library(M), {for: p.query}) || [];
  var out = [];
  for (var i = 0; i < found.length && out.length < p.limit; i++) {
    var info = trackInfo(found[i]);
    info.played_count = found[i].playedCount();
    out.push(info);
  }
  return JSON.stringify({count: found.length, tracks: out});
}
"""
)

_JS_NOW_PLAYING = (
    _JS_COMMON
    + r"""
function run(argv) {
  return JSON.stringify(nowPlaying(Application("Music")));
}
"""
)

_JS_PLAY = (
    _JS_COMMON
    + r"""
function run(argv) {
  var p = JSON.parse(argv[0]);
  var M = Application("Music");
  if (p.database_id) {
    var hits = library(M).tracks.whose({databaseID: p.database_id})();
    if (!hits.length) throw new Error("ALP:No track in the library has that id.");
    M.play(hits[0]);
  } else if (p.query) {
    var found = M.search(library(M), {for: p.query}) || [];
    if (!found.length) {
      throw new Error("ALP:Nothing in the library matches " +
                      JSON.stringify(p.query) + ".");
    }
    M.play(found[0]);
  } else {
    M.play();
  }
  return JSON.stringify(nowPlaying(M));
}
"""
)

_JS_PAUSE = (
    _JS_COMMON
    + r"""
function run(argv) {
  var M = Application("Music");
  if (M.running()) M.pause();
  return JSON.stringify(nowPlaying(M));
}
"""
)

ALL_SCRIPTS = {
    "library": _JS_LIBRARY,
    "search": _JS_SEARCH,
    "now_playing": _JS_NOW_PLAYING,
    "play": _JS_PLAY,
    "pause": _JS_PAUSE,
}


def _music_api(
    action: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = _apple.TOOL_TIMEOUT,
) -> Any:
    """Run the Music script for *action* (patched in tests)."""
    return _apple.run_jxa(ALL_SCRIPTS[action], payload, app=_APP, timeout=timeout)


def _track_doc_id(name: str, artist: str) -> str:
    """Deterministic doc_id from track name + artist."""
    key = f"{name}:{artist}"
    h = hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]
    return f"apple_music-{h}"


def _now_playing_result(raw: Any) -> dict[str, Any]:
    state = raw if isinstance(raw, dict) else {}
    if not state.get("running"):
        return {"running": False, "state": "not running"}
    return state


# ---------------------------------------------------------------------------
# AppleMusicConnector
# ---------------------------------------------------------------------------


@ConnectorRegistry.register("apple_music")
class AppleMusicConnector(BaseConnector):
    """Read tracks from the local Music.app library via JXA.

    Only works on macOS, where ``osascript`` and Music.app ship with the OS.
    """

    connector_id = "apple_music"
    display_name = "Apple Music"
    auth_type = "local"

    def __init__(self) -> None:
        self._status = SyncStatus()

    # ------------------------------------------------------------------
    # BaseConnector interface
    # ------------------------------------------------------------------

    def is_connected(self) -> bool:
        """True once the user connected Music, on a Mac with the app.

        Reads the opt-in and makes two ``stat`` calls; runs no script.
        """
        return (
            _local_access.granted(self.connector_id)
            and _apple.is_macos()
            and _apple.app_installed(_APP)
        )

    def disconnect(self) -> None:
        """Forget the opt-in; macOS keeps the Automation permission."""
        _local_access.revoke(self.connector_id)

    def local_setup_problem(self) -> str | None:
        return _apple.app_problem(self.display_name, _APP)

    def sync(
        self,
        *,
        since: datetime | None = None,
        cursor: str | None = None,  # noqa: ARG002
    ) -> Iterator[Document]:
        """Query Music.app for all tracks and yield one Document per track.

        With *since*, tracks last played before it are skipped (tracks never
        played are always yielded; the pipeline skips unchanged ones). Raises
        :class:`~alp.connectors._apple.AppleError` when Music is not running
        or cannot be scripted.
        """
        self._status = SyncStatus(state="syncing")
        try:
            columns = _music_api("library", timeout=_apple.SYNC_TIMEOUT) or {}
        except Exception as exc:
            self._status.state = "error"
            self._status.error = str(exc)
            raise
        names = columns.get("name") or []
        self._status.items_total = len(names)
        since_utc = to_utc(since) if since is not None else None
        synced = 0

        def column(key: str, index: int) -> Any:
            values = columns.get(key) or []
            return values[index] if index < len(values) else None

        for index, raw_name in enumerate(names):
            name = str(raw_name or "").strip()
            artist = str(column("artist", index) or "").strip()
            album = str(column("album", index) or "").strip()
            genre = str(column("genre", index) or "").strip()
            try:
                duration_s = round(float(column("duration", index) or 0), 2)
            except (TypeError, ValueError):
                duration_s = 0.0
            try:
                play_count = int(column("played_count", index) or 0)
            except (TypeError, ValueError):
                play_count = 0
            played_date = _apple.parse_js_date(column("played_date", index))

            if since_utc is not None and played_date is not None:
                if played_date <= since_utc:
                    continue

            track_data = {
                "name": name,
                "artist": artist,
                "album": album,
                "duration_s": duration_s,
                "genre": genre,
                "play_count": play_count,
                "played_date": played_date.isoformat() if played_date else "never",
            }

            synced += 1
            self._status.items_synced = synced
            yield Document(
                doc_id=_track_doc_id(name, artist),
                source="apple_music",
                doc_type="track",
                content=json.dumps(track_data),
                title=f"{name} — {artist}",
                author=artist,
                timestamp=played_date or datetime.now(UTC),
                metadata={
                    "album": album,
                    "duration_s": duration_s,
                    "genre": genre,
                    "play_count": play_count,
                },
            )

        self._status.state = "idle"
        self._status.last_sync = datetime.now(UTC)
        self._status.error = None

    def sync_status(self) -> SyncStatus:
        """Return sync progress from the most recent :meth:`sync` call."""
        return self._status

    # ------------------------------------------------------------------
    # Agent tools
    # ------------------------------------------------------------------

    def agent_tools(self) -> list[Any]:
        tool = _apple.connector_tool
        schema = _apple.schema
        return [
            tool(
                self,
                "apple_music_search",
                "Search the Music library for songs, artists or albums. Opens "
                "Music when it is closed.",
                self._tool_search,
                schema(
                    {
                        "query": {"type": "string", "description": "What to look for."},
                        "limit": {
                            "type": "integer",
                            "description": "Maximum results (default 20, at most 100).",
                        },
                    },
                    ("query",),
                ),
            ),
            tool(
                self,
                "apple_music_now_playing",
                "Show what Music is playing.",
                self._tool_now_playing,
            ),
            tool(
                self,
                "apple_music_play",
                "Play a track from the library (by database_id from "
                "apple_music_search, or the first match of a query), or resume.",
                self._tool_play,
                schema(
                    {
                        "database_id": {
                            "type": "integer",
                            "description": "Track id from apple_music_search.",
                        },
                        "query": {
                            "type": "string",
                            "description": "Play the first library match.",
                        },
                    }
                ),
                writes=True,
            ),
            tool(
                self,
                "apple_music_pause",
                "Pause Music.",
                self._tool_pause,
                writes=True,
            ),
        ]

    def _tool_search(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        payload = {
            "query": at.require_str(params, "query", max_len=200),
            "limit": at.bounded_int(params, "limit", default=20, low=1, high=100),
        }
        return _music_api("search", payload) or {"count": 0, "tracks": []}

    def _tool_now_playing(self) -> Any:
        return _now_playing_result(_music_api("now_playing"))

    def _tool_play(self, **params: Any) -> Any:
        at = _apple.agent_tools_module()
        payload: dict[str, Any] = {}
        database_id = params.get("database_id")
        if database_id is not None:
            if isinstance(database_id, bool) or not isinstance(database_id, int):
                raise _apple.tool_error("'database_id' must be an integer.")
            if database_id <= 0:
                raise _apple.tool_error("'database_id' must be positive.")
            payload["database_id"] = database_id
        query = at.optional_str(params, "query", max_len=200)
        if query:
            payload["query"] = query
        if len(payload) > 1:
            raise _apple.tool_error("Pass 'database_id' or 'query', not both.")
        return _now_playing_result(_music_api("play", payload))

    def _tool_pause(self) -> Any:
        return _now_playing_result(_music_api("pause"))
