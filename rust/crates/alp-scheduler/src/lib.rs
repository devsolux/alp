//! ALP Scheduler — task scheduling with cron, interval, and one-shot
//! triggers backed by SQLite persistence.

use rusqlite::{OptionalExtension, params};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use time::UtcDateTime;

// ---------------------------------------------------------------------------
// Schedule / status enums
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ScheduleType {
    Cron,
    Interval,
    Once,
}

impl ScheduleType {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Cron => "cron",
            Self::Interval => "interval",
            Self::Once => "once",
        }
    }

    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "cron" => Some(Self::Cron),
            "interval" => Some(Self::Interval),
            "once" => Some(Self::Once),
            _ => None,
        }
    }
}

impl std::fmt::Display for ScheduleType {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.as_str())
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum TaskStatus {
    Active,
    Paused,
    Cancelled,
    Completed,
}

impl TaskStatus {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Active => "active",
            Self::Paused => "paused",
            Self::Cancelled => "cancelled",
            Self::Completed => "completed",
        }
    }

    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "active" => Some(Self::Active),
            "paused" => Some(Self::Paused),
            "cancelled" => Some(Self::Cancelled),
            "completed" => Some(Self::Completed),
            _ => None,
        }
    }
}

impl std::fmt::Display for TaskStatus {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(self.as_str())
    }
}

// ---------------------------------------------------------------------------
// Scheduled task
// ---------------------------------------------------------------------------

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ScheduledTask {
    pub id: String,
    pub name: String,
    pub description: String,
    pub schedule_type: ScheduleType,
    pub schedule_value: String,
    pub status: TaskStatus,
    pub last_run: Option<f64>,
    pub next_run: Option<f64>,
    pub created_at: f64,
    pub metadata: Value,
}

// ---------------------------------------------------------------------------
// Cron expression parser (minute hour dom month dow)
// ---------------------------------------------------------------------------

/// The values one cron field allows.
#[derive(Debug, Clone, Copy)]
struct CronField {
    /// Bit `n` is set when the field allows the value `n`.
    allowed: u64,
    /// Whether the field contains `*`, which restricts nothing.
    any: bool,
}

impl CronField {
    fn allows(self, value: impl Into<i64>) -> bool {
        (self.allowed >> value.into()) & 1 == 1
    }
}

/// What one of the five fields may contain.
struct FieldSyntax {
    min: u32,
    /// How many values the field has, counted from `min`.
    count: u32,
    /// The highest number accepted. Weekdays have seven values, 0 to 6, and
    /// also accept 7 for Sunday.
    highest: u32,
    /// Names for the values, counted from `min`.
    names: &'static [&'static str],
}

const MINUTE: FieldSyntax = FieldSyntax {
    min: 0,
    count: 60,
    highest: 59,
    names: &[],
};
const HOUR: FieldSyntax = FieldSyntax {
    min: 0,
    count: 24,
    highest: 23,
    names: &[],
};
const DAY_OF_MONTH: FieldSyntax = FieldSyntax {
    min: 1,
    count: 31,
    highest: 31,
    names: &[],
};
const MONTH: FieldSyntax = FieldSyntax {
    min: 1,
    count: 12,
    highest: 12,
    names: &[
        "jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec",
    ],
};
const DAY_OF_WEEK: FieldSyntax = FieldSyntax {
    min: 0,
    count: 7,
    highest: 7,
    names: &["sun", "mon", "tue", "wed", "thu", "fri", "sat"],
};

/// `text` as a number. Unlike `str::parse`, this refuses a leading `+`.
fn parse_digits(text: &str) -> Option<u32> {
    if text.bytes().all(|byte| byte.is_ascii_digit()) {
        text.parse().ok()
    } else {
        None
    }
}

