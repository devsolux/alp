//! PyO3 bindings for task scheduler.

use pyo3::exceptions::{PyRuntimeError, PyValueError};
use pyo3::prelude::*;

/// SQLite failures surface as `RuntimeError`.
fn sqlite_err(e: impl std::fmt::Display) -> PyErr {
    PyRuntimeError::new_err(e.to_string())
}

fn to_json<T: serde::Serialize>(value: &T) -> PyResult<String> {
    serde_json::to_string(value).map_err(|e| PyRuntimeError::new_err(e.to_string()))
}

#[pyclass(name = "SchedulerStore", unsendable)]
pub struct PySchedulerStore {
    inner: alp_scheduler::SchedulerStore,
}

#[pymethods]
impl PySchedulerStore {
    #[new]
    #[pyo3(signature = (db_path=":memory:"))]
    fn new(db_path: &str) -> PyResult<Self> {
        let inner = alp_scheduler::SchedulerStore::new(db_path).map_err(sqlite_err)?;
        Ok(Self { inner })
    }

    fn create_task(
        &self,
        name: &str,
        schedule_type: &str,
        schedule_value: &str,
    ) -> PyResult<String> {
        let st = alp_scheduler::ScheduleType::parse(schedule_type).ok_or_else(|| {
            PyValueError::new_err(format!(
                "invalid schedule_type '{schedule_type}', expected cron/interval/once"
            ))
        })?;
        let task = self
            .inner
            .create_task(name, st, schedule_value)
            .map_err(sqlite_err)?;
        to_json(&task)
    }

    fn get_task(&self, id: &str) -> PyResult<Option<String>> {
        self.inner
            .get_task(id)
            .map_err(sqlite_err)?
            .map(|t| to_json(&t))
            .transpose()
    }

    fn list_tasks(&self) -> PyResult<String> {
        to_json(&self.inner.list_tasks().map_err(sqlite_err)?)
    }

    fn update_status(&self, id: &str, status: &str) -> PyResult<bool> {
        let s = alp_scheduler::TaskStatus::parse(status).ok_or_else(|| {
            PyValueError::new_err(format!(
                "invalid status '{status}', expected active/paused/cancelled/completed"
            ))
        })?;
        self.inner.update_status(id, s).map_err(sqlite_err)
    }

    fn record_run(&self, id: &str, timestamp: f64) -> PyResult<bool> {
        self.inner.record_run(id, timestamp).map_err(sqlite_err)
    }

    fn delete_task(&self, id: &str) -> PyResult<bool> {
        self.inner.delete_task(id).map_err(sqlite_err)
    }
}

#[pyfunction]
pub fn parse_cron_next(expr: &str, after: f64) -> Option<f64> {
    alp_scheduler::parse_cron_next(expr, after)
}
