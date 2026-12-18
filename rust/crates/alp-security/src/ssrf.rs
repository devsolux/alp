//! SSRF protection — block requests to private IPs and cloud metadata endpoints.

use std::collections::HashSet;
use std::net::{IpAddr, Ipv4Addr, Ipv6Addr, ToSocketAddrs};
use std::sync::LazyLock;

static BLOCKED_HOSTS: LazyLock<HashSet<&'static str>> = LazyLock::new(|| {
    HashSet::from([
        "169.254.169.254",
        "metadata.google.internal",
        "metadata.google.com",
        "100.100.100.200",
    ])
});

/// Normalize an IPv6 address to its embedded IPv4 if it is an IPv4-mapped
/// (`::ffff:a.b.c.d`) or IPv4-compatible (`::a.b.c.d`, deprecated) form.
/// Returns `None` for `::` and `::1` (these are checked as IPv6 directly).
fn embedded_ipv4(v6: &Ipv6Addr) -> Option<Ipv4Addr> {
    if let Some(v4) = v6.to_ipv4_mapped() {
        return Some(v4);
    }
    let seg = v6.segments();
    // NAT64 well-known prefix 64:ff9b::/96 (RFC 6052): IPv4 in the last 32 bits.
    if seg[0] == 0x0064
        && seg[1] == 0xff9b
        && seg[2] == 0
        && seg[3] == 0
        && seg[4] == 0
        && seg[5] == 0
    {
        return Some(Ipv4Addr::new(
            (seg[6] >> 8) as u8,
            (seg[6] & 0xff) as u8,
            (seg[7] >> 8) as u8,
            (seg[7] & 0xff) as u8,
        ));
    }
    // 6to4 2002::/16 (RFC 3056): IPv4 in bits 16-47.
    if seg[0] == 0x2002 {
        return Some(Ipv4Addr::new(
            (seg[1] >> 8) as u8,
            (seg[1] & 0xff) as u8,
            (seg[2] >> 8) as u8,
            (seg[2] & 0xff) as u8,
        ));
    }
    // IPv4-compatible (::a.b.c.d) — RFC 4291 deprecated but still parseable.
    // Excludes `::` and `::1` which must be classified as IPv6.
    let segments = v6.segments();
    if segments[0] == 0
        && segments[1] == 0
        && segments[2] == 0
        && segments[3] == 0
        && segments[4] == 0
        && segments[5] == 0
        && !v6.is_unspecified()
        && !v6.is_loopback()
    {
        let octets: [u8; 4] = [
            (segments[6] >> 8) as u8,
            (segments[6] & 0xff) as u8,
            (segments[7] >> 8) as u8,
            (segments[7] & 0xff) as u8,
        ];
        return Some(Ipv4Addr::from(octets));
    }
    None
}

/// Check if an IP address is private/reserved.
pub fn is_private_ip(ip: &IpAddr) -> bool {
    match ip {
        IpAddr::V4(v4) => {
            v4.is_loopback()
                || v4.is_private()
                || v4.is_link_local()
                || is_in_cidr_v4(v4, Ipv4Addr::new(169, 254, 0, 0), 16)
                || *v4 == Ipv4Addr::UNSPECIFIED
                || v4.is_broadcast()
                || v4.is_multicast()
                // 0.0.0.0/8 — current network, routes to localhost on Linux
                || v4.octets()[0] == 0
                // 100.64.0.0/10 — shared address space (CGNAT). Alibaba's
                // metadata service (100.100.100.200) lives here.
                || is_in_cidr_v4(v4, Ipv4Addr::new(100, 64, 0, 0), 10)
                // 192.0.0.0/24 — IETF protocol assignments
                || (is_in_cidr_v4(v4, Ipv4Addr::new(192, 0, 0, 0), 24)
                    && v4.octets() != [192, 0, 0, 9]
                    && v4.octets() != [192, 0, 0, 10])
                // 198.18.0.0/15 — benchmarking
                || is_in_cidr_v4(v4, Ipv4Addr::new(198, 18, 0, 0), 15)
                // 240.0.0.0/4 — reserved (includes 255.255.255.255)
                || is_in_cidr_v4(v4, Ipv4Addr::new(240, 0, 0, 0), 4)
        }
        IpAddr::V6(v6) => {
            // IPv4-mapped (`::ffff:a.b.c.d`) and IPv4-compatible (`::a.b.c.d`)
            // addresses must be classified by their embedded IPv4. Without
            // this, the IPv6 checks below never match RFC1918 / loopback /
            // link-local ranges and the address is treated as public.
            if let Some(v4) = embedded_ipv4(v6) {
                return is_private_ip(&IpAddr::V4(v4));
            }
            v6.is_loopback()
                || v6.is_unspecified()
                || v6.is_multicast()
                || is_ula_v6(v6)
                || is_link_local_v6(v6)
                // RFC 8215 local-use translation prefix is not global space.
                || (v6.segments()[0] == 0x64
                    && v6.segments()[1] == 0xff9b
                    && v6.segments()[2] == 1)
        }
    }
}

