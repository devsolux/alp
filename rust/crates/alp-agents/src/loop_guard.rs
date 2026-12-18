//! Loop guard — detect and prevent agent loops.
//!
//! `LoopGuard::check` mirrors `LoopGuard._python_check` in
//! `src/alp/agents/loop_guard.py`: the same counters, checked in the same
//! order against the same thresholds, with the same reason text. Change both
//! together. Python's `warn_before_block` wraps either backend and is not part
//! of this type.

use sha2::{Digest, Sha256};
use std::collections::{HashMap, VecDeque};

/// Identical `(tool, arguments)` calls allowed before one is flagged
/// (`LoopGuardConfig.max_identical_calls`).
pub const DEFAULT_MAX_IDENTICAL: usize = 3;
/// Half of the ping-pong window (`LoopGuardConfig.ping_pong_window // 2`).
pub const DEFAULT_MAX_PING_PONG: usize = 3;
/// Calls allowed per tool (`LoopGuardConfig.poll_tool_budget`).
pub const DEFAULT_POLL_BUDGET: usize = 5;

pub struct LoopGuard {
    /// Calls seen per `(tool, arguments)` pair, keyed by `call_digest`.
    identical_counts: HashMap<[u8; 32], usize>,
    /// Calls counted against each tool's budget.
    per_tool_counts: HashMap<String, usize>,
    /// The latest tool names, at most `2 * ping_pong_window` of them.
    recent_tools: VecDeque<String>,
    max_identical: usize,
    ping_pong_window: usize,
    poll_budget: usize,
}

impl LoopGuard {
    /// `max_identical` and `poll_budget` are the number of calls allowed
    /// before one is flagged. `max_ping_pong` is half the ping-pong window:
    /// the guard looks for a repeating pattern once it holds
    /// `2 * max_ping_pong` tool names, and never when it is 0.
    pub fn new(max_identical: usize, max_ping_pong: usize, poll_budget: usize) -> Self {
        Self {
            identical_counts: HashMap::new(),
            per_tool_counts: HashMap::new(),
            recent_tools: VecDeque::new(),
            max_identical,
            ping_pong_window: max_ping_pong.saturating_mul(2),
            poll_budget,
        }
    }

    /// Check a tool call for loop patterns. Returns the reason when the call
    /// should be stopped.
    ///
    /// The checks run in order and the first one that fires ends the check:
    /// 1. the same `(tool, arguments)` pair more than `max_identical` times;
    /// 2. the same tool more than `poll_budget` times, counting only calls
    ///    that passed check 1;
    /// 3. the latest tool names repeating an A-B or A-B-C cycle, counting only
    ///    calls that passed checks 1 and 2.
    pub fn check(&mut self, tool_name: &str, arguments: &str) -> Option<String> {
        let identical = self
            .identical_counts
            .entry(call_digest(tool_name, arguments))
            .or_insert(0);
        *identical = identical.saturating_add(1);
        if *identical > self.max_identical {
            return Some(format!(
                "Identical call to '{tool_name}' repeated {identical} times (max {}).",
                self.max_identical
            ));
        }

        let per_tool = self
            .per_tool_counts
            .entry(tool_name.to_owned())
            .or_insert(0);
        *per_tool = per_tool.saturating_add(1);
        if *per_tool > self.poll_budget {
            return Some(format!(
                "Tool '{tool_name}' exceeded poll budget ({}).",
                self.poll_budget
            ));
        }

        self.recent_tools.push_back(tool_name.to_owned());
        let history = self.ping_pong_window.saturating_mul(2);
        while self.recent_tools.len() > history {
            self.recent_tools.pop_front();
        }
        if self.recent_tools.len() >= self.ping_pong_window && repeats_a_cycle(&self.recent_tools) {
            return Some("Repetitive tool-calling pattern detected (ping-pong).".to_owned());
        }

        None
    }

    pub fn reset(&mut self) {
        self.identical_counts.clear();
        self.per_tool_counts.clear();
        self.recent_tools.clear();
    }
}

impl Default for LoopGuard {
    /// The same limits as Python's `LoopGuardConfig()`.
    fn default() -> Self {
        Self::new(
            DEFAULT_MAX_IDENTICAL,
            DEFAULT_MAX_PING_PONG,
            DEFAULT_POLL_BUDGET,
        )
    }
}

