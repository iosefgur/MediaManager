//! In-app video playback. The web view's `<video>` cannot send the session's Authorization header
//! and the content security policy allows no network address, so it reads a playback copy through
//! this custom URI scheme, `mmstream`. On Windows the web view addresses it as
//! `http://mmstream.localhost/<token>/<name>`, elsewhere as `mmstream://localhost/<token>/<name>`.
//!
//! As narrow as the player and editor commands:
//!
//! * only GET and HEAD, and only a path `/<43 characters of [A-Za-z0-9_-]>/<name without />`;
//! * the request goes to the one configured server, at `/api/v1/stream/<token>/<name>`, with the
//!   shared client; only `Range` is sent on (never Authorization, cookies or `If-Range`);
//! * a Tauri response holds its whole body, so at most 4 MiB are asked for each time and the
//!   media element asks for the next part;
//! * the token is a password for some hours: it is never logged, never put in an error text and
//!   never written to disk.

use tauri::{
    http::{header, Method, Request, Response, StatusCode},
    Manager, UriSchemeContext, UriSchemeResponder,
};

use crate::net::{target, Net};

/// The most the shell asks the server for in one answer.
pub const MAX_PART: u64 = 4 * 1024 * 1024;

const TOKEN_LEN: usize = 43;

/// The server path for a request path `/<token>/<name>`, or None when it does not have exactly that shape.
pub fn server_path(path: &str) -> Option<String> {
    let rest = path.strip_prefix('/')?;
    let (token, name) = rest.split_once('/')?;
    let token_ok = token.len() == TOKEN_LEN
        && token.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_');
    let name_ok = !name.is_empty()
        && !name.contains('/')
        && !name.contains('\\')
        && !name.contains("..")
        && !name.contains('?')
        && !name.contains('#')
        && !name.chars().any(|c| c.is_control());
    if token_ok && name_ok {
        Some(format!("/api/v1/stream/{token}/{name}"))
    } else {
        None
    }
}

/// The `Range` header to send: never more than `MAX_PART` bytes, and always a range, so a
/// request without one becomes `bytes=0-4194303`. None when the header cannot be understood
/// (several ranges and the like): the caller then asks for the first part instead.
pub fn capped_range(range: Option<&str>) -> Option<String> {
    let Some(raw) = range else {
        return Some(format!("bytes=0-{}", MAX_PART - 1));
    };
    let spec = raw.trim().strip_prefix("bytes=")?;
    if spec.contains(',') {
        return None;
    }
    let (a, b) = spec.split_once('-')?;
    if a.is_empty() {
        // Suffix: the last n bytes, at most MAX_PART of them.
        let n: u64 = b.trim().parse().ok()?;
        return Some(format!("bytes=-{}", n.min(MAX_PART)));
    }
    let start: u64 = a.trim().parse().ok()?;
    let limit = start.saturating_add(MAX_PART - 1);
    let end = match b.trim() {
        "" => limit,
        text => text.parse::<u64>().ok()?.min(limit),
    };
    if end < start {
        return None;
    }
    Some(format!("bytes={start}-{end}"))
}

fn empty(status: StatusCode) -> Response<Vec<u8>> {
    Response::builder().status(status).body(Vec::new()).unwrap()
}

async fn answer(app: tauri::AppHandle, request: Request<Vec<u8>>) -> Response<Vec<u8>> {
    let method = request.method().clone();
    if method != Method::GET && method != Method::HEAD {
        return empty(StatusCode::METHOD_NOT_ALLOWED);
    }
    let Some(path) = server_path(request.uri().path()) else {
        return empty(StatusCode::NOT_FOUND);
    };
    let net = app.state::<Net>();
    let Ok((url, client)) = target(&net, &path) else {
        return empty(StatusCode::BAD_GATEWAY);
    };
    let range = request.headers().get(header::RANGE).and_then(|v| v.to_str().ok());
    let mut builder = client.request(method.clone(), url);
    match capped_range(range) {
        Some(r) => builder = builder.header(header::RANGE, r),
        // An odd Range is not passed on: the first part is asked for instead.
        None => builder = builder.header(header::RANGE, format!("bytes=0-{}", MAX_PART - 1)),
    }
    let Ok(resp) = builder.send().await else {
        // No error text is kept at all, so the token cannot leak through it.
        return empty(StatusCode::BAD_GATEWAY);
    };
    let status = resp.status();
    let mut out = Response::builder().status(status.as_u16());
    for name in [header::CONTENT_TYPE, header::CONTENT_LENGTH, header::CONTENT_RANGE, header::ACCEPT_RANGES, header::ETAG] {
        if let Some(v) = resp.headers().get(&name) {
            out = out.header(name.as_str(), v.as_bytes());
        }
    }
    if !(status.is_success()) || method == Method::HEAD {
        return out.body(Vec::new()).unwrap_or_else(|_| empty(StatusCode::BAD_GATEWAY));
    }
    match resp.bytes().await {
        Ok(bytes) if bytes.len() as u64 <= MAX_PART => out.body(bytes.to_vec()).unwrap_or_else(|_| empty(StatusCode::BAD_GATEWAY)),
        _ => empty(StatusCode::BAD_GATEWAY),
    }
}

pub fn handle(ctx: UriSchemeContext<'_, tauri::Wry>, request: Request<Vec<u8>>, responder: UriSchemeResponder) {
    let app = ctx.app_handle().clone();
    tauri::async_runtime::spawn(async move {
        let response = answer(app, request).await;
        responder.respond(response);
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    const TOKEN: &str = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQ";

    #[test]
    fn token_is_43_characters() {
        assert_eq!(TOKEN.len(), 43);
    }

    #[test]
    fn accepts_only_token_and_name() {
        assert_eq!(server_path(&format!("/{TOKEN}/clip%20one.mp4")), Some(format!("/api/v1/stream/{TOKEN}/clip%20one.mp4")));
        for bad in [
            "/".to_string(),
            format!("/{}/x.mp4", &TOKEN[..42]),
            format!("/{TOKEN}x/x.mp4"),
            format!("/{TOKEN}/a/b.mp4"),
            format!("/{TOKEN}/"),
            format!("/{TOKEN}/..%2f"),
            format!("/{TOKEN}/a..b"),
            format!("/{TOKEN}"),
            format!("/api/v1/assets/{TOKEN}/x"),
            format!("/{}!/x.mp4", &TOKEN[..42]),
        ] {
            assert_eq!(server_path(&bad), None, "{bad}");
        }
    }

    #[test]
    fn caps_ranges_to_four_mib() {
        assert_eq!(capped_range(None).as_deref(), Some("bytes=0-4194303"));
        assert_eq!(capped_range(Some("bytes=100-")).as_deref(), Some("bytes=100-4194403"));
        assert_eq!(capped_range(Some("bytes=0-99")).as_deref(), Some("bytes=0-99"));
        assert_eq!(capped_range(Some("bytes=0-99999999")).as_deref(), Some("bytes=0-4194303"));
        assert_eq!(capped_range(Some("bytes=-100")).as_deref(), Some("bytes=-100"));
        assert_eq!(capped_range(Some("bytes=-99999999")).as_deref(), Some("bytes=-4194304"));
        assert_eq!(capped_range(Some("bytes=0-1,5-6")), None);
        assert_eq!(capped_range(Some("bytes=9-3")), None);
        assert_eq!(capped_range(Some("items=1-2")), None);
    }
}