impl FieldSyntax {
    /// A number within the field's bounds, or a name in any case.
    fn parse_value(&self, text: &str) -> Option<u32> {
        let named = (self.min..)
            .zip(self.names)
            .find(|(_, name)| name.eq_ignore_ascii_case(text));
        if let Some((value, _)) = named {
            return Some(value);
        }
        parse_digits(text).filter(|value| (self.min..=self.highest).contains(value))
    }

    /// Parse a comma-separated list of `*`, `a`, `a-b`, `*/n`, `a-b/n` and
    /// `a/n`, which runs from `a` to the end of the field.
    fn parse(&self, text: &str) -> Option<CronField> {
        let last = self.min + self.count - 1;
        let mut field = CronField {
            allowed: 0,
            any: false,
        };
        for item in text.split(',') {
            let (range, step) = match item.split_once('/') {
                Some((range, step)) => {
                    let step = parse_digits(step).filter(|step| *step > 0)?;
                    (range, Some(step))
                }
                None => (item, None),
            };
            let (low, high) = if range == "*" {
                (self.min, last)
            } else if let Some((low, high)) = range.split_once('-') {
                (self.parse_value(low)?, self.parse_value(high)?)
            } else {
                let value = self.parse_value(range)?;
                (value, if step.is_some() { last } else { value })
            };
            field.any |= item == "*";
            // A range whose end comes before its start continues at the
            // beginning of the field: `22-2`, `fri-mon`.
            let length = if low <= high {
                high - low
            } else {
                high + self.count - low
            };
            for offset in (0..=length).step_by(step.unwrap_or(1) as usize) {
                let value = self.min + (low - self.min + offset) % self.count;
                field.allowed |= 1 << value;
            }
        }
        Some(field)
    }
}

/// A parsed five-field cron expression.
#[derive(Debug, Clone, Copy)]
struct CronExpr {
    minute: CronField,
    hour: CronField,
    day_of_month: CronField,
    month: CronField,
    day_of_week: CronField,
}

impl CronExpr {
    fn parse(expr: &str) -> Option<Self> {
        let fields: Vec<&str> = expr.split_whitespace().collect();
        let [minute, hour, day_of_month, month, day_of_week] = fields[..] else {
            return None;
        };
        Some(Self {
            minute: MINUTE.parse(minute)?,
            hour: HOUR.parse(hour)?,
            day_of_month: DAY_OF_MONTH.parse(day_of_month)?,
            month: MONTH.parse(month)?,
            day_of_week: DAY_OF_WEEK.parse(day_of_week)?,
        })
    }

    fn runs_on(&self, date: UtcDateTime) -> bool {
        let day_of_month = self.day_of_month.allows(date.day());
        let day_of_week = self
            .day_of_week
            .allows(date.weekday().number_days_from_sunday());
        // When both day fields are restricted, cron runs on a day that
        // matches either of them.
        let day = if self.day_of_month.any || self.day_of_week.any {
            day_of_month && day_of_week
        } else {
            day_of_month || day_of_week
        };
        day && self.month.allows(u8::from(date.month()))
    }

    /// The first minute of the day, from `from` on, that the expression names.
    fn first_minute(&self, from: i64) -> Option<i64> {
        (from..MINUTES_PER_DAY)
            .find(|minute| self.hour.allows(minute / 60) && self.minute.allows(minute % 60))
    }
}

const MINUTES_PER_DAY: i64 = 24 * 60;

/// How many days ahead to look for the next run. The longest gap between two
/// runs is the eight years between leap days around a year such as 2100.
const SEARCH_DAYS: i64 = 8 * 366;

