use std::{collections::HashMap, sync::Mutex, time::Duration};

use futures_util::{SinkExt, StreamExt};
use serde::{Deserialize, Serialize};
use tauri::{ipc::{Channel, Response}, State};
use tokio::sync::{mpsc, oneshot};
use tokio_tungstenite::tungstenite::Message;
use url::Url;

const API_PREFIX: &str = "/api/v1/";
const ALLOWED_HEADERS: [&str; 6] = [
    "authorization",
    "content-type",
    "accept",
    "if-none-match",
    "range",
    "content-length",
];

#[derive(Default)]
pub struct Net {
    origin: Mutex<Option<Url>>,
    client: Mutex<Option<reqwest::Client>>,
    pending: Mutex<HashMap<u64, oneshot::Sender<()>>>,
    ws: Mutex<Option<mpsc::UnboundedSender<WsCommand>>>,
}

enum WsCommand {
    Send(String),
    Close,
}

#[derive(Serialize, Clone)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum WsEvent {
    Open,
    Text { text: String },
    Closed { code: u16 },
}

/// Accept only `http(s)://host[:port]`, with nothing else in it.
fn parse_origin(raw: &str) -> Result<Url, String> {
    let url = Url::parse(raw.trim()).map_err(|_| "The address is not valid.".to_string())?;
    if url.scheme() != "http" && url.scheme() != "https" {
        return Err("The address must start with http:// or https://.".into());
    }
    if url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
        || (url.path() != "/" && !url.path().is_empty())
    {
        return Err("Give only the host and port, for example http://192.168.1.10:8080.".into());
    }
    Ok(url)
}

fn api_url(net: &Net, path: &str) -> Result<Url, String> {
    let origin = net.origin.lock().unwrap().clone().ok_or("No server address is set.")?;
    let ok = path.starts_with(API_PREFIX)
        && !path.contains("..")
        && !path.contains('\\')
        && !path.contains("//")
        && !path.contains('@')
        && !path.chars().any(|c| c.is_control());
    if !ok {
        return Err("Path is not allowed.".into());
    }
    origin.join(path).map_err(|e| e.to_string()).and_then(|u| {
        if u.origin() == origin.origin() { Ok(u) } else { Err("Path is not allowed.".into()) }
    })
}

/// For the editor commands: the configured server's URL for `path` and the shared client.
pub(crate) fn target(net: &Net, path: &str) -> Result<(Url, reqwest::Client), String> {
    let url = api_url(net, path)?;
    let client = net.client.lock().unwrap().clone().ok_or("No server address is set.")?;
    Ok((url, client))
}

#[tauri::command]
pub fn set_server(net: State<Net>, origin: String) -> Result<String, String> {
    let url = parse_origin(&origin)?;
    *net.origin.lock().unwrap() = Some(url.clone());
    let client = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(10))
        .timeout(Duration::from_secs(120))
        // The server closes idle connections after 5 s; never reuse one that is about to be closed.
        .pool_idle_timeout(Duration::from_secs(4))
        .build()
        .map_err(|e| e.to_string())?;
    *net.client.lock().unwrap() = Some(client);
    Ok(url.origin().ascii_serialization())
}

#[derive(Deserialize)]
pub struct ApiRequest {
    id: u64,
    method: String,
    path: String,
    headers: Vec<(String, String)>,
    body: Option<String>,
}

#[derive(Serialize)]
struct ResponseHead {
    status: u16,
    headers: Vec<(String, String)>,
}

