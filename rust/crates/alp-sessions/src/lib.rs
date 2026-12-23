//! ALP Sessions — cross-channel persistent session management.
//!
//! Port of `src/alp/sessions/` from Python.
//! Provides SQLite-backed session storage with identity consolidation,
//! message decay, and cross-channel user linking.

use rusqlite::{Connection, OptionalExtension, Transaction, TransactionBehavior, params};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fmt;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

fn now_secs() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

// ---------------------------------------------------------------------------
// Errors
// ---------------------------------------------------------------------------

/// Why a [`SessionStore`] operation failed.
#[derive(Debug)]
pub enum SessionError {
    /// The directory for the database file could not be created.
    CreateDir {
        path: PathBuf,
        source: std::io::Error,
    },
    /// SQLite could not open the database or run a statement.
    Sqlite(rusqlite::Error),
    /// No session has this id.
    SessionNotFound(String),
    /// The session has no checkpoint with this id.
    CheckpointNotFound {
        session_id: String,
        checkpoint_id: String,
    },
}

impl fmt::Display for SessionError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::CreateDir { path, source } => write!(
                f,
                "cannot create the session database directory {}: {source}",
                path.display()
            ),
            Self::Sqlite(e) => write!(f, "session database error: {e}"),
            Self::SessionNotFound(session_id) => write!(f, "session '{session_id}' not found"),
            Self::CheckpointNotFound {
                session_id,
                checkpoint_id,
            } => write!(
                f,
                "checkpoint '{checkpoint_id}' not found in session '{session_id}'"
            ),
        }
    }
}

impl std::error::Error for SessionError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::CreateDir { source, .. } => Some(source),
            Self::Sqlite(e) => Some(e),
            Self::SessionNotFound(_) | Self::CheckpointNotFound { .. } => None,
        }
    }
}

