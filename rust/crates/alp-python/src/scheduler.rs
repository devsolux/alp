//! PyO3 bindings for task scheduler.

use alp_scheduler::{CreateTaskError, SchedulerStore};
use parking_lot::Mutex;
use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;

/// SQLite failures surface as `RuntimeError`.
fn sqlite_err(e: impl std::fmt::Display) -> PyErr {
    PyRuntimeError::new_err(e.to_string())
}

fn to_json<T: serde::Serialize>(value: &T) -> PyResult<String> {
    serde_json::to_string(value).map_err(|e| PyRuntimeError::new_err(e.to_string()))
}

/// The SQLite connection sits behind a mutex so that calls can run with the
/// GIL released and the store can be shared between Python threads.
#[pyclass(name = "SchedulerStore", frozen)]
pub struct PySchedulerStore {
    inner: Mutex<SchedulerStore>,
}

impl PySchedulerStore {
    /// Run `f` on the store with the GIL released. The lock is taken inside
    /// the detached closure, so no thread waits for it while holding the GIL,
    /// and `f` never calls back into Python.
    fn with_store<T: Send, E: std::fmt::Display + Send>(
        &self,
        py: Python<'_>,
        f: impl FnOnce(&SchedulerStore) -> Result<T, E> + Send,
    ) -> PyResult<T> {
        py.detach(|| f(&self.inner.lock())).map_err(sqlite_err)
    }
}

#[pymethods]
impl PySchedulerStore {
    #[new]
    #[pyo3(signature = (db_path=":memory:"))]
    fn new(py: Python<'_>, db_path: &str) -> PyResult<Self> {
        let inner = py
            .detach(|| SchedulerStore::new(db_path))
            .map_err(sqlite_err)?;
        Ok(Self {
            inner: Mutex::new(inner),
        })
    }

    fn create_task(
        &self,
        py: Python<'_>,
        name: &str,
        schedule_type: &str,
        schedule_value: &str,
    ) -> PyResult<String> {
        let st = alp_scheduler::ScheduleType::parse(schedule_type).ok_or_else(|| {
            PyValueError::new_err(format!(
                "invalid schedule_type '{schedule_type}', expected cron/interval/once"
            ))
        })?;
        let task = py
            .detach(|| self.inner.lock().create_task(name, st, schedule_value))
            .map_err(|e| match e {
                CreateTaskError::InvalidSchedule { .. } => PyValueError::new_err(e.to_string()),
                CreateTaskError::Sqlite(e) => sqlite_err(e),
            })?;
        to_json(&task)
    }

    fn get_task(&self, py: Python<'_>, id: &str) -> PyResult<Option<String>> {
        self.with_store(py, |s| s.get_task(id))?
            .map(|t| to_json(&t))
            .transpose()
    }

    fn list_tasks(&self, py: Python<'_>) -> PyResult<String> {
        to_json(&self.with_store(py, |s| s.list_tasks())?)
    }

    fn update_status(&self, py: Python<'_>, id: &str, status: &str) -> PyResult<bool> {
        let st = alp_scheduler::TaskStatus::parse(status).ok_or_else(|| {
            PyValueError::new_err(format!(
                "invalid status '{status}', expected active/paused/cancelled/completed"
            ))
        })?;
        self.with_store(py, |s| s.update_status(id, st))
    }

    fn record_run(&self, py: Python<'_>, id: &str, timestamp: f64) -> PyResult<bool> {
        self.with_store(py, |s| s.record_run(id, timestamp))
    }

    fn delete_task(&self, py: Python<'_>, id: &str) -> PyResult<bool> {
        self.with_store(py, |s| s.delete_task(id))
    }
}

#[pyfunction]
pub fn parse_cron_next(expr: &str, after: f64) -> Option<f64> {
    alp_scheduler::parse_cron_next(expr, after)
}