fn is_in_cidr_v4(addr: &Ipv4Addr, network: Ipv4Addr, prefix_len: u32) -> bool {
    let mask = if prefix_len == 0 {
        0u32
    } else {
        !0u32 << (32 - prefix_len)
    };
    (u32::from(*addr) & mask) == (u32::from(network) & mask)
}

fn is_ula_v6(addr: &Ipv6Addr) -> bool {
    let segments = addr.segments();
    (segments[0] & 0xfe00) == 0xfc00
}

fn is_link_local_v6(addr: &Ipv6Addr) -> bool {
    let segments = addr.segments();
    (segments[0] & 0xffc0) == 0xfe80
}

/// Environment variable that lets a trusted, non-exposed install allow URLs
/// whose host does not resolve. Shared with the Python fallback.
const FAIL_OPEN_ENV: &str = "ALP_SSRF_FAIL_OPEN";

/// True when `ALP_SSRF_FAIL_OPEN` is `1`, `true` or `yes` (any case).
fn fail_open_from_env() -> bool {
    std::env::var(FAIL_OPEN_ENV).is_ok_and(|value| {
        matches!(
            value.trim().to_ascii_lowercase().as_str(),
            "1" | "true" | "yes"
        )
    })
}

/// The authority as RFC 3986 delimits it: after `scheme:` and an optional
/// `//`, up to the first `/`, `?` or `#`.
///
/// WHATWG parsers (the `url` crate, browsers) also end the authority at `\`
/// for http(s); RFC 3986 clients such as httpx do not. Inspecting this raw
/// slice finds the characters on which the two kinds of parser disagree.
fn raw_authority(url_str: &str) -> &str {
    let rest = url_str.split_once(':').map_or("", |(_, rest)| rest);
    let rest = rest.strip_prefix("//").unwrap_or(rest);
    let end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
    &rest[..end]
}

/// Reject URL text that HTTP clients do not parse alike.
///
/// The guard and the client that later sends the request must agree on the
/// host. Userinfo (`user@host`), a backslash in the authority and control
/// characters are where WHATWG and RFC 3986 parsers diverge, e.g.
/// `http://8.8.8.8\@127.0.0.1/` is host 8.8.8.8 to the `url` crate but
/// 127.0.0.1 to httpx.
fn ambiguous_url(url_str: &str) -> Option<String> {
    if url_str.chars().any(|c| c.is_ascii_control()) {
        return Some("URL contains control characters".into());
    }
    let authority = raw_authority(url_str);
    if authority.contains('\\') {
        return Some("URL authority contains a backslash".into());
    }
    if authority.contains('@') {
        return Some("URL must not contain credentials (user@host)".into());
    }
    if authority.contains(char::is_whitespace) {
        return Some("URL authority contains whitespace".into());
    }
    None
}

/// Check a URL for SSRF vulnerabilities.
/// Returns an error message or None if safe.
///
/// A host that does not resolve is blocked (fail closed) unless
/// `ALP_SSRF_FAIL_OPEN` is set: the HTTP client may resolve it differently a
/// moment later.
pub fn check_ssrf(url_str: &str) -> Option<String> {
    check_ssrf_with(url_str, fail_open_from_env())
}