/// Parse a five-field cron expression (`"min hour dom month dow"`) and return
/// the next occurrence after `after` (Unix timestamp), in UTC.
///
/// Every field takes `*`, numbers, ranges, lists and steps; months and
/// weekdays also take English three-letter names. Sunday is 0 or 7. Returns
/// `None` for an invalid expression and for one that matches no date, such as
/// 31 February.
pub fn parse_cron_next(expr: &str, after: f64) -> Option<f64> {
    let cron = CronExpr::parse(expr)?;
    if !after.is_finite() {
        return None;
    }
    // The first whole minute after `after`. Flooring (rather than truncating
    // toward zero) keeps negative timestamps correct; `as` saturates and the
    // checked arithmetic turns timestamps near i64::MAX into "no next run"
    // instead of an overflow panic.
    let start = ((after / 60.0).floor() as i64).checked_add(1)?;
    let first_day = start.div_euclid(MINUTES_PER_DAY);

    for day in first_day..=first_day.checked_add(SEARCH_DAYS)? {
        let midnight = day.checked_mul(MINUTES_PER_DAY)?;
        let date = UtcDateTime::from_unix_timestamp(midnight.checked_mul(60)?).ok()?;
        if cron.runs_on(date)
            && let Some(minute) = cron.first_minute((start - midnight).max(0))
        {
            return Some(((midnight + minute) * 60) as f64);
        }
    }

    None
}

// ---------------------------------------------------------------------------
// SQLite-backed scheduler store
// ---------------------------------------------------------------------------

/// Why [`SchedulerStore::create_task`] failed.
#[derive(Debug)]
pub enum CreateTaskError {
    /// The schedule is invalid or never comes due, so the task could not run.
    InvalidSchedule {
        schedule_type: ScheduleType,
        value: String,
    },
    /// SQLite could not store the task.
    Sqlite(rusqlite::Error),
}

impl std::fmt::Display for CreateTaskError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::InvalidSchedule {
                schedule_type,
                value,
            } => {
                let expected = match schedule_type {
                    ScheduleType::Cron => {
                        "five cron fields (minute hour day month weekday) that match a date"
                    }
                    ScheduleType::Interval => "a positive number of seconds",
                    ScheduleType::Once => "a Unix timestamp in seconds",
                };
                write!(
                    f,
                    "invalid {schedule_type} schedule '{value}', expected {expected}"
                )
            }
            Self::Sqlite(e) => write!(f, "{e}"),
        }
    }
}

impl std::error::Error for CreateTaskError {
    fn source(&self) -> Option<&(dyn std::error::Error + 'static)> {
        match self {
            Self::InvalidSchedule { .. } => None,
            Self::Sqlite(e) => Some(e),
        }
    }
}

impl From<rusqlite::Error> for CreateTaskError {
    fn from(e: rusqlite::Error) -> Self {
        Self::Sqlite(e)
    }
}

fn now_timestamp() -> f64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs_f64()
}

pub struct SchedulerStore {
    conn: rusqlite::Connection,
}