/// Answer layout: 4 bytes (big endian) header length, the header as JSON, then the body bytes.
#[tauri::command]
pub async fn api_request(net: State<'_, Net>, req: ApiRequest) -> Result<Response, String> {
    let url = api_url(&net, &req.path)?;
    let client = net.client.lock().unwrap().clone().ok_or("No server address is set.")?;
    let method = reqwest::Method::from_bytes(req.method.to_ascii_uppercase().as_bytes())
        .map_err(|_| "Bad method.".to_string())?;
    if !matches!(method.as_str(), "GET" | "POST" | "PUT" | "PATCH" | "DELETE") {
        return Err("Bad method.".into());
    }
    let mut builder = client.request(method, url);
    for (k, v) in &req.headers {
        if ALLOWED_HEADERS.contains(&k.to_ascii_lowercase().as_str()) && k.to_ascii_lowercase() != "content-length" {
            builder = builder.header(k, v);
        }
    }
    if let Some(body) = req.body {
        builder = builder.body(body);
    }
    let (cancel_tx, cancel_rx) = oneshot::channel();
    net.pending.lock().unwrap().insert(req.id, cancel_tx);
    let work = async {
        let resp = builder.send().await.map_err(|e| format!("network: {e}"))?;
        let head = ResponseHead {
            status: resp.status().as_u16(),
            headers: resp
                .headers()
                .iter()
                .filter_map(|(k, v)| v.to_str().ok().map(|v| (k.to_string(), v.to_string())))
                .collect(),
        };
        let body = resp.bytes().await.map_err(|e| format!("network: {e}"))?;
        Ok::<_, String>((head, body))
    };
    let result = tokio::select! {
        r = work => r,
        _ = cancel_rx => Err("cancelled".to_string()),
    };
    net.pending.lock().unwrap().remove(&req.id);
    let (head, body) = result?;
    let head = serde_json::to_vec(&head).map_err(|e| e.to_string())?;
    let mut out = Vec::with_capacity(4 + head.len() + body.len());
    out.extend_from_slice(&(head.len() as u32).to_be_bytes());
    out.extend_from_slice(&head);
    out.extend_from_slice(&body);
    Ok(Response::new(out))
}

#[tauri::command]
pub fn api_cancel(net: State<Net>, id: u64) {
    if let Some(tx) = net.pending.lock().unwrap().remove(&id) {
        let _ = tx.send(());
    }
}

#[tauri::command]
pub async fn ws_connect(net: State<'_, Net>, on_event: Channel<WsEvent>) -> Result<(), String> {
    let mut url = api_url(&net, "/api/v1/events")?;
    let scheme = if url.scheme() == "https" { "wss" } else { "ws" };
    url.set_scheme(scheme).map_err(|_| "Bad address.".to_string())?;
    let (tx, mut rx) = mpsc::unbounded_channel::<WsCommand>();
    if let Some(old) = net.ws.lock().unwrap().replace(tx) {
        let _ = old.send(WsCommand::Close);
    }
    tauri::async_runtime::spawn(async move {
        let connect = tokio::time::timeout(
            Duration::from_secs(10),
            tokio_tungstenite::connect_async(url.as_str()),
        )
        .await;
        let Ok(Ok((mut stream, _))) = connect else {
            let _ = on_event.send(WsEvent::Closed { code: 1006 });
            return;
        };
        let _ = on_event.send(WsEvent::Open);
        let mut code: u16 = 1006;
        loop {
            tokio::select! {
                msg = stream.next() => match msg {
                    Some(Ok(Message::Text(t))) => { let _ = on_event.send(WsEvent::Text { text: t.to_string() }); }
                    Some(Ok(Message::Close(frame))) => { code = frame.map(|f| u16::from(f.code)).unwrap_or(1005); break; }
                    Some(Ok(_)) => {}
                    Some(Err(_)) | None => break,
                },
                cmd = rx.recv() => match cmd {
                    Some(WsCommand::Send(text)) => { if stream.send(Message::text(text)).await.is_err() { break; } }
                    Some(WsCommand::Close) | None => { let _ = stream.close(None).await; code = 1000; break; }
                },
            }
        }
        let _ = on_event.send(WsEvent::Closed { code });
    });
    Ok(())
}

#[tauri::command]
pub fn ws_send(net: State<Net>, text: String) -> Result<(), String> {
    if text.len() > 4096 {
        return Err("Message too large.".into());
    }
    match net.ws.lock().unwrap().as_ref() {
        Some(tx) => tx.send(WsCommand::Send(text)).map_err(|_| "closed".to_string()),
        None => Err("closed".into()),
    }
}

#[tauri::command]
pub fn ws_close(net: State<Net>) {
    if let Some(tx) = net.ws.lock().unwrap().take() {
        let _ = tx.send(WsCommand::Close);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn origin_rules() {
        assert!(parse_origin("http://192.168.1.2:8080").is_ok());
        assert!(parse_origin("ftp://x").is_err());
        assert!(parse_origin("http://u:p@x").is_err());
        assert!(parse_origin("http://x/api").is_err());
    }

    #[test]
    fn path_rules() {
        let net = Net::default();
        *net.origin.lock().unwrap() = Some(parse_origin("http://nas:8080").unwrap());
        assert!(api_url(&net, "/api/v1/assets/1").is_ok());
        assert!(api_url(&net, "/other").is_err());
        assert!(api_url(&net, "/api/v1/../x").is_err());
        assert!(api_url(&net, "/api/v1//evil.com").is_err());
    }
}
