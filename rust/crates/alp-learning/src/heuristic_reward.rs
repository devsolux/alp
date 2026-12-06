//! Heuristic reward function — weighted score from latency, token use, efficiency.

use serde::{Deserialize, Serialize};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HeuristicRewardFunction {
    pub weight_latency: f64,
    pub weight_tokens: f64,
    pub weight_efficiency: f64,
    pub max_latency: f64,
    /// Token count (prompt + completion) at which the token score reaches 0.
    pub max_tokens: u64,
}

impl Default for HeuristicRewardFunction {
    fn default() -> Self {
        Self::new(0.4, 0.3, 0.3, 30.0, 8192)
    }
}

impl HeuristicRewardFunction {
    pub fn new(
        weight_latency: f64,
        weight_tokens: f64,
        weight_efficiency: f64,
        max_latency: f64,
        max_tokens: u64,
    ) -> Self {
        Self {
            weight_latency,
            weight_tokens,
            weight_efficiency,
            max_latency,
            max_tokens,
        }
    }

    /// Compute a scalar reward in `[0, 1]` from performance metrics.
    ///
    /// The token score is `max(0, 1 - (prompt + completion) / max_tokens)`; a
    /// `max_tokens` of 0 scores every call 0 on tokens.
    pub fn compute(&self, latency_seconds: f64, prompt_tokens: u64, completion_tokens: u64) -> f64 {
        let total = prompt_tokens.saturating_add(completion_tokens);
        let lat_score = (1.0 - latency_seconds / self.max_latency).max(0.0);
        let token_score = if self.max_tokens == 0 {
            0.0
        } else {
            (1.0 - total as f64 / self.max_tokens as f64).max(0.0)
        };
        let eff_score = if total > 0 {
            completion_tokens as f64 / total as f64
        } else {
            0.5
        };
        let reward = self.weight_latency * lat_score
            + self.weight_tokens * token_score
            + self.weight_efficiency * eff_score;
        reward.clamp(0.0, 1.0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_default_weights() {
        let rf = HeuristicRewardFunction::default();
        assert!((rf.weight_latency - 0.4).abs() < f64::EPSILON);
        assert!((rf.weight_tokens - 0.3).abs() < f64::EPSILON);
        assert!((rf.weight_efficiency - 0.3).abs() < f64::EPSILON);
        assert!((rf.max_latency - 30.0).abs() < f64::EPSILON);
        assert_eq!(rf.max_tokens, 8192);
    }

    #[test]
    fn test_perfect_score() {
        let rf = HeuristicRewardFunction::default();
        // No tokens: lat=1.0, tokens=1.0, eff=0.5 → 0.4*1 + 0.3*1 + 0.3*0.5 = 0.85
        let reward = rf.compute(0.0, 0, 0);
        assert!((reward - 0.85).abs() < 1e-9);
    }

    #[test]
    fn test_token_score() {
        let rf = HeuristicRewardFunction::default();
        // 4096 of 8192 tokens: lat=1.0, tokens=0.5, eff=0.5 → 0.4 + 0.15 + 0.15 = 0.7
        let reward = rf.compute(0.0, 2048, 2048);
        assert!((reward - 0.7).abs() < 1e-9);
    }

    #[test]
    fn test_more_tokens_penalises() {
        let rf = HeuristicRewardFunction::default();
        let lean = rf.compute(1.0, 100, 100);
        let heavy = rf.compute(1.0, 3000, 3000);
        assert!(lean > heavy, "fewer tokens should score higher");
    }

    #[test]
    fn test_token_score_floors_at_zero() {
        let rf = HeuristicRewardFunction::default();
        // Past max_tokens the token score stays 0: lat=1.0, tokens=0, eff=0.5 → 0.55
        let reward = rf.compute(0.0, 10_000, 10_000);
        assert!((reward - 0.55).abs() < 1e-9);
    }

    #[test]
    fn test_zero_max_tokens_scores_tokens_zero() {
        let rf = HeuristicRewardFunction::new(0.4, 0.3, 0.3, 30.0, 0);
        let reward = rf.compute(0.0, 0, 0);
        assert!((reward - 0.55).abs() < 1e-9);
    }

    #[test]
    fn test_high_latency_penalises() {
        let rf = HeuristicRewardFunction::default();
        let fast = rf.compute(1.0, 50, 50);
        let slow = rf.compute(25.0, 50, 50);
        assert!(fast > slow, "faster should score higher");
    }

    #[test]
    fn test_clamp_bounds() {
        let rf = HeuristicRewardFunction::default();
        let r = rf.compute(100.0, u64::MAX, u64::MAX);
        assert!((0.0..=1.0).contains(&r));
    }
}
