//! PyO3 bindings for session management.

use alp_sessions::SessionError;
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

#[pyclass(name = "SessionStore", unsendable)]
pub struct PySessionStore {
    inner: alp_sessions::SessionStore,
}

#[pymethods]
impl PySessionStore {
    #[new]
    #[pyo3(signature = (db_path=":memory:", max_age_hours=24.0, consolidation_threshold=100))]
    fn new(db_path: &str, max_age_hours: f64, consolidation_threshold: usize) -> PyResult<Self> {
        let inner =
            alp_sessions::SessionStore::new(db_path, max_age_hours, consolidation_threshold)
                .map_err(session_err)?;
        Ok(Self { inner })
    }

    fn get_or_create(
        &self,
        user_id: &str,
        channel: &str,
        channel_user_id: &str,
        display_name: &str,
    ) -> PyResult<String> {
        let session = self
            .inner
            .get_or_create(user_id, channel, channel_user_id, display_name)
            .map_err(session_err)?;
        to_json(&session)
    }

    fn save_message(
        &self,
        session_id: &str,
        role: &str,
        content: &str,
        channel: &str,
    ) -> PyResult<()> {
        self.inner
            .save_message(session_id, role, content, channel)
            .map_err(session_err)
    }

    fn consolidate(&self, session_id: &str) -> PyResult<()> {
        self.inner.consolidate(session_id).map_err(session_err)
    }

    fn link_channel(&self, session_id: &str, channel: &str, channel_user_id: &str) -> PyResult<()> {
        self.inner
            .link_channel(session_id, channel, channel_user_id)
            .map_err(session_err)
    }

    fn list_sessions(&self, active_only: bool, limit: usize) -> PyResult<String> {
        let sessions = self
            .inner
            .list_sessions(active_only, limit)
            .map_err(session_err)?;
        to_json(&sessions)
    }

    #[pyo3(signature = (max_age_hours=None))]
    fn decay(&self, max_age_hours: Option<f64>) -> PyResult<usize> {
        self.inner.decay(max_age_hours).map_err(session_err)
    }
}