fn check_ssrf_with(url_str: &str, fail_open: bool) -> Option<String> {
    if let Some(reason) = ambiguous_url(url_str) {
        return Some(reason);
    }
    let parsed = match url::Url::parse(url_str) {
        Ok(u) => u,
        Err(_) => return Some("Invalid URL".into()),
    };
    if !parsed.username().is_empty() || parsed.password().is_some() {
        return Some("URL must not contain credentials (user@host)".into());
    }

    // Use the typed `Host` enum rather than `host_str()`. `host_str()` returns
    // IPv6 addresses with brackets and in canonicalized hex form (e.g.
    // `[::ffff:7f00:1]`), which neither `IpAddr::from_str` nor a string-based
    // `BLOCKED_HOSTS` lookup can match against.
    let host = match parsed.host() {
        Some(h) => h,
        None => return Some("No hostname in URL".into()),
    };

    let literal_ip: Option<IpAddr> = match &host {
        url::Host::Ipv4(v4) => Some(IpAddr::V4(*v4)),
        url::Host::Ipv6(v6) => Some(
            // Normalize IPv4-mapped / IPv4-compatible IPv6 to embedded IPv4
            // so the `BLOCKED_HOSTS` and private-range checks below catch
            // them. This is the core SSRF fix.
            embedded_ipv4(v6).map(IpAddr::V4).unwrap_or(IpAddr::V6(*v6)),
        ),
        url::Host::Domain(_) => None,
    };

    // Build the canonical host string for `BLOCKED_HOSTS` lookup. For IPv4
    // (including normalized IPv4-mapped forms) this is the dotted-decimal
    // representation; for IPv6 it is the un-bracketed canonical form.
    let canonical_host: String = match (&literal_ip, &host) {
        (Some(IpAddr::V4(v4)), _) => v4.to_string(),
        (Some(IpAddr::V6(v6)), _) => v6.to_string(),
        (None, url::Host::Domain(d)) => d.to_string(),
        _ => unreachable!(),
    };

    // "metadata.google.internal." (fully qualified, trailing dot) names the
    // same host as "metadata.google.internal", and hosts of non-special
    // schemes keep their case, so compare without either difference.
    let blocklist_key = canonical_host.trim_end_matches('.').to_ascii_lowercase();
    if BLOCKED_HOSTS.contains(blocklist_key.as_str()) {
        return Some(format!(
            "Blocked host: {canonical_host} (cloud metadata endpoint)"
        ));
    }

    if let Some(ip) = literal_ip {
        if is_private_ip(&ip) {
            return Some(format!("URL resolves to private IP: {ip}"));
        }
        return None;
    }

    // Domain hostname — fall through to DNS resolution.
    let port = parsed.port().unwrap_or(match parsed.scheme() {
        "https" => 443,
        _ => 80,
    });

    let addr_str = format!("{canonical_host}:{port}");
    let addrs: Vec<IpAddr> = addr_str
        .to_socket_addrs()
        .map(|addrs| addrs.map(|addr| addr.ip()).collect())
        .unwrap_or_default();
    if addrs.is_empty() {
        if fail_open {
            return None;
        }
        return Some(format!(
            "Could not resolve host (blocked, fail-closed): {canonical_host}"
        ));
    }
    addrs
        .iter()
        .find(|ip| is_private_ip(ip))
        .map(|ip| format!("URL resolves to private IP: {ip}"))
}