impl SchedulerStore {
    /// Open (or create) the store at `db_path`; `":memory:"` opens a private
    /// in-memory database.
    pub fn new(db_path: &str) -> rusqlite::Result<Self> {
        let conn = rusqlite::Connection::open(db_path)?;
        conn.execute_batch(
            "CREATE TABLE IF NOT EXISTS scheduled_tasks (
                id             TEXT PRIMARY KEY,
                name           TEXT NOT NULL,
                description    TEXT NOT NULL DEFAULT '',
                schedule_type  TEXT NOT NULL,
                schedule_value TEXT NOT NULL,
                status         TEXT NOT NULL DEFAULT 'active',
                last_run       REAL,
                next_run       REAL,
                created_at     REAL NOT NULL,
                metadata       TEXT NOT NULL DEFAULT '{}'
            )",
        )?;
        Ok(Self { conn })
    }

    /// Store an active task. `schedule_value` is a cron expression (see
    /// [`parse_cron_next`]), an interval in seconds or, for
    /// [`ScheduleType::Once`], a Unix timestamp.
    pub fn create_task(
        &self,
        name: &str,
        schedule_type: ScheduleType,
        schedule_value: &str,
    ) -> Result<ScheduledTask, CreateTaskError> {
        let now = now_timestamp();
        let id = uuid::Uuid::new_v4().to_string();

        let number = schedule_value.parse().ok().filter(|n: &f64| n.is_finite());
        let next_run = match schedule_type {
            ScheduleType::Cron => parse_cron_next(schedule_value, now),
            ScheduleType::Interval => number.filter(|secs| *secs > 0.0).map(|secs| now + secs),
            ScheduleType::Once => number,
        }
        .ok_or_else(|| CreateTaskError::InvalidSchedule {
            schedule_type,
            value: schedule_value.to_owned(),
        })?;

        self.conn.execute(
            "INSERT INTO scheduled_tasks
                (id, name, schedule_type, schedule_value, status, next_run, created_at)
             VALUES (?1, ?2, ?3, ?4, 'active', ?5, ?6)",
            params![
                id,
                name,
                schedule_type.as_str(),
                schedule_value,
                next_run,
                now
            ],
        )?;

        Ok(ScheduledTask {
            id,
            name: name.into(),
            description: String::new(),
            schedule_type,
            schedule_value: schedule_value.into(),
            status: TaskStatus::Active,
            last_run: None,
            next_run: Some(next_run),
            created_at: now,
            metadata: Value::Object(serde_json::Map::new()),
        })
    }

    pub fn get_task(&self, id: &str) -> rusqlite::Result<Option<ScheduledTask>> {
        self.conn
            .query_row(
                "SELECT id, name, description, schedule_type, schedule_value,
                        status, last_run, next_run, created_at, metadata
                 FROM scheduled_tasks WHERE id = ?1",
                params![id],
                |row| Ok(row_to_task(row)),
            )
            .optional()
    }

    pub fn list_tasks(&self) -> rusqlite::Result<Vec<ScheduledTask>> {
        self.conn
            .prepare(
                "SELECT id, name, description, schedule_type, schedule_value,
                        status, last_run, next_run, created_at, metadata
                 FROM scheduled_tasks ORDER BY created_at",
            )?
            .query_map([], |row| Ok(row_to_task(row)))?
            .collect()
    }

    /// Returns whether a task with this id exists.
    pub fn update_status(&self, id: &str, status: TaskStatus) -> rusqlite::Result<bool> {
        let changed = self.conn.execute(
            "UPDATE scheduled_tasks SET status = ?1 WHERE id = ?2",
            params![status.as_str(), id],
        )?;
        Ok(changed > 0)
    }

    /// Returns whether a task with this id exists.
    pub fn record_run(&self, id: &str, timestamp: f64) -> rusqlite::Result<bool> {
        let changed = self.conn.execute(
            "UPDATE scheduled_tasks SET last_run = ?1 WHERE id = ?2",
            params![timestamp, id],
        )?;
        Ok(changed > 0)
    }

    /// Returns whether a task with this id existed.
    pub fn delete_task(&self, id: &str) -> rusqlite::Result<bool> {
        let changed = self
            .conn
            .execute("DELETE FROM scheduled_tasks WHERE id = ?1", params![id])?;
        Ok(changed > 0)
    }

    /// Return tasks matching a generic predicate.
    pub fn tasks_matching<F>(&self, predicate: F) -> rusqlite::Result<Vec<ScheduledTask>>
    where
        F: Fn(&ScheduledTask) -> bool,
    {
        Ok(self.list_tasks()?.into_iter().filter(predicate).collect())
    }
}

