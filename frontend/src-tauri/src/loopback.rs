//! HTTP clients for servers on this computer.
//!
//! By default reqwest sends every request through the system proxy. On macOS it reads the
//! proxy from the system settings but not their list of hosts to reach directly, so with a
//! proxy set even a request to `127.0.0.1` goes to it: the app finds neither Ollama nor its
//! own server, and the proxy sees what was meant for them. Requests to this computer
//! therefore start from [`client`], and requests to an address the person entered from
//! [`client_for`]. Only the checks with cloud providers use reqwest's own defaults.

use reqwest::ClientBuilder;

/// A client for a server on this computer: it never uses a proxy.
pub(crate) fn client() -> ClientBuilder {
    reqwest::Client::builder().no_proxy()
}

/// A client for the server at `base_url`, an address the person entered. It skips the proxy
/// only when that server is on this computer; another one may be reachable only through it.
pub(crate) fn client_for(base_url: &str) -> ClientBuilder {
    if is_loopback_url(base_url) {
        client()
    } else {
        reqwest::Client::builder()
    }
}

/// Whether `url` names this computer: `localhost`, a name under it, or a loopback address.
fn is_loopback_url(url: &str) -> bool {
    let Ok(url) = reqwest::Url::parse(url) else {
        return false;
    };
    let Some(host) = url.host_str() else {
        return false;
    };
    let address = host.trim_start_matches('[').trim_end_matches(']');
    if let Ok(address) = address.parse::<std::net::IpAddr>() {
        return address.to_canonical().is_loopback();
    }
    let name = host.strip_suffix('.').unwrap_or(host);
    name == "localhost" || name.ends_with(".localhost")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn loopback_addresses_are_recognised() {
        for url in [
            "http://127.0.0.1:1234",
            "http://127.1:1234/v1",
            "http://127.0.0.2",
            "https://localhost:8443",
            "http://LOCALHOST:1234",
            "http://localhost.:1234",
            "http://models.localhost:1234",
            "http://[::1]:1234",
            "http://[::ffff:127.0.0.1]:1234",
        ] {
            assert!(is_loopback_url(url), "{url}");
        }
    }

    #[test]
    fn other_hosts_are_not_loopback() {
        for url in [
            "http://192.168.1.5:1234",
            "http://10.0.0.1",
            "https://models.example",
            "http://localhost.example:1234",
            "http://notlocalhost:1234",
            "http://127.0.0.1.nip.io:1234",
            "http://[2001:db8::1]:1234",
            "http://127.0.0.1@models.example",
            "127.0.0.1:1234",
            "not a url",
            "",
        ] {
            assert!(!is_loopback_url(url), "{url}");
        }
    }

    /// The functions with a fixed port cannot run in a test, so their source is checked: a
    /// client built without this module would use the system proxy.
    #[test]
    fn only_the_cloud_key_check_builds_a_client_of_its_own() {
        for (name, source, allowed) in [
            ("lib.rs", include_str!("lib.rs"), 1),
            ("owned_server.rs", include_str!("owned_server.rs"), 0),
        ] {
            let source = source.split("\nmod tests {").next().unwrap();
            let built = ["Client::builder(", "Client::new(", "reqwest::get("]
                .map(|call| source.matches(call).count())
                .iter()
                .sum::<usize>();
            assert_eq!(built, allowed, "{name}");
        }
        let (_, check) = include_str!("lib.rs")
            .split_once("async fn check_cloud_key(")
            .unwrap();
        let (check, _) = check.split_once("\n}\n").unwrap();
        assert!(check.contains("reqwest::Client::builder("));
    }
}