/// Check the answers of the lookup an HTTP client connects with.
/// Returns an error message or None if the client may connect.
///
/// `check_ssrf` resolves the host for the URL check, and the client resolves
/// it again to connect; a DNS server can answer the second lookup with a
/// private address (DNS rebinding). A client's resolver calls this on the
/// answers it is about to connect to, so the address checked is the address
/// connected to. One private, reserved or metadata answer refuses the host,
/// as `check_ssrf` does.
pub fn check_connect_addrs(host: &str, addrs: &[IpAddr]) -> Option<String> {
    let name = host
        .trim_start_matches('[')
        .trim_end_matches(']')
        .trim_end_matches('.')
        .to_ascii_lowercase();
    if BLOCKED_HOSTS.contains(name.as_str()) {
        return Some(format!("Blocked host: {name} (cloud metadata endpoint)"));
    }
    if addrs.is_empty() {
        return Some(format!("Could not resolve host: {name}"));
    }
    addrs
        .iter()
        .find(|ip| is_private_ip(ip))
        .map(|ip| format!("{name} resolves to private IP: {ip}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_private_ip_detection() {
        assert!(is_private_ip(&IpAddr::V4(Ipv4Addr::new(10, 0, 0, 1))));
        assert!(is_private_ip(&IpAddr::V4(Ipv4Addr::new(192, 168, 1, 1))));
        assert!(is_private_ip(&IpAddr::V4(Ipv4Addr::new(172, 16, 0, 1))));
        assert!(is_private_ip(&IpAddr::V4(Ipv4Addr::LOCALHOST)));
    }

    #[test]
    fn test_cgnat_and_reserved_ranges_are_private() {
        for (a, b, c, d) in [
            (100, 100, 100, 200),
            (100, 64, 0, 1),
            (100, 127, 255, 255),
            (198, 18, 0, 1),
            (192, 0, 0, 192),
            (240, 0, 0, 1),
        ] {
            assert!(is_private_ip(&IpAddr::V4(Ipv4Addr::new(a, b, c, d))));
        }
        assert!(!is_private_ip(&IpAddr::V4(Ipv4Addr::new(100, 128, 0, 1))));
        assert!(!is_private_ip(&IpAddr::V4(Ipv4Addr::new(198, 20, 0, 1))));
        // Globally reachable PCP and TURN anycast exceptions in 192.0.0/24.
        assert!(!is_private_ip(&IpAddr::V4(Ipv4Addr::new(192, 0, 0, 9))));
        assert!(!is_private_ip(&IpAddr::V4(Ipv4Addr::new(192, 0, 0, 10))));
    }

    #[test]
    fn test_nat64_and_6to4_use_embedded_ipv4() {
        let nat64_loopback: Ipv6Addr = "64:ff9b::7f00:1".parse().unwrap();
        let nat64_public: Ipv6Addr = "64:ff9b::808:808".parse().unwrap();
        let sixtofour_loopback: Ipv6Addr = "2002:7f00:1::1".parse().unwrap();
        let sixtofour_public: Ipv6Addr = "2002:808:808::1".parse().unwrap();
        assert!(is_private_ip(&IpAddr::V6(nat64_loopback)));
        assert!(!is_private_ip(&IpAddr::V6(nat64_public)));
        assert!(is_private_ip(&IpAddr::V6(sixtofour_loopback)));
        assert!(!is_private_ip(&IpAddr::V6(sixtofour_public)));
    }

    #[test]
    fn test_local_use_nat64_prefix_is_blocked() {
        for address in [
            "64:ff9b:1::",
            "64:ff9b:1::7f00:1",
            "64:ff9b:1:ffff:ffff:ffff:ffff:ffff",
        ] {
            assert!(is_private_ip(&address.parse().unwrap()));
        }
        assert!(!is_private_ip(&"64:ff9b:2::1".parse().unwrap()));
    }

    #[test]
    fn test_public_ip_allowed() {
        assert!(!is_private_ip(&IpAddr::V4(Ipv4Addr::new(8, 8, 8, 8))));
        assert!(!is_private_ip(&IpAddr::V4(Ipv4Addr::new(1, 1, 1, 1))));
    }

    #[test]
    fn test_blocked_metadata_host() {
        let result = check_ssrf("http://169.254.169.254/latest/meta-data/");
        assert!(result.is_some());
        assert!(result.unwrap().contains("Blocked host"));
    }

    #[test]
    fn test_blocked_metadata_host_trailing_dot_and_case() {
        for url in [
            "http://metadata.google.internal./computeMetadata/v1/",
            "http://metadata.google.internal../",
            "http://METADATA.Google.Internal./",
            "gopher://METADATA.GOOGLE.INTERNAL/",
        ] {
            let result = check_ssrf(url);
            assert!(
                result
                    .as_deref()
                    .is_some_and(|r| r.contains("Blocked host")),
                "{url}: {result:?}"
            );
        }
    }

    #[test]
    fn test_invalid_url() {
        let result = check_ssrf("not-a-url");
        assert!(result.is_some());
    }

    #[test]
    fn test_ipv4_mapped_ipv6_loopback_is_private() {
        // ::ffff:127.0.0.1
        let mapped: Ipv6Addr = "::ffff:127.0.0.1".parse().unwrap();
        assert!(is_private_ip(&IpAddr::V6(mapped)));
    }

    #[test]
    fn test_ipv4_mapped_ipv6_rfc1918_is_private() {
        for s in ["::ffff:10.0.0.1", "::ffff:172.16.0.1", "::ffff:192.168.1.1"] {
            let v6: Ipv6Addr = s.parse().unwrap();
            assert!(is_private_ip(&IpAddr::V6(v6)), "{s} should be private");
        }
    }

    #[test]
    fn test_ipv4_mapped_ipv6_link_local_is_private() {
        let v6: Ipv6Addr = "::ffff:169.254.0.1".parse().unwrap();
        assert!(is_private_ip(&IpAddr::V6(v6)));
    }

    #[test]
    fn test_ipv4_mapped_public_ipv6_allowed() {
        // ::ffff:8.8.8.8 — public IPv4 wrapped as IPv6 must NOT be flagged.
        let v6: Ipv6Addr = "::ffff:8.8.8.8".parse().unwrap();
        assert!(!is_private_ip(&IpAddr::V6(v6)));
    }

    #[test]
    fn test_ipv6_unspecified_is_private() {
        assert!(is_private_ip(&IpAddr::V6(Ipv6Addr::UNSPECIFIED)));
    }

    #[test]
    fn test_check_ssrf_blocks_ipv4_mapped_loopback_url() {
        let result = check_ssrf("http://[::ffff:127.0.0.1]:6666");
        assert!(result.is_some(), "::ffff:127.0.0.1 must be blocked");
        assert!(result.unwrap().contains("private IP"));
    }

    #[test]
    fn test_check_ssrf_blocks_ipv4_mapped_rfc1918_url() {
        for url in [
            "http://[::ffff:10.0.0.1]/",
            "http://[::ffff:192.168.1.1]/",
            "http://[::ffff:172.16.0.1]/",
        ] {
            let result = check_ssrf(url);
            assert!(result.is_some(), "{url} must be blocked");
        }
    }

    #[test]
    fn test_check_ssrf_blocks_ipv4_mapped_metadata_url() {
        // ::ffff:169.254.169.254 — IPv4-mapped form of AWS/GCP metadata IP.
        let result = check_ssrf("http://[::ffff:169.254.169.254]/latest/meta-data/");
        assert!(result.is_some());
    }

    #[test]
    fn test_check_ssrf_blocks_ipv6_loopback_literal() {
        // Bracketed IPv6 literal must be checked even though `host:port`
        // string parsing of the unbracketed form is ambiguous.
        let result = check_ssrf("http://[::1]:80/");
        assert!(result.is_some());
    }

    #[test]
    fn test_check_ssrf_allows_ipv4_mapped_public() {
        let result = check_ssrf("http://[::ffff:8.8.8.8]/");
        assert!(
            result.is_none(),
            "public IP wrapped as IPv6 must be allowed"
        );
    }

    #[test]
    fn test_check_ssrf_blocks_ipv4_mapped_alibaba_metadata() {
        // ::ffff:100.100.100.200 — Alibaba metadata; not in any private CIDR,
        // so must be caught by `BLOCKED_HOSTS` lookup on the normalized IPv4.
        let result = check_ssrf("http://[::ffff:100.100.100.200]/");
        assert!(
            result.is_some(),
            "Alibaba metadata via mapped form must be blocked"
        );
        assert!(result.unwrap().contains("Blocked host"));
    }

    #[test]
    fn test_check_ssrf_blocks_ipv4_compatible_loopback() {
        // ::127.0.0.1 — deprecated IPv4-compatible form; defense-in-depth.
        let result = check_ssrf("http://[::127.0.0.1]/");
        assert!(result.is_some(), "::127.0.0.1 must be blocked");
    }

    #[test]
    fn test_check_ssrf_blocks_zero_dot_zero() {
        // 0.0.0.0 — connects to localhost on Linux.
        let result = check_ssrf("http://0.0.0.0/");
        assert!(result.is_some());
    }

    #[test]
    fn test_is_private_ip_unspecified_v4_v6() {
        assert!(is_private_ip(&IpAddr::V4(Ipv4Addr::UNSPECIFIED)));
        assert!(is_private_ip(&IpAddr::V6(Ipv6Addr::UNSPECIFIED)));
    }

    #[test]
    fn test_is_private_ip_blocks_multicast_and_broadcast() {
        assert!(is_private_ip(&IpAddr::V4(Ipv4Addr::new(239, 0, 0, 1))));
        assert!(is_private_ip(&IpAddr::V4(Ipv4Addr::BROADCAST)));
    }

    #[test]
    fn test_parser_differential_urls_are_blocked() {
        // The `url` crate reads `\` as a path separator, httpx as part of the
        // userinfo: to httpx these all name 127.0.0.1 or the metadata host.
        for url in [
            r"http://8.8.8.8\@127.0.0.1:8000/v1/x",
            r"http://8.8.8.8\@169.254.169.254/latest/meta-data/",
            r"http://example.com:80\@127.0.0.1/",
            r"http:\\127.0.0.1\x",
            "http://8.8.8.8%5C@127.0.0.1/",
            "http://8.8.8.8%5c@127.0.0.1/",
            "http://user:pass@8.8.8.8/",
            "http://user@8.8.8.8/",
            "http://:@8.8.8.8/",
            "http://example.com\t@127.0.0.1/",
            "http://8.8.8.8\n/",
            "http://8.8.8.8 @127.0.0.1/",
        ] {
            let result = check_ssrf_with(url, true);
            assert!(result.is_some(), "{url:?} must be blocked");
        }
    }

    #[test]
    fn test_raw_authority() {
        assert_eq!(raw_authority(r"http://a\@b:1/c?d#e"), r"a\@b:1");
        assert_eq!(raw_authority(r"http:\\b\c"), r"\\b\c");
        assert_eq!(raw_authority("http://b?x=@c"), "b");
        assert_eq!(raw_authority("http://b#@c"), "b");
        assert_eq!(raw_authority("not-a-url"), "");
    }

    #[test]
    fn test_userinfo_after_query_or_fragment_is_not_credentials() {
        // `@` outside the authority names no user: both parsers agree.
        assert!(check_ssrf_with("http://8.8.8.8/?next=@127.0.0.1", true).is_none());
        assert!(check_ssrf_with("http://8.8.8.8/#@127.0.0.1", true).is_none());
    }

    #[test]
    fn test_ipv4_mapped_and_expanded_ipv6_literals_are_blocked() {
        for url in [
            "http://[::ffff:127.0.0.1]/",
            "http://[0:0:0:0:0:ffff:7f00:1]/",
            "http://[::ffff:a9fe:a9fe]/latest/meta-data/",
            "http://[64:ff9b::7f00:1]/",
        ] {
            assert!(
                check_ssrf_with(url, true).is_some(),
                "{url} must be blocked"
            );
        }
    }

    #[test]
    fn test_unresolvable_host_fails_closed() {
        // RFC 6761 reserves .invalid: it never resolves.
        let url = "http://alp-ssrf-check.invalid/";
        let blocked = check_ssrf_with(url, false);
        assert!(
            blocked
                .as_deref()
                .is_some_and(|reason| reason.contains("fail-closed")),
            "{blocked:?}"
        );
        assert_eq!(check_ssrf_with(url, true), None);
    }

    #[test]
    fn test_public_ip_literal_is_allowed() {
        assert_eq!(check_ssrf_with("http://8.8.8.8/dns-query", false), None);
    }

    #[test]
    fn test_connect_addrs_are_checked_like_the_url() {
        let public: IpAddr = "93.184.216.34".parse().unwrap();
        assert_eq!(check_connect_addrs("example.com", &[public]), None);
        for private in ["127.0.0.1", "169.254.169.254", "::ffff:10.0.0.1", "fe80::1"] {
            let ip: IpAddr = private.parse().unwrap();
            let reason = check_connect_addrs("rebind.example", &[ip]).unwrap();
            assert!(reason.contains("private IP"), "{reason}");
        }
        // One private answer among public ones refuses the host.
        let mixed = [public, "10.0.0.5".parse().unwrap()];
        assert!(check_connect_addrs("mixed.example", &mixed).is_some());
        assert!(
            check_connect_addrs("Metadata.Google.Internal.", &[public])
                .unwrap()
                .contains("metadata")
        );
        assert!(
            check_connect_addrs("nowhere.example", &[])
                .unwrap()
                .contains("Could not resolve")
        );
    }

    #[test]
    fn test_embedded_ipv4_compatibility() {
        // IPv4-compatible: ::a.b.c.d
        let v6: Ipv6Addr = "::127.0.0.1".parse().unwrap();
        assert_eq!(embedded_ipv4(&v6), Some(Ipv4Addr::new(127, 0, 0, 1)));
        // ::1 must NOT be treated as IPv4-compatible
        assert_eq!(embedded_ipv4(&Ipv6Addr::LOCALHOST), None);
        // :: must NOT be treated as IPv4-compatible
        assert_eq!(embedded_ipv4(&Ipv6Addr::UNSPECIFIED), None);
        // Mapped form
        let v6: Ipv6Addr = "::ffff:127.0.0.1".parse().unwrap();
        assert_eq!(embedded_ipv4(&v6), Some(Ipv4Addr::new(127, 0, 0, 1)));
    }
}
