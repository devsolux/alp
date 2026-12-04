//! MemoryBackend trait for all storage backends.

use alp_core::{ALPError, RetrievalResult};
use serde_json::Value;

pub trait MemoryBackend: Send + Sync {
    fn backend_id(&self) -> &str;
    fn store(
        &self,
        content: &str,
        source: &str,
        metadata: Option<&Value>,
    ) -> Result<String, ALPError>;
    fn retrieve(&self, query: &str, top_k: usize) -> Result<Vec<RetrievalResult>, ALPError>;
    fn delete(&self, doc_id: &str) -> Result<bool, ALPError>;
    fn clear(&self) -> Result<(), ALPError>;
    fn count(&self) -> Result<usize, ALPError>;
}
