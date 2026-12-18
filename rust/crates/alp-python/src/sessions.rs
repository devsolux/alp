//! PyO3 bindings for session management.

use alp_sessions::{SessionError, SessionStore};
use parking_lot::Mutex;
use pyo3::exceptions::{PyKeyError, PyOSError, PyRuntimeError};
use pyo3::prelude::*;

/// `KeyError` for an unknown session or checkpoint, `OSError` when the
/// database directory cannot be created, `RuntimeError` for SQLite failures.
fn session_err(e: SessionError) -> PyErr {
    match e {
        SessionError::SessionNotFound(_) | SessionError::CheckpointNotFound { .. } => {
            PyKeyError::new_err(e.to_string())
        }
        SessionError::CreateDir { .. } => PyOSError::new_err(e.to_string()),
        SessionError::Sqlite(_) => PyRuntimeError::new_err(e.to_string()),
    }
}

fn to_json<T: serde::Serialize>(value: &T) -> PyResult<String> {
    serde_json::to_string(value).map_err(|e| PyRuntimeError::new_err(e.to_string()))
}

/// The SQLite connection sits behind a mutex so that calls can run with the
/// GIL released and the store can be shared between Python threads.
#[pyclass(name = "SessionStore", frozen)]
pub struct PySessionStore {
    inner: Mutex<SessionStore>,
}

impl PySessionStore {
    /// Run `f` on the store with the GIL released. The lock is taken inside
    /// the detached closure, so no thread waits for it while holding the GIL,
    /// and `f` never calls back into Python.
    fn with_store<T: Send>(
        &self,
        py: Python<'_>,
        f: impl FnOnce(&SessionStore) -> Result<T, SessionError> + Send,
    ) -> PyResult<T> {
        py.detach(|| f(&self.inner.lock())).map_err(session_err)
    }
}

#[pymethods]
impl PySessionStore {
    #[new]
    #[pyo3(signature = (db_path=":memory:", max_age_hours=24.0, consolidation_threshold=100))]
    fn new(
        py: Python<'_>,
        db_path: &str,
        max_age_hours: f64,
        consolidation_threshold: usize,
    ) -> PyResult<Self> {
        let inner = py
            .detach(|| SessionStore::new(db_path, max_age_hours, consolidation_threshold))
            .map_err(session_err)?;
        Ok(Self {
            inner: Mutex::new(inner),
        })
    }

    fn get_or_create(
        &self,
        py: Python<'_>,
        user_id: &str,
        channel: &str,
        channel_user_id: &str,
        display_name: &str,
    ) -> PyResult<String> {
        let session = self.with_store(py, |s| {
            s.get_or_create(user_id, channel, channel_user_id, display_name)
        })?;
        to_json(&session)
    }

    fn save_message(
        &self,
        py: Python<'_>,
        session_id: &str,
        role: &str,
        content: &str,
        channel: &str,
    ) -> PyResult<()> {
        self.with_store(py, |s| s.save_message(session_id, role, content, channel))
    }

    fn consolidate(&self, py: Python<'_>, session_id: &str) -> PyResult<()> {
        self.with_store(py, |s| s.consolidate(session_id))
    }

    fn link_channel(
        &self,
        py: Python<'_>,
        session_id: &str,
        channel: &str,
        channel_user_id: &str,
    ) -> PyResult<()> {
        self.with_store(py, |s| s.link_channel(session_id, channel, channel_user_id))
    }

    fn list_sessions(&self, py: Python<'_>, active_only: bool, limit: usize) -> PyResult<String> {
        let sessions = self.with_store(py, |s| s.list_sessions(active_only, limit))?;
        to_json(&sessions)
    }

    #[pyo3(signature = (max_age_hours=None))]
    fn decay(&self, py: Python<'_>, max_age_hours: Option<f64>) -> PyResult<usize> {
        self.with_store(py, |s| s.decay(max_age_hours))
    }
}
