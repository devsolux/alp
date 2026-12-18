//! Calculator tool — evaluate mathematical expressions.

use crate::traits::BaseTool;
use alp_core::{ALPError, ToolResult, ToolSpec};
use serde_json::Value;
use std::collections::HashMap;
use std::sync::LazyLock;

static SPEC: LazyLock<ToolSpec> = LazyLock::new(|| ToolSpec {
    name: "calculator".into(),
    description: "Evaluate a mathematical expression".into(),
    parameters: serde_json::json!({
        "type": "object",
        "properties": {
            "expression": {
                "type": "string",
                "description": "Mathematical expression to evaluate"
            }
        },
        "required": ["expression"]
    }),
    category: "math".into(),
    latency_estimate: 0.0,
    requires_confirmation: false,
    timeout_seconds: 5.0,
    required_capabilities: vec![],
    metadata: HashMap::new(),
});

pub struct CalculatorTool;

impl BaseTool for CalculatorTool {
    fn tool_id(&self) -> &str {
        "calculator"
    }

    fn spec(&self) -> &ToolSpec {
        &SPEC
    }

    fn execute(&self, params: &Value) -> Result<ToolResult, ALPError> {
        let expression = params["expression"].as_str().unwrap_or("").trim();
        if expression.is_empty() {
            return Ok(ToolResult::failure("calculator", "No expression provided."));
        }

        // meval's tokenizer panics on some malformed input. A panic must not
        // cross into Python (PyO3 raises PanicException, a BaseException that
        // escapes the tool executor), so it becomes a failed result.
        match std::panic::catch_unwind(|| meval::eval_str(expression)) {
            Ok(Ok(result)) => Ok(ToolResult::success("calculator", result.to_string())),
            Ok(Err(e)) => Ok(ToolResult::failure(
                "calculator",
                format!("Error evaluating '{expression}': {e}"),
            )),
            Err(_) => Ok(ToolResult::failure(
                "calculator",
                format!("Error evaluating '{expression}': malformed expression"),
            )),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_calculator_basic() {
        let tool = CalculatorTool;
        let result = tool
            .execute(&serde_json::json!({"expression": "2 + 2"}))
            .unwrap();
        assert!(result.success);
        assert_eq!(result.content, "4");
    }

    #[test]
    fn test_calculator_complex() {
        let tool = CalculatorTool;
        let result = tool
            .execute(&serde_json::json!({"expression": "sin(3.14159/2)"}))
            .unwrap();
        assert!(result.success);
        let val: f64 = result.content.parse().unwrap();
        assert!((val - 1.0).abs() < 0.01);
    }

    #[test]
    fn test_calculator_blank_expression_is_a_failure_not_a_panic() {
        for expression in ["", " ", "\t", "\n", " \t\n "] {
            let result = CalculatorTool
                .execute(&serde_json::json!({"expression": expression}))
                .unwrap();
            assert!(!result.success, "{expression:?}");
            assert!(result.content.contains("No expression"), "{expression:?}");
        }
    }

    #[test]
    fn test_calculator_padded_expression_still_evaluates() {
        let result = CalculatorTool
            .execute(&serde_json::json!({"expression": "  2 + 2\n"}))
            .unwrap();
        assert!(result.success);
        assert_eq!(result.content, "4");
    }

    #[test]
    fn test_calculator_malformed_input_never_panics() {
        for expression in ["1 +  ", "1-\t", "max( ", "sqrt( ", "1 * ", "(", "1 , 2"] {
            let outcome = std::panic::catch_unwind(|| {
                CalculatorTool.execute(&serde_json::json!({"expression": expression}))
            });
            let result = outcome
                .unwrap_or_else(|_| panic!("{expression:?} panicked"))
                .unwrap();
            assert!(!result.success, "{expression:?}: {}", result.content);
        }
    }

    #[test]
    fn test_calculator_error() {
        let tool = CalculatorTool;
        let result = tool
            .execute(&serde_json::json!({"expression": "invalid"}))
            .unwrap();
        assert!(!result.success);
    }
}