impl From<rusqlite::Error> for SessionError {
    fn from(e: rusqlite::Error) -> Self {
        Self::Sqlite(e)
    }
}

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SessionCheckpoint {
    pub checkpoint_id: String,
    pub session_id: String,
    pub label: String,
    pub message_count: usize,
    pub created_at: f64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SessionIdentity {
    pub user_id: String,
    pub display_name: String,
    pub channel_ids: HashMap<String, String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SessionMessage {
    pub role: String,
    pub content: String,
    pub channel: String,
    pub timestamp: f64,
    pub metadata: HashMap<String, serde_json::Value>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Session {
    pub session_id: String,
    pub identity: SessionIdentity,
    pub messages: Vec<SessionMessage>,
    pub created_at: f64,
    pub last_activity: f64,
    pub metadata: HashMap<String, serde_json::Value>,
}

// ---------------------------------------------------------------------------
// SessionStore
// ---------------------------------------------------------------------------

/// How many of the replaced messages a consolidation summary quotes.
const SUMMARY_MESSAGES: usize = 10;

/// How many characters of each one it quotes.
const SUMMARY_MESSAGE_CHARS: usize = 100;

pub struct SessionStore {
    conn: Connection,
    max_age_hours: f64,
    consolidation_threshold: usize,
}

impl SessionStore {
    /// Open (or create) the store at `db_path`, creating its directory.
    /// `":memory:"` opens a private in-memory database.
    pub fn new(
        db_path: &str,
        max_age_hours: f64,
        consolidation_threshold: usize,
    ) -> Result<Self, SessionError> {
        let conn = if db_path == ":memory:" {
            Connection::open_in_memory()?
        } else {
            if let Some(parent) = Path::new(db_path).parent() {
                std::fs::create_dir_all(parent).map_err(|source| SessionError::CreateDir {
                    path: parent.to_path_buf(),
                    source,
                })?;
            }
            Connection::open(db_path)?
        };

        conn.execute_batch(
            "CREATE TABLE IF NOT EXISTS sessions (
                session_id   TEXT PRIMARY KEY,
                user_id      TEXT NOT NULL,
                display_name TEXT DEFAULT '',
                created_at   REAL NOT NULL,
                last_activity REAL NOT NULL,
                metadata_json TEXT DEFAULT '{}'
            );
            CREATE TABLE IF NOT EXISTS session_messages (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                role      TEXT NOT NULL,
                content   TEXT NOT NULL,
                channel   TEXT DEFAULT '',
                timestamp REAL NOT NULL,
                metadata_json TEXT DEFAULT '{}',
                FOREIGN KEY (session_id) REFERENCES sessions(session_id)
            );
            CREATE TABLE IF NOT EXISTS channel_links (
                session_id      TEXT NOT NULL,
                channel         TEXT NOT NULL,
                channel_user_id TEXT NOT NULL,
                PRIMARY KEY (channel, channel_user_id),
                FOREIGN KEY (session_id) REFERENCES sessions(session_id)
            );
            CREATE INDEX IF NOT EXISTS idx_messages_session
                ON session_messages(session_id);
            CREATE INDEX IF NOT EXISTS idx_sessions_activity
                ON sessions(last_activity);
            CREATE TABLE IF NOT EXISTS session_checkpoints (
                checkpoint_id TEXT PRIMARY KEY,
                session_id    TEXT NOT NULL,
                label         TEXT NOT NULL,
                message_count INTEGER NOT NULL,
                created_at    REAL NOT NULL,
                FOREIGN KEY (session_id) REFERENCES sessions(session_id)
            );
            CREATE INDEX IF NOT EXISTS idx_checkpoints_session
                ON session_checkpoints(session_id);",
        )?;

        Ok(Self {
            conn,
            max_age_hours,
            consolidation_threshold,
        })
    }

    /// Look up the session linked to the (channel, channel_user_id) pair,
    /// or create a fresh one. A link to a session that no longer exists is
    /// replaced by the fresh session.
    pub fn get_or_create(
        &self,
        user_id: &str,
        channel: &str,
        channel_user_id: &str,
        display_name: &str,
    ) -> Result<Session, SessionError> {
        let linked: Option<String> = self
            .conn
            .query_row(
                "SELECT session_id FROM channel_links
                 WHERE channel = ?1 AND channel_user_id = ?2",
                params![channel, channel_user_id],
                |row| row.get(0),
            )
            .optional()?;

        if let Some(sid) = linked
            && let Some(session) = self.find_session(&sid)?
        {
            return Ok(session);
        }

        let session_id = uuid::Uuid::new_v4().to_string();
        let now = now_secs();

        let tx = self.conn.unchecked_transaction()?;
        tx.execute(
            "INSERT INTO sessions (session_id, user_id, display_name, created_at, last_activity)
             VALUES (?1, ?2, ?3, ?4, ?5)",
            params![session_id, user_id, display_name, now, now],
        )?;
        tx.execute(
            "INSERT OR REPLACE INTO channel_links (session_id, channel, channel_user_id)
             VALUES (?1, ?2, ?3)",
            params![session_id, channel, channel_user_id],
        )?;
        tx.commit()?;

        self.load_session(&session_id)
    }

    /// Persist a single message into a session.
    pub fn save_message(
        &self,
        session_id: &str,
        role: &str,
        content: &str,
        channel: &str,
    ) -> Result<(), SessionError> {
        let now = now_secs();

        self.conn.execute(
            "INSERT INTO session_messages (session_id, role, content, channel, timestamp)
             VALUES (?1, ?2, ?3, ?4, ?5)",
            params![session_id, role, content, channel, now],
        )?;

        self.conn.execute(
            "UPDATE sessions SET last_activity = ?1 WHERE session_id = ?2",
            params![now, session_id],
        )?;

        Ok(())
    }

    /// Collapse older messages into a single summary when the message count
    /// exceeds `consolidation_threshold`.
    ///
    /// The newest `consolidation_threshold / 2` messages stay. The summary
    /// comes before them and quotes the start of the first ten messages it
    /// replaces.
    pub fn consolidate(&self, session_id: &str) -> Result<(), SessionError> {
        // Take the write lock before reading, so that another connection
        // cannot change the messages between the read and the delete.
        let tx = Transaction::new_unchecked(&self.conn, TransactionBehavior::Immediate)?;
        let messages: Vec<(i64, String, String, f64)> = tx
            .prepare(
                "SELECT id, role, content, timestamp FROM session_messages
                 WHERE session_id = ?1
                 ORDER BY timestamp ASC, id ASC",
            )?
            .query_map(params![session_id], |row| {
                Ok((row.get(0)?, row.get(1)?, row.get(2)?, row.get(3)?))
            })?
            .collect::<Result<_, _>>()?;

        // Replacing a single message with its own summary saves nothing.
        if messages.len() <= self.consolidation_threshold || messages.len() < 2 {
            return Ok(());
        }
        let keep = self.consolidation_threshold / 2;
        let (old, kept) = messages.split_at(messages.len() - keep);
        let Some(&(_, _, _, first_timestamp)) = old.first() else {
            return Ok(());
        };

        for (id, ..) in old {
            tx.execute("DELETE FROM session_messages WHERE id = ?1", params![id])?;
        }

        let mut summary = format!("[consolidated {} earlier messages]", old.len());
        for (_, role, content, _) in old.iter().take(SUMMARY_MESSAGES) {
            let start: String = content.chars().take(SUMMARY_MESSAGE_CHARS).collect();
            summary.push_str(&format!("\n[{role}] {start}"));
        }
        // Messages are ordered by timestamp, and the first kept message can
        // have the same one as the messages before it.
        let timestamp = kept
            .first()
            .map_or(first_timestamp, |&(_, _, _, kept_timestamp)| {
                first_timestamp.min(kept_timestamp.next_down())
            });
        tx.execute(
            "INSERT INTO session_messages (session_id, role, content, channel, timestamp)
             VALUES (?1, 'system', ?2, '', ?3)",
            params![session_id, summary, timestamp],
        )?;
        tx.commit()?;
        Ok(())
    }

    /// Remove sessions older than `max_age_hours`, with their messages,
    /// checkpoints and channel links.
    /// Returns the number of decayed sessions.
    pub fn decay(&self, max_age_hours: Option<f64>) -> Result<usize, SessionError> {
        let hours = max_age_hours.unwrap_or(self.max_age_hours);
        let cutoff = now_secs() - hours * 3600.0;

        let expired: Vec<String> = self
            .conn
            .prepare("SELECT session_id FROM sessions WHERE last_activity < ?1")?
            .query_map(params![cutoff], |row| row.get::<_, String>(0))?
            .collect::<Result<_, _>>()?;

        let tx = self.conn.unchecked_transaction()?;
        for sid in &expired {
            tx.execute(
                "DELETE FROM session_messages WHERE session_id = ?1",
                params![sid],
            )?;
            tx.execute(
                "DELETE FROM session_checkpoints WHERE session_id = ?1",
                params![sid],
            )?;
            tx.execute(
                "DELETE FROM channel_links WHERE session_id = ?1",
                params![sid],
            )?;
            tx.execute("DELETE FROM sessions WHERE session_id = ?1", params![sid])?;
        }
        tx.commit()?;
        Ok(expired.len())
    }

    /// Associate an additional channel identity with an existing session.
    pub fn link_channel(
        &self,
        session_id: &str,
        channel: &str,
        channel_user_id: &str,
    ) -> Result<(), SessionError> {
        // A link to a missing session would leave the (channel,
        // channel_user_id) pair pointing nowhere. The bundled SQLite's
        // foreign key check also refuses it, but only as a generic
        // constraint failure, and not on a connection with foreign keys off.
        let exists = self
            .conn
            .query_row(
                "SELECT 1 FROM sessions WHERE session_id = ?1",
                params![session_id],
                |_| Ok(()),
            )
            .optional()?
            .is_some();
        if !exists {
            return Err(SessionError::SessionNotFound(session_id.to_owned()));
        }

        self.conn.execute(
            "INSERT OR REPLACE INTO channel_links (session_id, channel, channel_user_id)
             VALUES (?1, ?2, ?3)",
            params![session_id, channel, channel_user_id],
        )?;
        Ok(())
    }

    /// List sessions, optionally filtering to only those with recent activity.
    pub fn list_sessions(
        &self,
        active_only: bool,
        limit: usize,
    ) -> Result<Vec<Session>, SessionError> {
        // Bind the cutoff and the limit: formatted into the SQL text, an
        // infinite `max_age_hours` became `-inf` (not valid SQL) and a limit
        // above i64::MAX overflowed SQLite's integer.
        let cutoff = if active_only {
            now_secs() - self.max_age_hours * 3600.0
        } else {
            f64::NEG_INFINITY
        };
        let limit = i64::try_from(limit).unwrap_or(i64::MAX);

        let ids: Vec<String> = self
            .conn
            .prepare(
                "SELECT session_id FROM sessions
                 WHERE last_activity >= ?1
                 ORDER BY last_activity DESC LIMIT ?2",
            )?
            .query_map(params![cutoff, limit], |row| row.get::<_, String>(0))?
            .collect::<Result<_, _>>()?;

        ids.iter().map(|sid| self.load_session(sid)).collect()
    }

    /// Create a checkpoint at the current message position.
    pub fn checkpoint(
        &self,
        session_id: &str,
        label: &str,
    ) -> Result<SessionCheckpoint, SessionError> {
        let message_count: i64 = self.conn.query_row(
            "SELECT COUNT(*) FROM session_messages WHERE session_id = ?1",
            params![session_id],
            |row| row.get(0),
        )?;

        let checkpoint_id = uuid::Uuid::new_v4().to_string();
        let now = now_secs();

        self.conn.execute(
            "INSERT INTO session_checkpoints (checkpoint_id, session_id, label, message_count, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5)",
            params![checkpoint_id, session_id, label, message_count, now],
        )?;

        Ok(SessionCheckpoint {
            checkpoint_id,
            session_id: session_id.to_string(),
            label: label.to_string(),
            message_count: message_count as usize,
            created_at: now,
        })
    }

    /// Rewind a session to a checkpoint, deleting all messages after the checkpoint position.
    /// Also removes any checkpoints created after this one.
    pub fn rewind(&self, session_id: &str, checkpoint_id: &str) -> Result<usize, SessionError> {
        let (msg_count, cp_created_at): (i64, f64) = self
            .conn
            .query_row(
                "SELECT message_count, created_at FROM session_checkpoints
                 WHERE checkpoint_id = ?1 AND session_id = ?2",
                params![checkpoint_id, session_id],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?
            .ok_or_else(|| SessionError::CheckpointNotFound {
                session_id: session_id.to_owned(),
                checkpoint_id: checkpoint_id.to_owned(),
            })?;

        let tx = self.conn.unchecked_transaction()?;
        let deleted = tx.execute(
            "DELETE FROM session_messages
             WHERE session_id = ?1
               AND id NOT IN (
                   SELECT id FROM session_messages
                   WHERE session_id = ?1
                   ORDER BY timestamp ASC, id ASC
                   LIMIT ?2
               )",
            params![session_id, msg_count],
        )?;
        tx.execute(
            "DELETE FROM session_checkpoints
             WHERE session_id = ?1 AND created_at > ?2",
            params![session_id, cp_created_at],
        )?;
        tx.commit()?;

        Ok(deleted)
    }

    /// List all checkpoints for a session, ordered by creation time.
    pub fn list_checkpoints(
        &self,
        session_id: &str,
    ) -> Result<Vec<SessionCheckpoint>, SessionError> {
        let checkpoints = self
            .conn
            .prepare(
                "SELECT checkpoint_id, session_id, label, message_count, created_at
                 FROM session_checkpoints
                 WHERE session_id = ?1
                 ORDER BY created_at ASC",
            )?
            .query_map(params![session_id], |row| {
                Ok(SessionCheckpoint {
                    checkpoint_id: row.get(0)?,
                    session_id: row.get(1)?,
                    label: row.get(2)?,
                    message_count: row.get::<_, i64>(3)? as usize,
                    created_at: row.get(4)?,
                })
            })?
            .collect::<Result<_, _>>()?;
        Ok(checkpoints)
    }

    /// Close the database connection (consumes self).
    pub fn close(self) -> Result<(), SessionError> {
        self.conn.close().map_err(|(_, e)| SessionError::Sqlite(e))
    }

    /// Load a session with its channel links and messages.
    pub fn load_session(&self, session_id: &str) -> Result<Session, SessionError> {
        self.find_session(session_id)?
            .ok_or_else(|| SessionError::SessionNotFound(session_id.to_owned()))
    }

    // ------------------------------------------------------------------
    // Internal helpers
    // ------------------------------------------------------------------

    fn find_session(&self, session_id: &str) -> Result<Option<Session>, SessionError> {
        let row: Option<(String, String, f64, f64, String)> = self
            .conn
            .query_row(
                "SELECT user_id, display_name, created_at, last_activity, metadata_json
                 FROM sessions WHERE session_id = ?1",
                params![session_id],
                |row| {
                    Ok((
                        row.get(0)?,
                        row.get(1)?,
                        row.get(2)?,
                        row.get(3)?,
                        row.get(4)?,
                    ))
                },
            )
            .optional()?;
        let Some((user_id, display_name, created_at, last_activity, metadata_json)) = row else {
            return Ok(None);
        };

        let channel_ids = self.load_channel_ids(session_id)?;
        let messages = self.load_messages(session_id)?;
        let metadata: HashMap<String, serde_json::Value> =
            serde_json::from_str(&metadata_json).unwrap_or_default();

        Ok(Some(Session {
            session_id: session_id.to_string(),
            identity: SessionIdentity {
                user_id,
                display_name,
                channel_ids,
            },
            messages,
            created_at,
            last_activity,
            metadata,
        }))
    }

    fn load_channel_ids(&self, session_id: &str) -> Result<HashMap<String, String>, SessionError> {
        let channel_ids = self
            .conn
            .prepare("SELECT channel, channel_user_id FROM channel_links WHERE session_id = ?1")?
            .query_map(params![session_id], |row| {
                Ok((row.get::<_, String>(0)?, row.get::<_, String>(1)?))
            })?
            .collect::<Result<_, _>>()?;
        Ok(channel_ids)
    }

    fn load_messages(&self, session_id: &str) -> Result<Vec<SessionMessage>, SessionError> {
        let messages = self
            .conn
            .prepare(
                "SELECT role, content, channel, timestamp, metadata_json
                 FROM session_messages
                 WHERE session_id = ?1
                 ORDER BY timestamp ASC, id ASC",
            )?
            .query_map(params![session_id], |row| {
                let md_str: String = row.get(4)?;
                let metadata: HashMap<String, serde_json::Value> =
                    serde_json::from_str(&md_str).unwrap_or_default();
                Ok(SessionMessage {
                    role: row.get(0)?,
                    content: row.get(1)?,
                    channel: row.get(2)?,
                    timestamp: row.get(3)?,
                    metadata,
                })
            })?
            .collect::<Result<_, _>>()?;
        Ok(messages)
    }
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    fn mem_store() -> SessionStore {
        SessionStore::new(":memory:", 24.0, 10).unwrap()
    }

    #[test]
    fn test_get_or_create_returns_same_session() {
        let store = mem_store();
        let s1 = store.get_or_create("u1", "slack", "U001", "Alice").unwrap();
        let s2 = store.get_or_create("u1", "slack", "U001", "Alice").unwrap();
        assert_eq!(s1.session_id, s2.session_id);
        assert_eq!(s1.identity.display_name, "Alice");
    }

    #[test]
    fn test_save_and_load_messages() {
        let store = mem_store();
        let s = store
            .get_or_create("u2", "whatsapp", "W002", "Bob")
            .unwrap();
        store
            .save_message(&s.session_id, "user", "hello", "whatsapp")
            .unwrap();
        store
            .save_message(&s.session_id, "assistant", "hi!", "whatsapp")
            .unwrap();

        let reloaded = store
            .get_or_create("u2", "whatsapp", "W002", "Bob")
            .unwrap();
        assert_eq!(reloaded.messages.len(), 2);
        assert_eq!(reloaded.messages[0].role, "user");
        assert_eq!(reloaded.messages[1].content, "hi!");
    }

    #[test]
    fn test_link_channel_and_identity() {
        let store = mem_store();
        let s = store.get_or_create("u3", "slack", "S003", "Carol").unwrap();
        store
            .link_channel(&s.session_id, "discord", "D003")
            .unwrap();

        let reloaded = store.load_session(&s.session_id).unwrap();
        assert_eq!(reloaded.identity.channel_ids.len(), 2);
        assert_eq!(reloaded.identity.channel_ids.get("slack").unwrap(), "S003");
        assert_eq!(
            reloaded.identity.channel_ids.get("discord").unwrap(),
            "D003"
        );
    }

    #[test]
    fn test_link_channel_to_missing_session_is_an_error() {
        // This used to return nothing: the foreign key failure was dropped.
        let store = mem_store();
        let err = store.link_channel("missing", "c", "u").unwrap_err();
        assert!(matches!(&err, SessionError::SessionNotFound(id) if id == "missing"));
        assert_eq!(err.to_string(), "session 'missing' not found");

        let s = store.get_or_create("u", "c", "u", "U").unwrap();
        assert_ne!(s.session_id, "missing");
        assert_eq!(s.identity.channel_ids.get("c").unwrap(), "u");
    }

    #[test]
    fn test_get_or_create_replaces_a_dangling_link() {
        // A writer with foreign keys off (Python's sqlite3 module by default)
        // can leave a link to a deleted session. get_or_create used to panic
        // on it with "session row must exist".
        let store = mem_store();
        store
            .conn
            .execute_batch(
                "PRAGMA foreign_keys = OFF;
                 INSERT INTO channel_links (session_id, channel, channel_user_id)
                 VALUES ('gone', 'c', 'u');
                 PRAGMA foreign_keys = ON;",
            )
            .unwrap();

        let s1 = store.get_or_create("u", "c", "u", "U").unwrap();
        assert_ne!(s1.session_id, "gone");
        let s2 = store.get_or_create("u", "c", "u", "U").unwrap();
        assert_eq!(s1.session_id, s2.session_id);
    }

    #[test]
    fn test_load_missing_session_is_an_error() {
        let store = mem_store();
        assert!(matches!(
            store.load_session("nope"),
            Err(SessionError::SessionNotFound(id)) if id == "nope"
        ));
    }

    #[cfg(unix)]
    #[test]
    fn test_unopenable_paths_are_errors() {
        // /dev/null is a file, so its "subdirectory" cannot be created.
        let err = SessionStore::new("/dev/null/alp/sessions.db", 24.0, 10)
            .err()
            .unwrap();
        assert!(matches!(err, SessionError::CreateDir { .. }), "{err}");
        assert!(std::error::Error::source(&err).is_some());

        // A directory cannot be opened as a database file.
        let dir = std::env::temp_dir();
        let err = SessionStore::new(dir.to_str().unwrap(), 24.0, 10)
            .err()
            .unwrap();
        assert!(matches!(err, SessionError::Sqlite(_)), "{err}");
    }

    #[test]
    fn test_consolidate_trims_old_messages() {
        let store = SessionStore::new(":memory:", 24.0, 6).unwrap();
        let s = store.get_or_create("u4", "irc", "I004", "Dave").unwrap();

        for i in 0..10 {
            store
                .save_message(&s.session_id, "user", &format!("msg {i}"), "irc")
                .unwrap();
        }

        let before = store.load_session(&s.session_id).unwrap();
        assert_eq!(before.messages.len(), 10);

        store.consolidate(&s.session_id).unwrap();

        let after = store.load_session(&s.session_id).unwrap();
        assert!(after.messages.len() < 10);
        assert!(
            after
                .messages
                .iter()
                .any(|m| m.content.contains("consolidated"))
        );
    }

    #[test]
    fn test_decay_removes_old_sessions() {
        let store = mem_store();
        let s = store.get_or_create("u5", "slack", "S005", "Eve").unwrap();
        store
            .save_message(&s.session_id, "user", "old", "slack")
            .unwrap();

        // Large max_age — nothing should be decayed
        let removed = store.decay(Some(9999.0)).unwrap();
        assert_eq!(removed, 0);
        assert_eq!(store.list_sessions(false, 100).unwrap().len(), 1);

        // Back-date the session's last_activity so decay picks it up
        store
            .conn
            .execute(
                "UPDATE sessions SET last_activity = 0.0 WHERE session_id = ?1",
                params![s.session_id],
            )
            .unwrap();

        let removed = store.decay(Some(0.001)).unwrap();
        assert_eq!(removed, 1);
        assert!(store.list_sessions(false, 100).unwrap().is_empty());
        // The channel link went with the session, so the pair starts over.
        let fresh = store.get_or_create("u5", "slack", "S005", "Eve").unwrap();
        assert_ne!(fresh.session_id, s.session_id);
    }

    #[test]
    fn test_list_sessions() {
        let store = mem_store();
        store.get_or_create("u6", "slack", "S006", "Frank").unwrap();
        store.get_or_create("u7", "slack", "S007", "Grace").unwrap();

        let all = store.list_sessions(false, 100).unwrap();
        assert_eq!(all.len(), 2);

        let limited = store.list_sessions(false, 1).unwrap();
        assert_eq!(limited.len(), 1);
    }

    #[test]
    fn test_list_sessions_with_unbounded_age_and_limit() {
        // Both values reach the SQL from Python; formatted into the query
        // text they produced invalid SQL and a panic.
        let store = SessionStore::new(":memory:", f64::INFINITY, 10).unwrap();
        store.get_or_create("u8", "slack", "S008", "Heidi").unwrap();

        assert_eq!(store.list_sessions(true, usize::MAX).unwrap().len(), 1);
        assert_eq!(store.list_sessions(false, usize::MAX).unwrap().len(), 1);

        let store = SessionStore::new(":memory:", f64::NAN, 10).unwrap();
        store.get_or_create("u9", "slack", "S009", "Ivan").unwrap();
        assert!(store.list_sessions(true, 10).unwrap().is_empty());
    }

    #[test]
    fn test_checkpoint_creates_marker() {
        let store = mem_store();
        let s = store.get_or_create("u1", "slack", "S001", "Alice").unwrap();
        store
            .save_message(&s.session_id, "user", "msg1", "slack")
            .unwrap();
        store
            .save_message(&s.session_id, "assistant", "reply1", "slack")
            .unwrap();

        let cp = store.checkpoint(&s.session_id, "before-edit").unwrap();
        assert_eq!(cp.label, "before-edit");
        assert_eq!(cp.message_count, 2);
        assert!(!cp.checkpoint_id.is_empty());
    }

    #[test]
    fn test_list_checkpoints() {
        let store = mem_store();
        let s = store.get_or_create("u1", "slack", "S001", "Alice").unwrap();
        store
            .save_message(&s.session_id, "user", "msg1", "slack")
            .unwrap();
        store.checkpoint(&s.session_id, "cp1").unwrap();
        store
            .save_message(&s.session_id, "user", "msg2", "slack")
            .unwrap();
        store.checkpoint(&s.session_id, "cp2").unwrap();

        let cps = store.list_checkpoints(&s.session_id).unwrap();
        assert_eq!(cps.len(), 2);
        assert_eq!(cps[0].label, "cp1");
        assert_eq!(cps[1].label, "cp2");
        assert_eq!(cps[0].message_count, 1);
        assert_eq!(cps[1].message_count, 2);
    }

    #[test]
    fn test_rewind_removes_messages_after_checkpoint() {
        let store = mem_store();
        let s = store.get_or_create("u1", "slack", "S001", "Alice").unwrap();
        store
            .save_message(&s.session_id, "user", "msg1", "slack")
            .unwrap();
        store
            .save_message(&s.session_id, "assistant", "reply1", "slack")
            .unwrap();
        let cp = store.checkpoint(&s.session_id, "mid-convo").unwrap();
        store
            .save_message(&s.session_id, "user", "msg2", "slack")
            .unwrap();
        store
            .save_message(&s.session_id, "assistant", "reply2", "slack")
            .unwrap();

        let reloaded = store.load_session(&s.session_id).unwrap();
        assert_eq!(reloaded.messages.len(), 4);

        let deleted = store.rewind(&s.session_id, &cp.checkpoint_id).unwrap();
        assert_eq!(deleted, 2);

        let after = store.load_session(&s.session_id).unwrap();
        assert_eq!(after.messages.len(), 2);
        assert_eq!(after.messages[0].content, "msg1");
        assert_eq!(after.messages[1].content, "reply1");
    }

    #[test]
    fn test_rewind_removes_later_checkpoints() {
        let store = mem_store();
        let s = store.get_or_create("u1", "slack", "S001", "Alice").unwrap();
        store
            .save_message(&s.session_id, "user", "msg1", "slack")
            .unwrap();
        let cp1 = store.checkpoint(&s.session_id, "cp1").unwrap();
        store
            .save_message(&s.session_id, "user", "msg2", "slack")
            .unwrap();
        store.checkpoint(&s.session_id, "cp2").unwrap();

        store.rewind(&s.session_id, &cp1.checkpoint_id).unwrap();

        let cps = store.list_checkpoints(&s.session_id).unwrap();
        assert_eq!(cps.len(), 1);
        assert_eq!(cps[0].label, "cp1");
    }

    #[test]
    fn test_rewind_invalid_checkpoint() {
        let store = mem_store();
        let s = store.get_or_create("u1", "slack", "S001", "Alice").unwrap();
        let result = store.rewind(&s.session_id, "nonexistent");
        assert!(matches!(
            result,
            Err(SessionError::CheckpointNotFound { checkpoint_id, .. })
                if checkpoint_id == "nonexistent"
        ));
    }

    #[test]
    fn test_checkpoint_empty_session() {
        let store = mem_store();
        let s = store.get_or_create("u1", "slack", "S001", "Alice").unwrap();
        let cp = store.checkpoint(&s.session_id, "empty").unwrap();
        assert_eq!(cp.message_count, 0);
    }

    #[test]
    fn test_close() {
        mem_store().close().unwrap();
    }

    #[test]
    fn test_decay_removes_an_expired_session_with_a_checkpoint() {
        // The checkpoint's foreign key made the whole decay fail, so no
        // expired session was removed.
        let store = mem_store();
        let old = store.get_or_create("u1", "slack", "S001", "Alice").unwrap();
        store
            .save_message(&old.session_id, "user", "hi", "slack")
            .unwrap();
        store.checkpoint(&old.session_id, "cp").unwrap();
        let other = store.get_or_create("u2", "slack", "S002", "Bob").unwrap();
        store
            .conn
            .execute("UPDATE sessions SET last_activity = 0.0", [])
            .unwrap();
        let fresh = store.get_or_create("u3", "slack", "S003", "Carol").unwrap();
        store.checkpoint(&fresh.session_id, "kept").unwrap();

        assert_eq!(store.decay(None).unwrap(), 2);

        let left = store.list_sessions(false, 10).unwrap();
        assert_eq!(left.len(), 1);
        assert_eq!(left[0].session_id, fresh.session_id);
        assert!(store.list_checkpoints(&old.session_id).unwrap().is_empty());
        assert!(
            store
                .list_checkpoints(&other.session_id)
                .unwrap()
                .is_empty()
        );
        assert_eq!(store.list_checkpoints(&fresh.session_id).unwrap().len(), 1);
    }

    #[test]
    fn test_consolidate_puts_a_summary_before_the_kept_messages() {
        let store = SessionStore::new(":memory:", 24.0, 4).unwrap();
        let s = store.get_or_create("u", "irc", "I", "Dave").unwrap();
        let long = "\u{e9}".repeat(150);
        for (role, content) in [
            ("user", "m0"),
            ("assistant", long.as_str()),
            ("user", "m2"),
            ("assistant", "m3"),
            ("user", "m4"),
        ] {
            store
                .save_message(&s.session_id, role, content, "irc")
                .unwrap();
        }
        // Equal timestamps must not let the summary slip behind the messages
        // it precedes.
        store
            .conn
            .execute("UPDATE session_messages SET timestamp = 1000.0", [])
            .unwrap();

        store.consolidate(&s.session_id).unwrap();

        let messages = store.load_session(&s.session_id).unwrap().messages;
        let contents: Vec<&str> = messages.iter().map(|m| m.content.as_str()).collect();
        let summary = format!(
            "[consolidated 3 earlier messages]\n[user] m0\n[assistant] {}\n[user] m2",
            "\u{e9}".repeat(100)
        );
        assert_eq!(contents, [summary.as_str(), "m3", "m4"]);
        assert_eq!(messages[0].role, "system");
        assert!(messages[0].timestamp < messages[1].timestamp);
    }

    #[test]
    fn test_consolidate_summarises_at_most_ten_messages() {
        let store = SessionStore::new(":memory:", 24.0, 2).unwrap();
        let s = store.get_or_create("u", "irc", "I", "Dave").unwrap();
        for i in 0..14 {
            store
                .save_message(&s.session_id, "user", &format!("m{i}"), "irc")
                .unwrap();
        }

        store.consolidate(&s.session_id).unwrap();

        let messages = store.load_session(&s.session_id).unwrap().messages;
        assert_eq!(messages.len(), 2);
        assert!(
            messages[0]
                .content
                .starts_with("[consolidated 13 earlier messages]\n[user] m0\n")
        );
        assert!(messages[0].content.ends_with("[user] m9"));
        assert_eq!(messages[1].content, "m13");
    }
}
