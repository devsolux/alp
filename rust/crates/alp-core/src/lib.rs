//! ALP Core — foundation types, registry, config, and event bus.
//!
//! This crate provides the shared data types, configuration loading,
//! component registry, and event bus used by all other ALP crates.

pub mod config;
pub mod error;
pub mod events;
pub mod hardware;
pub mod model_catalog;
pub mod registry;
pub mod types;

pub use config::{ALPConfig, load_config};
pub use error::ALPError;
pub use events::{Event, EventBus, EventType};
pub use model_catalog::{BUILTIN_MODELS, merge_discovered_models, register_builtin_models};
pub use registry::TypedRegistry;
pub use types::*;
