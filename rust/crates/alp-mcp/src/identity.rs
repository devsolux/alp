//! ALP's MCP server identity, the `Implementation` stamped on every result.
//!
//! The values match the Python server's (`alp.mcp.identity.server_info`) and
//! the root `server.json` registry descriptor; a test below keeps them in
//! step with `server.json`.

use serde_json::{Value, json};

pub const NAME: &str = "alp";
pub const SERVER_TITLE: &str = "ALP Tool Server";
pub const DESCRIPTION: &str =
    "Local-first framework for building and running AI agents on your own hardware";
pub const WEBSITE_URL: &str = "https://devsolux.github.io/alp/";
/// `docs/assets/logo.png` as published by the documentation site. ALP never
/// fetches it; a host may.
pub const ICON_SRC: &str = "https://devsolux.github.io/alp/assets/logo.png";

/// The `Implementation` ALP's MCP server reports.
pub fn server_info() -> Value {
    json!({
        "name": NAME,
        "title": SERVER_TITLE,
        "version": env!("CARGO_PKG_VERSION"),
        "description": DESCRIPTION,
        "websiteUrl": WEBSITE_URL,
        "icons": [{
            "src": ICON_SRC,
            "mimeType": "image/png",
            "sizes": ["128x128"],
        }],
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_server_info_matches_server_json() {
        let descriptor: Value =
            serde_json::from_str(include_str!("../../../../server.json")).unwrap();
        let info = server_info();
        for key in ["title", "version", "description", "websiteUrl", "icons"] {
            assert_eq!(info[key], descriptor[key], "{key}");
        }
        assert!(
            descriptor["name"]
                .as_str()
                .unwrap()
                .ends_with(&format!("/{NAME}"))
        );
    }
}