fn row_to_task(row: &rusqlite::Row<'_>) -> ScheduledTask {
    let type_str: String = row.get(3).unwrap_or_default();
    let status_str: String = row.get(5).unwrap_or_default();
    let meta_str: String = row.get(9).unwrap_or_default();

    ScheduledTask {
        id: row.get(0).unwrap_or_default(),
        name: row.get(1).unwrap_or_default(),
        description: row.get(2).unwrap_or_default(),
        schedule_type: ScheduleType::parse(&type_str).unwrap_or(ScheduleType::Once),
        schedule_value: row.get(4).unwrap_or_default(),
        status: TaskStatus::parse(&status_str).unwrap_or(TaskStatus::Active),
        last_run: row.get(6).ok(),
        next_run: row.get(7).ok(),
        created_at: row.get(8).unwrap_or(0.0),
        metadata: serde_json::from_str(&meta_str).unwrap_or(Value::Object(serde_json::Map::new())),
    }
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    fn temp_store() -> SchedulerStore {
        SchedulerStore::new(":memory:").unwrap()
    }

    #[test]
    fn test_task_crud() {
        let store = temp_store();

        let task = store
            .create_task("backup", ScheduleType::Interval, "3600")
            .unwrap();
        assert_eq!(task.status, TaskStatus::Active);
        assert_eq!(task.schedule_type, ScheduleType::Interval);

        let fetched = store.get_task(&task.id).unwrap().unwrap();
        assert_eq!(fetched.name, "backup");

        let all = store.list_tasks().unwrap();
        assert_eq!(all.len(), 1);

        assert!(store.delete_task(&task.id).unwrap());
        assert!(!store.delete_task(&task.id).unwrap());
        assert!(store.get_task(&task.id).unwrap().is_none());
    }

    #[test]
    fn test_status_update_and_run_recording() {
        let store = temp_store();
        let task = store
            .create_task("check", ScheduleType::Once, "1700000000")
            .unwrap();

        assert!(store.update_status(&task.id, TaskStatus::Paused).unwrap());
        let fetched = store.get_task(&task.id).unwrap().unwrap();
        assert_eq!(fetched.status, TaskStatus::Paused);

        assert!(store.record_run(&task.id, 1700000100.0).unwrap());
        let fetched = store.get_task(&task.id).unwrap().unwrap();
        assert!((fetched.last_run.unwrap() - 1700000100.0).abs() < 1e-3);

        assert!(
            !store
                .update_status("nonexistent", TaskStatus::Cancelled)
                .unwrap()
        );
        assert!(!store.record_run("nonexistent", 0.0).unwrap());
    }

    #[test]
    fn test_cron_parsing_every_day_at_nine() {
        // "0 9 * * *" = every day at 09:00
        let base = 1_700_000_000.0; // 2023-11-14 ~22:13 UTC
        let next = parse_cron_next("0 9 * * *", base).unwrap();
        let dt = UtcDateTime::from_unix_timestamp(next as i64).unwrap();
        assert_eq!(dt.hour(), 9);
        assert_eq!(dt.minute(), 0);
        assert!(next > base);
    }

    #[test]
    fn test_cron_parsing_specific_time() {
        // "30 14 * * *" = every day at 14:30
        let base = 1_700_000_000.0;
        let next = parse_cron_next("30 14 * * *", base).unwrap();
        let dt = UtcDateTime::from_unix_timestamp(next as i64).unwrap();
        assert_eq!(dt.hour(), 14);
        assert_eq!(dt.minute(), 30);
    }

    #[test]
    fn test_cron_calendar_boundaries_keep_utc_and_sunday_zero() {
        // Exact expected timestamps, independent of the replacement date API.
        // 2024-02-28 23:59 UTC -> leap day midnight.
        assert_eq!(
            parse_cron_next("0 0 29 2 *", 1_709_164_740.0),
            Some(1_709_164_800.0)
        );
        // Saturday 2024-01-06 23:59 UTC -> Sunday (cron weekday 0).
        assert_eq!(
            parse_cron_next("0 0 * * 0", 1_704_585_540.0),
            Some(1_704_585_600.0)
        );
        // New Year rollover, including post-2038 timestamps.
        assert_eq!(
            parse_cron_next("0 0 1 1 *", 2_208_988_740.0),
            Some(2_208_988_800.0)
        );
        // A match at the starting minute is skipped; search is strictly after.
        assert_eq!(
            parse_cron_next("* * * * *", 1_704_585_600.0),
            Some(1_704_585_660.0)
        );
    }

    #[test]
    fn test_cron_invalid_expression() {
        assert!(parse_cron_next("bad", 0.0).is_none());
        // Out-of-range `after` values must not overflow `(after / 60 + 1) * 60`.
        for after in [f64::MAX, -f64::MAX, f64::INFINITY, f64::NAN, 9.2e18] {
            assert!(parse_cron_next("* * * * *", after).is_none(), "{after}");
        }
        // The next minute after -30 s is the epoch itself.
        assert_eq!(parse_cron_next("* * * * *", -30.0), Some(0.0));
        assert!(parse_cron_next("* * *", 0.0).is_none());
        assert!(parse_cron_next("a b c d e", 0.0).is_none());
    }

    #[test]
    fn test_schedule_type_roundtrip() {
        for st in [
            ScheduleType::Cron,
            ScheduleType::Interval,
            ScheduleType::Once,
        ] {
            let json = serde_json::to_string(&st).unwrap();
            let parsed: ScheduleType = serde_json::from_str(&json).unwrap();
            assert_eq!(parsed, st);
        }
    }

    #[test]
    fn test_tasks_matching_generic() {
        let store = temp_store();
        store
            .create_task("daily-backup", ScheduleType::Cron, "0 2 * * *")
            .unwrap();
        store
            .create_task("hourly-check", ScheduleType::Interval, "3600")
            .unwrap();
        store
            .create_task("one-time-init", ScheduleType::Once, "1700000000")
            .unwrap();

        let cron_tasks = store
            .tasks_matching(|t| t.schedule_type == ScheduleType::Cron)
            .unwrap();
        assert_eq!(cron_tasks.len(), 1);
        assert_eq!(cron_tasks[0].name, "daily-backup");

        let all = store.tasks_matching(|_| true).unwrap();
        assert_eq!(all.len(), 3);
    }

    #[test]
    fn test_unopenable_path_is_an_error() {
        // A directory cannot be opened as a database file; this used to
        // panic with "Failed to open scheduler database" or "Failed to
        // create scheduled_tasks table".
        let dir = std::env::temp_dir();
        assert!(SchedulerStore::new(dir.to_str().unwrap()).is_err());
        assert!(SchedulerStore::new("/nonexistent-alp-dir/sub/tasks.db").is_err());
    }

    #[test]
    fn test_sql_failures_are_errors() {
        // Dropping the table makes every statement fail; these used to
        // panic (insert, list) or report "not found" (get, update, delete).
        let store = temp_store();
        let task = store
            .create_task("t", ScheduleType::Interval, "60")
            .unwrap();
        store
            .conn
            .execute_batch("DROP TABLE scheduled_tasks")
            .unwrap();

        assert!(store.create_task("t", ScheduleType::Once, "0").is_err());
        assert!(store.list_tasks().is_err());
        assert!(store.get_task(&task.id).is_err());
        assert!(store.update_status(&task.id, TaskStatus::Paused).is_err());
        assert!(store.record_run(&task.id, 0.0).is_err());
        assert!(store.delete_task(&task.id).is_err());
        assert!(store.tasks_matching(|_| true).is_err());
    }

    /// Monday 2025-12-22 20:00 UTC.
    const MONDAY: f64 = 1_766_433_600.0;

    #[test]
    fn test_cron_ranges_lists_steps_and_names() {
        // Expected times come from croniter 8, which the Python scheduler uses.
        for (expr, expected) in [
            ("*/5 * * * *", 1_766_433_900.0),       // Mon 20:05
            ("0 9 * * 1-5", 1_766_480_400.0),       // Tue 09:00
            ("0,30 * * * *", 1_766_435_400.0),      // Mon 20:30
            ("10/20 * * * *", 1_766_434_200.0),     // Mon 20:10
            ("*/90 * * * *", 1_766_437_200.0),      // Mon 21:00
            ("0 23-3/2 * * *", 1_766_444_400.0),    // Mon 23:00
            ("0 22-2 * * *", 1_766_440_800.0),      // Mon 22:00
            ("0 0 * * 0", 1_766_880_000.0),         // Sun
            ("0 0 * * 7", 1_766_880_000.0),         // Sun
            ("0 0 * * SUN", 1_766_880_000.0),       // Sun
            ("0 0 * * 5-7", 1_766_707_200.0),       // Fri
            ("0 0 * * fri-mon", 1_766_707_200.0),   // Fri
            ("0 0 * Jan mon-fri", 1_767_225_600.0), // Thu 2026-01-01
            ("0 0 * jan/3 *", 1_767_225_600.0),     // Thu 2026-01-01
            ("0 0 29 2 *", 1_835_395_200.0),        // 2028-02-29
        ] {
            assert_eq!(parse_cron_next(expr, MONDAY), Some(expected), "{expr}");
        }
    }

    #[test]
    fn test_cron_day_of_month_and_day_of_week() {
        for (expr, expected) in [
            // Both restricted: either one matches.
            ("0 9 1 * 1", 1_766_998_800.0), // Mon 2025-12-29, before the 1st
            ("0 0 31 2 1", 1_769_990_400.0), // Mondays of February
            ("0 0 */2 * 1", 1_766_448_000.0), // Tue the 23rd
            // One of them `*`: the other decides.
            ("0 0 1 * *", 1_767_225_600.0),
            ("0 0 * * 1", 1_766_966_400.0),
            ("0 0 *,5 * 1", 1_766_966_400.0),
        ] {
            assert_eq!(parse_cron_next(expr, MONDAY), Some(expected), "{expr}");
        }
    }

    #[test]
    fn test_cron_leap_day_across_a_century() {
        // 2100 is not a leap year, so the next one after 2096 is 2104.
        // 2096-02-29 00:00 UTC -> 2104-02-29 00:00 UTC.
        assert_eq!(
            parse_cron_next("0 0 29 2 *", 3_981_312_000.0),
            Some(4_233_686_400.0)
        );
    }

    #[test]
    fn test_cron_rejects_what_it_cannot_run() {
        for expr in [
            "60 * * * *",
            "* 24 * * *",
            "0 0 0 * *",
            "0 0 32 * *",
            "0 0 * 13 *",
            "0 0 * * 8",
            "*/0 * * * *",
            "1,,2 * * * *",
            "1, * * * *",
            "+5 * * * *",
            "-5 * * * *",
            "5- * * * *",
            "5/ * * * *",
            "1-2-3 * * * *",
            "5/5/5 * * * *",
            "0 0 * mon *",
            "0 0 * * jan",
            "99999999999 * * * *",
            "* * * * * *",
            "",
            // Valid fields, but there is no 31 February.
            "0 0 31 2 *",
        ] {
            assert_eq!(parse_cron_next(expr, MONDAY), None, "{expr}");
        }
    }

    #[test]
    fn test_create_task_refuses_a_schedule_without_a_next_run() {
        // Such a task used to be stored as active and never ran.
        let store = temp_store();
        for (schedule_type, value) in [
            (ScheduleType::Cron, "bad"),
            (ScheduleType::Cron, "61 * * * *"),
            (ScheduleType::Cron, "0 0 31 2 *"),
            (ScheduleType::Interval, "abc"),
            (ScheduleType::Interval, "nan"),
            (ScheduleType::Interval, "inf"),
            (ScheduleType::Interval, "0"),
            (ScheduleType::Interval, "-5"),
            (ScheduleType::Once, "2026-12-25T09:00:00"),
            (ScheduleType::Once, "nan"),
        ] {
            let error = store.create_task("t", schedule_type, value).unwrap_err();
            assert!(error.to_string().contains(value), "{error}");
        }
        assert!(store.list_tasks().unwrap().is_empty());

        let task = store
            .create_task("t", ScheduleType::Cron, "*/5 9-17 * * mon-fri")
            .unwrap();
        assert!(task.next_run.unwrap() > task.created_at);
    }
}
