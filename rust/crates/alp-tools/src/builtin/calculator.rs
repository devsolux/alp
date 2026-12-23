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
                "description": "Mathematical expression to evaluate, such as 'sqrt(16) + 2^3'. \
                                log is base 10, ln is the natural logarithm."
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

/// Evaluate `expression` with meval's functions plus the logarithms it lacks.
fn evaluate(expression: &str) -> Result<f64, meval::Error> {
    let mut context = meval::Context::new();
    context
        .func("log", f64::log10)
        .func("log10", f64::log10)
        .func("log2", f64::log2);
    // `**` never occurs in an expression meval accepts, and its `^` has the
    // precedence and associativity of Python's `**`. The space keeps the byte
    // positions in meval's error messages.
    meval::eval_str_with_context(expression.replace("**", " ^"), context)
}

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
        match std::panic::catch_unwind(|| evaluate(expression)) {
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

    #[test]
    fn test_calculator_logarithms_and_double_star_power() {
        for (expression, expected) in [
            ("log(100)", 2.0),
            ("log10(1000)", 3.0),
            ("log2(8)", 3.0),
            ("ln(e)", 1.0),
            ("2**10", 1024.0),
            ("2 ** 3 ** 2", 512.0),
            ("-2**2", -4.0),
            ("2**-1", 0.5),
            ("2^10", 1024.0),
        ] {
            let result = CalculatorTool
                .execute(&serde_json::json!({"expression": expression}))
                .unwrap();
            assert!(result.success, "{expression}: {}", result.content);
            let value: f64 = result.content.parse().unwrap();
            assert!((value - expected).abs() < 1e-9, "{expression} = {value}");
        }
    }

    #[test]
    fn test_calculator_rejects_malformed_powers() {
        for expression in [
            "2***3",
            "2* *3",
            "**2",
            "2**",
            "2****3",
            "log()",
            "log(1, 2)",
        ] {
            let result = CalculatorTool
                .execute(&serde_json::json!({"expression": expression}))
                .unwrap();
            assert!(!result.success, "{expression}: {}", result.content);
            // The message quotes what the caller wrote, not the translation.
            assert!(result.content.contains(expression), "{}", result.content);
        }
    }
}