/// SHA-256 of the call. The length prefix keeps `("a:b", "c")` and
/// `("a", "b:c")` apart.
fn call_digest(tool_name: &str, arguments: &str) -> [u8; 32] {
    let mut hasher = Sha256::new();
    hasher.update((tool_name.len() as u64).to_le_bytes());
    hasher.update(tool_name.as_bytes());
    hasher.update(arguments.as_bytes());
    hasher.finalize().into()
}

/// True when the last 4 names repeat a period-2 pattern (A-B-A-B) or the last
/// 6 a period-3 pattern (A-B-C-A-B-C), as in Python's `_detect_ping_pong`.
fn repeats_a_cycle(recent: &VecDeque<String>) -> bool {
    let n = recent.len();
    [2usize, 3].into_iter().any(|period| {
        n >= 2 * period && {
            let start = n - 2 * period;
            (period..2 * period).all(|i| recent[start + i] == recent[start + i - period])
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    const PING_PONG: &str = "Repetitive tool-calling pattern detected (ping-pong).";

    fn run(guard: &mut LoopGuard, calls: &[(&str, &str)]) -> Vec<Option<String>> {
        calls
            .iter()
            .map(|(tool, args)| guard.check(tool, args))
            .collect()
    }

    #[test]
    fn default_matches_python_config_defaults() {
        let guard = LoopGuard::default();
        assert_eq!(guard.max_identical, 3);
        assert_eq!(guard.ping_pong_window, 6);
        assert_eq!(guard.poll_budget, 5);
    }

    #[test]
    fn distinct_calls_across_tools_are_not_a_poll_budget() {
        // The reviewer's sequence under `LoopGuardConfig()`. The budget is per
        // tool, so 8 calls over 4 tools stay inside it; Python flags only
        // call 6, which closes a web_search-file_read-calculator cycle.
        let mut guard = LoopGuard::default();
        let verdicts = run(
            &mut guard,
            &[
                ("web_search", "a"),
                ("file_read", "a"),
                ("calculator", "a"),
                ("web_search", "b"),
                ("file_read", "b"),
                ("calculator", "b"),
                ("think", "x"),
                ("think", "y"),
            ],
        );
        let flagged: Vec<(usize, &str)> = verdicts
            .iter()
            .enumerate()
            .filter_map(|(i, v)| v.as_deref().map(|r| (i + 1, r)))
            .collect();
        assert_eq!(flagged, [(6, PING_PONG)]);
    }

    #[test]
    fn identical_calls_are_flagged_after_max_identical() {
        let mut guard = LoopGuard::new(3, 100, 100);
        let verdicts = run(&mut guard, &[("search", r#"{"q":"same"}"#); 5]);
        assert_eq!(verdicts[..3], [None, None, None]);
        assert_eq!(
            verdicts[3].as_deref(),
            Some("Identical call to 'search' repeated 4 times (max 3).")
        );
        assert_eq!(
            verdicts[4].as_deref(),
            Some("Identical call to 'search' repeated 5 times (max 3).")
        );
    }

    #[test]
    fn identical_counts_are_per_tool_and_arguments() {
        let mut guard = LoopGuard::new(1, 100, 100);
        assert!(guard.check("calc", "first").is_none());
        assert!(guard.check("calc", "second").is_none());
        assert!(guard.check("other", "first").is_none());
        assert!(guard.check("calc", "first").is_some());
        assert!(guard.check("calc", "second").is_some());
        // The length prefix keeps a shifted separator from colliding.
        let mut guard = LoopGuard::new(1, 100, 100);
        assert!(guard.check("a:b", "c").is_none());
        assert!(guard.check("a", "b:c").is_none());
    }

    #[test]
    fn poll_budget_is_per_tool() {
        let mut guard = LoopGuard::new(100, 100, 2);
        let verdicts = run(
            &mut guard,
            &[
                ("poll", "1"),
                ("other", "1"),
                ("poll", "2"),
                ("other", "2"),
                ("poll", "3"),
                ("poll", "4"),
            ],
        );
        assert_eq!(verdicts[..4], [None, None, None, None]);
        let reason = Some("Tool 'poll' exceeded poll budget (2).".to_owned());
        assert_eq!(verdicts[4..], [reason.clone(), reason]);
        // A different tool still has its whole budget.
        assert!(guard.check("third", "1").is_none());
    }

    #[test]
    fn identical_calls_do_not_count_toward_the_poll_budget() {
        // Python returns before it counts the tool when check 1 fires.
        let mut guard = LoopGuard::new(1, 100, 2);
        assert!(guard.check("t", "a").is_none());
        assert!(
            guard
                .check("t", "a")
                .is_some_and(|r| r.starts_with("Identical call"))
        );
        assert!(guard.check("t", "b").is_none());
        assert_eq!(
            guard.check("t", "c").as_deref(),
            Some("Tool 't' exceeded poll budget (2).")
        );
    }

    #[test]
    fn ping_pong_waits_for_the_window() {
        // Window 4 (max_ping_pong 2): the 4th call completes A-B-A-B.
        let mut guard = LoopGuard::new(100, 2, 100);
        let verdicts = run(
            &mut guard,
            &[
                ("tool_a", "1"),
                ("tool_b", "2"),
                ("tool_a", "3"),
                ("tool_b", "4"),
            ],
        );
        assert_eq!(verdicts[..3], [None, None, None]);
        assert_eq!(verdicts[3].as_deref(), Some(PING_PONG));

        // Window 6: the same A-B-A-B is not checked until 6 names are held.
        let mut guard = LoopGuard::new(100, 3, 100);
        let verdicts = run(
            &mut guard,
            &[
                ("a", "1"),
                ("b", "2"),
                ("a", "3"),
                ("b", "4"),
                ("a", "5"),
                ("b", "6"),
            ],
        );
        assert_eq!(verdicts[..5], [None, None, None, None, None]);
        assert_eq!(verdicts[5].as_deref(), Some(PING_PONG));
    }

    #[test]
    fn ping_pong_detects_period_three_and_same_tool_runs() {
        let mut guard = LoopGuard::new(100, 3, 100);
        let verdicts = run(
            &mut guard,
            &[
                ("a", "1"),
                ("b", "1"),
                ("c", "1"),
                ("a", "2"),
                ("b", "2"),
                ("c", "2"),
            ],
        );
        assert_eq!(verdicts[5].as_deref(), Some(PING_PONG));

        // Python's pattern check does not require two different tools.
        let mut guard = LoopGuard::new(100, 2, 100);
        let verdicts = run(
            &mut guard,
            &[("x", "1"), ("x", "2"), ("x", "3"), ("x", "4")],
        );
        assert_eq!(verdicts[3].as_deref(), Some(PING_PONG));
    }

    #[test]
    fn calls_over_budget_stay_out_of_the_ping_pong_history() {
        // Budget 1: the second `a` and `b` calls are refused before they
        // reach the history, which holds only `a, b` and never cycles.
        let mut guard = LoopGuard::new(100, 2, 1);
        let verdicts = run(
            &mut guard,
            &[("a", "1"), ("b", "1"), ("a", "2"), ("b", "2")],
        );
        assert_eq!(verdicts[..2], [None, None]);
        assert!(verdicts[2..].iter().all(|v| {
            v.as_deref()
                .is_some_and(|r| r.contains("exceeded poll budget"))
        }));
    }

    #[test]
    fn zero_window_never_detects_ping_pong() {
        let mut guard = LoopGuard::new(100, 0, 100);
        let calls = [("a", "1"), ("b", "1"), ("a", "2"), ("b", "2"), ("a", "3")];
        assert!(run(&mut guard, &calls).iter().all(Option::is_none));
    }

    #[test]
    fn huge_limits_do_not_overflow() {
        let mut guard = LoopGuard::new(usize::MAX, usize::MAX, usize::MAX);
        let calls = [("a", "1"), ("b", "1"), ("a", "2"), ("b", "2")];
        assert!(run(&mut guard, &calls).iter().all(Option::is_none));
    }

    #[test]
    fn reset_clears_every_counter() {
        let mut guard = LoopGuard::new(1, 2, 1);
        guard.check("a", "1");
        assert!(guard.check("a", "1").is_some());
        assert!(guard.check("a", "2").is_some());
        guard.reset();
        assert!(guard.check("a", "1").is_none());
        assert!(guard.check("b", "1").is_none());
    }
}
