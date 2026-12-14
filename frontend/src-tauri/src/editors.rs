//! External free editors ("Edit in..."). This is the only place the app starts another program,
//! and it is deliberately narrow:
//!
//! * a program can only be started if it is in the user's editor list (found by `editors_detect`
//!   or added by the user as an `.exe` file) and is given exactly one argument, a file inside the
//!   app's own edit work folder;
//! * the work folder, the folder for edits waiting to be uploaded, the editor list and nothing
//!   else live in `%LOCALAPPDATA%\FamilyPhotos`, never in a temp folder and never on the NAS;
//! * photos go to the editor and back only through the configured photo server.
//!
//! There is no command that runs an arbitrary program, path or shell line.

use std::{
    fs,
    path::{Component, Path, PathBuf},
    process::{Command, Stdio},
    sync::Mutex,
    time::{Duration, SystemTime, UNIX_EPOCH},
};

use serde::{Deserialize, Serialize};
use tauri::State;

use crate::{
    net::{target, Net},
    saver::{data_dir, quiet, reg_exe},
};

/// The server refuses more than this (500 MiB for the whole request).
const MAX_UPLOAD: u64 = 500 * 1024 * 1024;
const APP_PATHS: &str = r"HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths";
const APP_PATHS_USER: &str = r"HKCU\SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths";
/// File types the server accepts as a new version. Other files an editor writes (a GIMP .xcf
/// project, for example) are left alone.
pub const IMAGE_EXTENSIONS: [&str; 8] = ["jpg", "jpeg", "png", "tif", "tiff", "webp", "bmp", "gif"];

/// How an editor is started. Fixed templates only; the web view cannot choose arguments.
#[derive(Serialize, Deserialize, Clone, Copy, PartialEq, Eq, Debug, Default)]
#[serde(rename_all = "lowercase")]
pub enum Launch {
    /// The program opens the file given as its only argument.
    #[default]
    File,
    /// The program is started alone (its window has no file argument); the person opens the file from the work folder.
    App,
    /// A local web tool: started with a fixed command line, then its page on 127.0.0.1 is opened.
    Web,
}

static REGISTRY_LOCK: Mutex<()> = Mutex::new(());

// ---- the editor list -----------------------------------------------------------------------

#[derive(Serialize, Deserialize, Clone, PartialEq, Debug)]
pub struct Editor {
    pub id: String,
    pub name: String,
    pub path: String,
    /// Found by the app (as opposed to added by the user).
    pub detected: bool,
    #[serde(default)]
    pub launch: Launch,
}

#[derive(Serialize, Deserialize, Default, Clone, PartialEq, Debug)]
pub struct Registry {
    pub editors: Vec<Editor>,
    pub default: Option<String>,
}

pub fn valid_tool_id(id: &str) -> bool {
    !id.is_empty() && id.len() <= 20 && id.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

fn valid_name(name: &str) -> bool {
    let n = name.trim();
    !n.is_empty() && n.chars().count() <= 60 && !n.chars().any(|c| c.is_control())
}

/// An `.exe` file that exists, given as an absolute path without `..`.
pub fn valid_exe_path(path: &str) -> Result<PathBuf, String> {
    let p = PathBuf::from(path.trim().trim_matches('"'));
    if !p.is_absolute() || p.components().any(|c| matches!(c, Component::ParentDir)) {
        return Err("Give the full path of the program.".into());
    }
    let is_exe = p.extension().map(|e| e.eq_ignore_ascii_case("exe")).unwrap_or(false);
    if !is_exe {
        return Err("The program must be an .exe file.".into());
    }
    if !p.is_file() {
        return Err("That file does not exist.".into());
    }
    Ok(p)
}

pub struct Known {
    pub id: &'static str,
    pub name: &'static str,
    /// Does this file name (lower case) belong to the program?
    pub matches: fn(&str) -> bool,
    pub launch: Launch,
}

const KNOWN: [Known; 10] = [
    Known { id: "gimp", name: "GIMP", matches: |f| (f == "gimp.exe") || (f.starts_with("gimp-") && f.ends_with(".exe") && !f.contains("console")), launch: Launch::File },
    // Krita with the AI Diffusion plugin is the same program.
    Known { id: "krita", name: "Krita", matches: |f| f == "krita.exe", launch: Launch::File },
    Known { id: "paint-net", name: "Paint.NET", matches: |f| f == "paintdotnet.exe", launch: Launch::File },
    Known { id: "darktable", name: "darktable", matches: |f| f == "darktable.exe", launch: Launch::File },
    Known { id: "rawtherapee", name: "RawTherapee", matches: |f| f == "rawtherapee.exe", launch: Launch::File },
    Known { id: "irfanview", name: "IrfanView", matches: |f| f == "i_view64.exe" || f == "i_view32.exe", launch: Launch::File },
    Known { id: "photoshop", name: "Photoshop", matches: |f| f == "photoshop.exe", launch: Launch::File },
    // AI tools that run on this PC. Upscayl and chaiNNer do not take a file on the command line.
    Known { id: "upscayl", name: "Upscayl", matches: |f| f == "upscayl.exe", launch: Launch::App },
    Known { id: "chainner", name: "chaiNNer", matches: |f| f == "chainner.exe", launch: Launch::App },
    Known { id: "iopaint", name: "IOPaint", matches: |f| f == "iopaint.exe", launch: Launch::Web },
];

fn identify(file_name: &str) -> Option<&'static Known> {
    let lower = file_name.to_ascii_lowercase();
    KNOWN.iter().find(|k| (k.matches)(&lower))
}

/// The key names under App Paths in the output of `reg query <App Paths>`.
pub fn parse_app_paths_listing(output: &str) -> Vec<String> {
    let mut names = Vec::new();
    for line in output.lines() {
        let line = line.trim();
        let lower = line.to_ascii_lowercase();
        if let Some(at) = lower.find(r"\app paths\") {
            let rest = &line[at + r"\app paths\".len()..];
            if !rest.is_empty() && !rest.contains('\\') {
                names.push(rest.to_string());
            }
        }
    }
    names
}

/// The default value in the output of `reg query <key> /ve`. The name of the value is written in
/// the language of Windows, so only the type is relied on.
pub fn parse_default_value(output: &str) -> Option<String> {
    for line in output.lines() {
        for kind in ["REG_EXPAND_SZ", "REG_SZ"] {
            if let Some(at) = line.find(kind) {
                let value = line[at + kind.len()..].trim().trim_matches('"').trim();
                if !value.is_empty() {
                    return Some(value.to_string());
                }
            }
        }
    }
    None
}

/// Replace `%NAME%` with the environment value; unknown names stay as they are.
pub fn expand_env(text: &str) -> String {
    let mut out = String::new();
    let mut rest = text;
    while let Some(start) = rest.find('%') {
        out.push_str(&rest[..start]);
        let after = &rest[start + 1..];
        match after.find('%') {
            Some(end) => {
                let name = &after[..end];
                match std::env::var(name) {
                    Ok(v) if !name.is_empty() => out.push_str(&v),
                    _ => {
                        out.push('%');
                        out.push_str(name);
                        out.push('%');
                    }
                }
                rest = &after[end + 1..];
            }
            None => {
                out.push('%');
                rest = after;
                break;
            }
        }
    }
    out.push_str(rest);
    out
}

fn reg_output(args: &[&str]) -> Option<String> {
    let out = quiet(Command::new(reg_exe())).args(args).stdin(Stdio::null()).output().ok()?;
    if !out.status.success() {
        return None;
    }
    Some(String::from_utf8_lossy(&out.stdout).into_owned())
}

fn from_app_paths(root: &str) -> Vec<(&'static Known, PathBuf)> {
    let mut found = Vec::new();
    let Some(listing) = reg_output(&["query", root]) else { return found };
    for name in parse_app_paths_listing(&listing) {
        let Some(known) = identify(&name) else { continue };
        let key = format!(r"{root}\{name}");
        let Some(value) = reg_output(&["query", &key, "/ve"]).and_then(|o| parse_default_value(&o)) else { continue };
        let path = PathBuf::from(expand_env(&value));
        if path.is_file() {
            found.push((known, path));
        }
    }
    found
}

/// Look for the known programs below `root`, at most `depth` folders down, only inside folders
/// whose name suggests one of them (so Program Files is not walked in full).
pub fn find_in_folders(root: &Path, depth: usize) -> Vec<(&'static Known, PathBuf)> {
    const HINTS: [&str; 10] = ["gimp", "krita", "paint", "darktable", "rawtherapee", "irfan", "adobe", "photoshop", "upscayl", "chainner"];
    let mut found = Vec::new();
    fn walk(dir: &Path, depth: usize, hinted: bool, found: &mut Vec<(&'static Known, PathBuf)>) {
        let Ok(entries) = fs::read_dir(dir) else { return };
        for entry in entries.flatten() {
            let path = entry.path();
            let name = entry.file_name().to_string_lossy().to_ascii_lowercase();
            if path.is_dir() {
                let hint = hinted || HINTS.iter().any(|h| name.contains(h));
                if depth > 0 && hint {
                    walk(&path, depth - 1, true, found);
                }
            } else if hinted {
                if let Some(k) = identify(&name) {
                    found.push((k, path));
                }
            }
        }
    }
    walk(root, depth, false, &mut found);
    found
}

fn standard_roots() -> Vec<PathBuf> {
    let mut roots = Vec::new();
    for var in ["ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"] {
        if let Some(v) = std::env::var_os(var) {
            roots.push(PathBuf::from(v));
        }
    }
    if let Some(v) = std::env::var_os("LOCALAPPDATA") {
        roots.push(PathBuf::from(v).join("Programs"));
    }
    roots.sort();
    roots.dedup();
    roots
}

/// One entry per program: App Paths first, then the usual folders. Of several versions the one
/// whose file name sorts last (the newest, as a rule) wins.
pub fn pick_detected(mut found: Vec<(&'static Known, PathBuf)>) -> Vec<Editor> {
    found.sort_by(|a, b| a.0.id.cmp(b.0.id).then_with(|| a.1.to_string_lossy().to_ascii_lowercase().cmp(&b.1.to_string_lossy().to_ascii_lowercase())));
    let mut out: Vec<Editor> = Vec::new();
    for (known, path) in found {
        let editor = Editor { id: known.id.into(), name: known.name.into(), path: path.to_string_lossy().into_owned(), detected: true, launch: known.launch };
        match out.iter_mut().find(|e| e.id == known.id) {
            Some(existing) => *existing = editor,
            None => out.push(editor),
        }
    }
    out
}

/// IOPaint installed with pip or pipx: `iopaint.exe` in a folder on PATH, in `~\.local\bin`, or in
/// a Python `Scripts` folder.
pub fn find_pip_tools(dirs: &[PathBuf]) -> Vec<(&'static Known, PathBuf)> {
    let mut found = Vec::new();
    for dir in dirs {
        let Ok(entries) = fs::read_dir(dir) else { continue };
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().to_ascii_lowercase();
            if name == "iopaint.exe" {
                if let Some(k) = identify(&name) {
                    found.push((k, entry.path()));
                }
            }
        }
    }
    found
}

fn pip_dirs() -> Vec<PathBuf> {
    let mut dirs: Vec<PathBuf> = std::env::var_os("PATH").map(|p| std::env::split_paths(&p).collect()).unwrap_or_default();
    if let Some(home) = std::env::var_os("USERPROFILE") {
        dirs.push(PathBuf::from(home).join(".local").join("bin"));
    }
    for (var, sub) in [("APPDATA", "Python"), ("LOCALAPPDATA", r"Programs\Python")] {
        if let Some(base) = std::env::var_os(var) {
            if let Ok(entries) = fs::read_dir(PathBuf::from(base).join(sub)) {
                for e in entries.flatten() {
                    dirs.push(e.path().join("Scripts"));
                }
            }
        }
    }
    dirs
}

fn detect_all() -> Vec<Editor> {
    let mut found = from_app_paths(APP_PATHS);
    found.extend(from_app_paths(APP_PATHS_USER));
    for root in standard_roots() {
        found.extend(find_in_folders(&root, 3));
    }
    found.extend(find_pip_tools(&pip_dirs()));
    pick_detected(found)
}

/// Fresh detection results replace the older ones; editors the user added stay. A user's own
/// entry with the same id wins over a detected one.
pub fn merge_detected(mut reg: Registry, detected: Vec<Editor>) -> Registry {
    reg.editors.retain(|e| !e.detected);
    for d in detected {
        if !reg.editors.iter().any(|e| e.id == d.id) {
            reg.editors.push(d);
        }
    }
    if let Some(d) = &reg.default {
        if !reg.editors.iter().any(|e| &e.id == d) {
            reg.default = None;
        }
    }
    reg
}

fn registry_path() -> Result<PathBuf, String> {
    Ok(data_dir()?.join("editors.json"))
}

fn load_registry() -> Registry {
    let Ok(path) = registry_path() else { return Registry::default() };
    let Ok(text) = fs::read_to_string(path) else { return Registry::default() };
    let mut reg: Registry = serde_json::from_str(&text).unwrap_or_default();
    // A hand-edited file must not smuggle in anything the commands would refuse.
    reg.editors.retain(|e| valid_tool_id(&e.id) && valid_name(&e.name));
    reg
}

fn save_registry(reg: &Registry) -> Result<(), String> {
    let path = registry_path()?;
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    }
    let text = serde_json::to_string_pretty(reg).map_err(|e| e.to_string())?;
    fs::write(path, text).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn editors_list() -> Registry {
    let _g = REGISTRY_LOCK.lock().unwrap();
    load_registry()
}

#[tauri::command]
pub async fn editors_detect() -> Result<Registry, String> {
    // Registry queries start programs and take a moment, so keep them off the main thread.
    let detected = tauri::async_runtime::spawn_blocking(detect_all).await.map_err(|e| e.to_string())?;
    let _g = REGISTRY_LOCK.lock().unwrap();
    let reg = merge_detected(load_registry(), detected);
    save_registry(&reg)?;
    Ok(reg)
}

#[tauri::command]
pub fn editors_add(id: String, name: String, path: String, launch: Option<Launch>) -> Result<Registry, String> {
    if !valid_tool_id(&id) {
        return Err("The short name may use only a-z, 0-9 and -, up to 20 characters.".into());
    }
    if !valid_name(&name) {
        return Err("Give the editor a name.".into());
    }
    let exe = valid_exe_path(&path)?;
    let _g = REGISTRY_LOCK.lock().unwrap();
    let mut reg = load_registry();
    let entry = Editor { id: id.clone(), name: name.trim().to_string(), path: exe.to_string_lossy().into_owned(), detected: false, launch: launch.unwrap_or_default() };
    match reg.editors.iter_mut().find(|e| e.id == id) {
        Some(existing) => *existing = entry,
        None => reg.editors.push(entry),
    }
    save_registry(&reg)?;
    Ok(reg)
}

#[tauri::command]
pub fn editors_remove(id: String) -> Result<Registry, String> {
    let _g = REGISTRY_LOCK.lock().unwrap();
    let mut reg = load_registry();
    reg.editors.retain(|e| e.id != id);
    if reg.default.as_deref() == Some(id.as_str()) {
        reg.default = None;
    }
    save_registry(&reg)?;
    Ok(reg)
}

#[tauri::command]
pub fn editors_set_default(id: Option<String>) -> Result<Registry, String> {
    let _g = REGISTRY_LOCK.lock().unwrap();
    let mut reg = load_registry();
    if let Some(id) = &id {
        if !reg.editors.iter().any(|e| &e.id == id) {
            return Err("That editor is not in the list.".into());
        }
    }
    reg.default = id;
    save_registry(&reg)?;
    Ok(reg)
}

// ---- folders and paths ----------------------------------------------------------------------

fn work_root() -> Result<PathBuf, String> {
    let p = data_dir()?.join("edit-work");
    fs::create_dir_all(&p).map_err(|e| e.to_string())?;
    Ok(p)
}

fn pending_root() -> Result<PathBuf, String> {
    let p = data_dir()?.join("edit-pending");
    fs::create_dir_all(&p).map_err(|e| e.to_string())?;
    Ok(p)
}

/// `path` as an absolute path strictly below `base`, with links resolved. Anything else (a
/// relative path, `..`, another drive, a link pointing out, the folder itself) is refused.
pub fn inside(base: &Path, path: &Path) -> Result<PathBuf, String> {
    const NO: &str = "That file is not in the edit work folder.";
    if !path.is_absolute() || path.components().any(|c| matches!(c, Component::ParentDir)) {
        return Err(NO.into());
    }
    let base = fs::canonicalize(base).map_err(|e| e.to_string())?;
    let resolved = match fs::canonicalize(path) {
        Ok(p) => p,
        // A file that is not there yet: resolve its folder.
        Err(_) => {
            let parent = path.parent().ok_or(NO)?;
            let name = path.file_name().ok_or(NO)?;
            fs::canonicalize(parent).map_err(|_| NO.to_string())?.join(name)
        }
    };
    if resolved != base && resolved.starts_with(&base) { Ok(resolved) } else { Err(NO.into()) }
}

/// The form programs expect: without the `\\?\` prefix that canonical paths carry on Windows.
pub fn plain(path: &Path) -> String {
    let s = path.to_string_lossy();
    match s.strip_prefix(r"\\?\") {
        Some(rest) if rest.chars().nth(1) == Some(':') => rest.to_string(),
        _ => s.into_owned(),
    }
}

/// A file name that is safe on Windows: no folders, no forbidden characters or device names.
pub fn safe_file_name(name: &str) -> String {
    let last = name.rsplit(['/', '\\']).next().unwrap_or("");
    let mut cleaned: String = last
        .chars()
        .map(|c| if c.is_control() || matches!(c, '<' | '>' | ':' | '"' | '/' | '\\' | '|' | '?' | '*') { '_' } else { c })
        .collect();
    cleaned = cleaned.trim().trim_end_matches('.').trim().to_string();
    if cleaned.is_empty() {
        return "photo.jpg".into();
    }
    let stem = cleaned.split('.').next().unwrap_or("").to_ascii_uppercase();
    let reserved = matches!(stem.as_str(), "CON" | "PRN" | "AUX" | "NUL")
        || ((stem.starts_with("COM") || stem.starts_with("LPT")) && stem.len() == 4 && stem.as_bytes()[3].is_ascii_digit());
    if reserved {
        cleaned = format!("_{cleaned}");
    }
    if cleaned.chars().count() > 120 {
        let (stem, ext) = match cleaned.rfind('.') {
            Some(i) if cleaned.len() - i <= 8 => (cleaned[..i].to_string(), cleaned[i..].to_string()),
            _ => (cleaned.clone(), String::new()),
        };
        let keep = 120usize.saturating_sub(ext.chars().count());
        cleaned = format!("{}{}", stem.chars().take(keep).collect::<String>(), ext);
    }
    cleaned
}

fn is_image(path: &Path) -> bool {
    path.extension().map(|e| IMAGE_EXTENSIONS.iter().any(|x| e.eq_ignore_ascii_case(x))).unwrap_or(false)
}

fn asset_dir(asset_id: i64) -> Result<PathBuf, String> {
    if asset_id <= 0 {
        return Err("Bad photo number.".into());
    }
    Ok(work_root()?.join(asset_id.to_string()))
}

// ---- the commands that work on files ---------------------------------------------------------

#[derive(Serialize)]
pub struct WorkFile {
    pub path: String,
    pub name: String,
    /// The file was already in the work folder (an earlier edit session), so it was not fetched again.
    pub reused: bool,
}

/// Parse an error answer from the photo server into `http <status> <code>` for the web view.
fn http_error(status: u16, body: &str) -> String {
    let code = serde_json::from_str::<serde_json::Value>(body)
        .ok()
        .and_then(|v| v.get("code").and_then(|c| c.as_str()).map(str::to_string))
        .unwrap_or_default();
    format!("http {status} {code}")
}

/// Fetch the file's own bytes (not a preview) into `<work>/<photo number>/<name>`.
#[tauri::command]
pub async fn edit_prepare(net: State<'_, Net>, asset_id: i64, file_name: String, token: String) -> Result<WorkFile, String> {
    let dir = asset_dir(asset_id)?;
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let name = safe_file_name(&file_name);
    let dest = dir.join(&name);
    let dest = inside(&work_root()?, &dest)?;
    if dest.is_file() {
        return Ok(WorkFile { path: plain(&dest), name, reused: true });
    }
    let (url, client) = target(&net, &format!("/api/v1/assets/{asset_id}/image?variant=original"))?;
    let resp = client
        .get(url)
        .header("authorization", format!("Bearer {token}"))
        .timeout(Duration::from_secs(600))
        .send()
        .await
        .map_err(|e| format!("network: {e}"))?;
    let status = resp.status().as_u16();
    if status != 200 {
        let body = resp.text().await.unwrap_or_default();
        return Err(http_error(status, &body));
    }
    let bytes = resp.bytes().await.map_err(|e| format!("network: {e}"))?;
    let part = dest.with_file_name(format!("{name}.part"));
    fs::write(&part, &bytes).map_err(|e| e.to_string())?;
    fs::rename(&part, &dest).map_err(|e| e.to_string())?;
    Ok(WorkFile { path: plain(&dest), name, reused: false })
}

#[derive(Serialize)]
pub struct Launched {
    pub style: Launch,
    /// The photo's work folder, where the file to open is and where results are looked for.
    pub folder: String,
    /// For a local web tool: its page, always on 127.0.0.1.
    pub url: Option<String>,
}

/// Web tools started by the app, by work folder, so they can be stopped again.
static SERVERS: Mutex<Vec<(String, std::process::Child)>> = Mutex::new(Vec::new());

/// Stop the local web tools this app started (when a session ends and when the app quits).
pub fn stop_servers() {
    for (_, mut child) in SERVERS.lock().unwrap().drain(..) {
        let _ = child.kill();
        let _ = child.wait();
    }
}

fn stop_servers_in(folder: &str) {
    let mut all = SERVERS.lock().unwrap();
    let mut keep = Vec::new();
    for (key, mut child) in all.drain(..) {
        if key == folder {
            let _ = child.kill();
            let _ = child.wait();
        } else {
            keep.push((key, child));
        }
    }
    *all = keep;
}

/// A free port on the loopback interface only.
fn free_port() -> Result<u16, String> {
    let listener = std::net::TcpListener::bind(("127.0.0.1", 0)).map_err(|e| e.to_string())?;
    listener.local_addr().map(|a| a.port()).map_err(|e| e.to_string())
}

/// The command line for a local web tool. A fixed template: the model, the loopback address, a
/// port and the one file; results go to the photo's work folder, which is watched.
pub fn web_tool_args(port: u16, file: &str, folder: &str) -> Vec<String> {
    vec![
        "start".into(),
        "--model=lama".into(),
        "--host=127.0.0.1".into(),
        format!("--port={port}"),
        format!("--input={file}"),
        format!("--output-dir={folder}"),
    ]
}

/// `http://127.0.0.1:<port>`: the only kind of address the app ever opens for a tool.
pub fn local_url(port: u16) -> String {
    format!("http://127.0.0.1:{port}")
}

/// Start the editor. Which arguments it gets depends on its launch style and are fixed here:
/// the file alone, nothing, or the local web tool's template. The file must be in the work folder.
#[tauri::command]
pub async fn edit_launch(editor_id: String, path: String) -> Result<Launched, String> {
    let file = inside(&work_root()?, Path::new(&path))?;
    if !file.is_file() {
        return Err("That file does not exist.".into());
    }
    let folder = file.parent().ok_or("Bad file.")?.to_path_buf();
    let reg = {
        let _g = REGISTRY_LOCK.lock().unwrap();
        load_registry()
    };
    let editor = reg.editors.iter().find(|e| e.id == editor_id).ok_or("That editor is not in the list.")?;
    let exe = valid_exe_path(&editor.path).map_err(|_| "The editor program was not found. Check Settings, Editors.".to_string())?;
    let mut cmd = quiet(Command::new(&exe));
    let mut url = None;
    match editor.launch {
        Launch::File => {
            cmd.arg(plain(&file));
        }
        Launch::App => {}
        Launch::Web => {
            let port = free_port()?;
            cmd.args(web_tool_args(port, &plain(&file), &plain(&folder)));
            url = Some(local_url(port));
        }
    }
    cmd.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    let child = cmd.spawn().map_err(|e| format!("The editor could not be started: {e}"))?;
    if let Some(u) = &url {
        stop_servers_in(&plain(&folder));
        SERVERS.lock().unwrap().push((plain(&folder), child));
        // The tool needs a moment to listen; the page is opened once it does (at most about 20 s).
        let port: u16 = u.rsplit(':').next().and_then(|p| p.parse().ok()).unwrap_or(0);
        let ready = tauri::async_runtime::spawn_blocking(move || {
            for _ in 0..80 {
                if std::net::TcpStream::connect_timeout(&std::net::SocketAddr::from(([127, 0, 0, 1], port)), Duration::from_millis(200)).is_ok() {
                    return true;
                }
                std::thread::sleep(Duration::from_millis(250));
            }
            false
        })
        .await
        .unwrap_or(false);
        if !ready {
            stop_servers_in(&plain(&folder));
            return Err("The editing tool did not start. Check that it is installed correctly.".into());
        }
        open_in_browser(u)?;
    }
    Ok(Launched { style: editor.launch, folder: plain(&folder), url })
}

/// Open a loopback address in the system browser. Anything else is refused.
fn open_in_browser(url: &str) -> Result<(), String> {
    let ok = url.strip_prefix("http://127.0.0.1:").map(|p| !p.is_empty() && p.bytes().all(|b| b.is_ascii_digit())).unwrap_or(false);
    if !ok {
        return Err("Only local addresses can be opened.".into());
    }
    quiet(Command::new("rundll32.exe")).args(["url.dll,FileProtocolHandler", url]).spawn().map(|_| ()).map_err(|e| e.to_string())
}

/// Open the photo's work folder in the file manager (for tools that must be given the file by hand).
#[tauri::command]
pub fn edit_open_folder(asset_id: i64) -> Result<(), String> {
    let dir = asset_dir(asset_id)?;
    let dir = inside(&work_root()?, &dir)?;
    if !dir.is_dir() {
        return Err("The work folder does not exist.".into());
    }
    Command::new("explorer.exe").arg(plain(&dir)).spawn().map(|_| ()).map_err(|e| e.to_string())
}

#[derive(Serialize, Debug, PartialEq)]
pub struct FileInfo {
    pub path: String,
    pub name: String,
    pub size: u64,
    pub modified_ms: u64,
}

/// Image files currently in the photo's work folder (the web view polls this to see edits).
#[tauri::command]
pub fn edit_scan(asset_id: i64) -> Result<Vec<FileInfo>, String> {
    let dir = asset_dir(asset_id)?;
    let mut out = Vec::new();
    let Ok(entries) = fs::read_dir(&dir) else { return Ok(out) };
    for entry in entries.flatten() {
        let path = entry.path();
        let Ok(meta) = entry.metadata() else { continue };
        if !meta.is_file() || !is_image(&path) {
            continue;
        }
        let modified_ms = meta.modified().ok().and_then(|m| m.duration_since(UNIX_EPOCH).ok()).map(|d| d.as_millis() as u64).unwrap_or(0);
        out.push(FileInfo { path: plain(&path), name: entry.file_name().to_string_lossy().into_owned(), size: meta.len(), modified_ms });
    }
    out.sort_by(|a, b| a.name.cmp(&b.name));
    Ok(out)
}

fn content_type(path: &Path) -> &'static str {
    match path.extension().and_then(|e| e.to_str()).map(|e| e.to_ascii_lowercase()).as_deref() {
        Some("jpg") | Some("jpeg") => "image/jpeg",
        Some("png") => "image/png",
        Some("tif") | Some("tiff") => "image/tiff",
        Some("webp") => "image/webp",
        Some("bmp") => "image/bmp",
        Some("gif") => "image/gif",
        _ => "application/octet-stream",
    }
}

/// Build a multipart/form-data body by hand (small, and avoids another dependency).
pub fn multipart_body(boundary: &str, file_name: &str, content_type: &str, data: &[u8], tool: &str, kind: &str) -> Vec<u8> {
    let quoted = file_name.replace(['"', '\r', '\n'], "_");
    let mut body = Vec::with_capacity(data.len() + 512);
    let mut text = |s: String| body.extend_from_slice(s.as_bytes());
    text(format!("--{boundary}\r\nContent-Disposition: form-data; name=\"tool\"\r\n\r\n{tool}\r\n"));
    text(format!("--{boundary}\r\nContent-Disposition: form-data; name=\"kind\"\r\n\r\n{kind}\r\n"));
    text(format!("--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{quoted}\"\r\nContent-Type: {content_type}\r\n\r\n"));
    body.extend_from_slice(data);
    body.extend_from_slice(format!("\r\n--{boundary}--\r\n").as_bytes());
    body
}

#[derive(Serialize)]
pub struct UploadResult {
    pub status: u16,
    pub body: String,
}

fn allowed_file(path: &str) -> Result<PathBuf, String> {
    let p = Path::new(path);
    inside(&work_root()?, p).or_else(|_| inside(&pending_root()?, p)).map_err(|_| "That file is not in the edit work folder.".to_string())
}

/// Send an edited file to `POST /assets/{id}/derived` as a new version. The server decides the
/// name and links it to the original; nothing is overwritten.
#[tauri::command]
pub async fn edit_upload(net: State<'_, Net>, asset_id: i64, path: String, tool: String, token: String) -> Result<UploadResult, String> {
    if asset_id <= 0 || !valid_tool_id(&tool) {
        return Err("Bad request.".into());
    }
    let file = allowed_file(&path)?;
    if !is_image(&file) {
        return Err("Only image files can be saved as a version.".into());
    }
    let size = fs::metadata(&file).map_err(|e| e.to_string())?.len();
    if size + 4096 > MAX_UPLOAD {
        return Err("http 413 payload_too_large".into());
    }
    let data = fs::read(&file).map_err(|e| e.to_string())?;
    let name = file.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_else(|| "photo.jpg".into());
    let nanos = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_nanos()).unwrap_or(0);
    let boundary = format!("----familyphotos{nanos:x}");
    let body = multipart_body(&boundary, &name, content_type(&file), &data, &tool, "external_edit");
    let (url, client) = target(&net, &format!("/api/v1/assets/{asset_id}/derived"))?;
    let resp = client
        .post(url)
        .header("authorization", format!("Bearer {token}"))
        .header("content-type", format!("multipart/form-data; boundary={boundary}"))
        .timeout(Duration::from_secs(900))
        .body(body)
        .send()
        .await
        .map_err(|e| format!("network: {e}"))?;
    let status = resp.status().as_u16();
    let body = resp.text().await.map_err(|e| format!("network: {e}"))?;
    Ok(UploadResult { status, body })
}

/// Move an edited file out of the work folder into the folder of edits waiting to be uploaded.
#[tauri::command]
pub fn edit_stash(asset_id: i64, path: String) -> Result<String, String> {
    if asset_id <= 0 {
        return Err("Bad photo number.".into());
    }
    let file = inside(&work_root()?, Path::new(&path))?;
    let stamp = SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_millis()).unwrap_or(0);
    let dir = pending_root()?.join(format!("{asset_id}-{stamp}"));
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    let dest = dir.join(file.file_name().ok_or("Bad file.")?);
    if fs::rename(&file, &dest).is_err() {
        fs::copy(&file, &dest).map_err(|e| e.to_string())?;
        fs::remove_file(&file).map_err(|e| e.to_string())?;
    }
    Ok(plain(&inside(&pending_root()?, &dest)?))
}

/// Delete one file from the work folder or the pending folder, and its folder if that is now empty.
#[tauri::command]
pub fn edit_discard(path: String) -> Result<(), String> {
    let file = allowed_file(&path)?;
    if file.is_file() {
        fs::remove_file(&file).map_err(|e| e.to_string())?;
    }
    if let Some(dir) = file.parent() {
        // Only succeeds when empty.
        let _ = fs::remove_dir(dir);
    }
    Ok(())
}

/// Delete everything in one photo's work folder (the edit session is over).
#[tauri::command]
pub fn edit_end(asset_id: i64) -> Result<(), String> {
    let dir = asset_dir(asset_id)?;
    if dir.is_dir() {
        let checked = inside(&work_root()?, &dir)?;
        stop_servers_in(&plain(&checked));
        fs::remove_dir_all(checked).map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[derive(Serialize)]
pub struct WorkInfo {
    pub folder: String,
    pub files: u64,
    pub bytes: u64,
}

fn count_files(dir: &Path, files: &mut u64, bytes: &mut u64) {
    let Ok(entries) = fs::read_dir(dir) else { return };
    for entry in entries.flatten() {
        let Ok(meta) = entry.metadata() else { continue };
        if meta.is_dir() {
            count_files(&entry.path(), files, bytes);
        } else {
            *files += 1;
            *bytes += meta.len();
        }
    }
}

#[tauri::command]
pub fn edit_work_info() -> Result<WorkInfo, String> {
    let root = work_root()?;
    let (mut files, mut bytes) = (0, 0);
    count_files(&root, &mut files, &mut bytes);
    Ok(WorkInfo { folder: plain(&root), files, bytes })
}

/// Empty the work folder. Edits waiting to be uploaded are kept: they are in another folder.
#[tauri::command]
pub fn edit_clear_work() -> Result<(), String> {
    stop_servers();
    let root = work_root()?;
    for entry in fs::read_dir(&root).map_err(|e| e.to_string())?.flatten() {
        let path = entry.path();
        let r = if path.is_dir() { fs::remove_dir_all(&path) } else { fs::remove_file(&path) };
        r.map_err(|e| e.to_string())?;
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU32, Ordering};

    static N: AtomicU32 = AtomicU32::new(0);

    /// A fresh empty folder under the system temp folder, for tests only.
    fn scratch() -> PathBuf {
        let p = std::env::temp_dir().join(format!("fp-editors-test-{}-{}", std::process::id(), N.fetch_add(1, Ordering::SeqCst)));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        p
    }

    #[test]
    fn tool_ids_follow_the_server_pattern() {
        for ok in ["gimp", "paint-net", "a", "x1-2", "abcdefghijklmnopqrst"] {
            assert!(valid_tool_id(ok), "{ok}");
        }
        for bad in ["", "GIMP", "has space", "under_score", "abcdefghijklmnopqrstu", "..", "a/b", "é"] {
            assert!(!valid_tool_id(bad), "{bad}");
        }
    }

    #[test]
    fn lists_app_paths_keys() {
        let out = "\r\nHKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\r\n\r\nHKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\gimp-2.10.exe\r\nHKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\chrome.exe\r\nHKEY_LOCAL_MACHINE\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\App Paths\\x.exe\\sub\r\n";
        assert_eq!(parse_app_paths_listing(out), vec!["gimp-2.10.exe", "chrome.exe"]);
    }

    #[test]
    fn reads_the_default_value_in_any_language() {
        let en = "\r\nHKEY_LOCAL_MACHINE\\...\\gimp-2.10.exe\r\n    (Default)    REG_SZ    C:\\Program Files\\GIMP 2\\bin\\gimp-2.10.exe\r\n";
        assert_eq!(parse_default_value(en).as_deref(), Some(r"C:\Program Files\GIMP 2\bin\gimp-2.10.exe"));
        let he = "    (ברירת מחדל)    REG_SZ    \"C:\\Program Files\\Krita (x64)\\bin\\krita.exe\"\r\n";
        assert_eq!(parse_default_value(he).as_deref(), Some(r"C:\Program Files\Krita (x64)\bin\krita.exe"));
        let expand = "    <NO NAME>    REG_EXPAND_SZ    %ProgramFiles%\\x\\y.exe\r\n";
        assert_eq!(parse_default_value(expand).as_deref(), Some(r"%ProgramFiles%\x\y.exe"));
        assert_eq!(parse_default_value("nothing here"), None);
        assert_eq!(parse_default_value("    (Default)    REG_SZ    \r\n"), None);
    }

    #[test]
    fn expands_known_variables_only() {
        std::env::set_var("FP_TEST_DIR", r"C:\Apps");
        assert_eq!(expand_env(r"%FP_TEST_DIR%\a.exe"), r"C:\Apps\a.exe");
        assert_eq!(expand_env(r"%NO_SUCH_VAR_FP%\a.exe"), r"%NO_SUCH_VAR_FP%\a.exe");
        assert_eq!(expand_env("100% sure"), "100% sure");
    }

    #[test]
    fn recognises_the_known_programs() {
        assert_eq!(identify("gimp-2.10.exe").map(|k| k.id), Some("gimp"));
        assert_eq!(identify("GIMP-3.0.EXE").map(|k| k.id), Some("gimp"));
        assert_eq!(identify("gimp-console-2.10.exe").map(|k| k.id), None);
        assert_eq!(identify("krita.exe").map(|k| k.id), Some("krita"));
        assert_eq!(identify("PaintDotNet.exe").map(|k| k.id), Some("paint-net"));
        assert_eq!(identify("i_view64.exe").map(|k| k.id), Some("irfanview"));
        assert_eq!(identify("Photoshop.exe").map(|k| k.id), Some("photoshop"));
        assert_eq!(identify("notepad.exe").map(|k| k.id), None);
        assert_eq!(identify("krita.exe.bak").map(|k| k.id), None);
    }

    #[test]
    fn finds_programs_in_hinted_folders_only() {
        let root = scratch();
        let gimp = root.join("GIMP 2").join("bin");
        fs::create_dir_all(&gimp).unwrap();
        fs::write(gimp.join("gimp-2.10.exe"), b"x").unwrap();
        fs::write(gimp.join("gimp-console-2.10.exe"), b"x").unwrap();
        let other = root.join("Something").join("bin");
        fs::create_dir_all(&other).unwrap();
        fs::write(other.join("krita.exe"), b"x").unwrap();
        let found = pick_detected(find_in_folders(&root, 3));
        assert_eq!(found.len(), 1);
        assert_eq!(found[0].id, "gimp");
        assert!(found[0].path.ends_with("gimp-2.10.exe"));
        assert!(found[0].detected);
        let _ = fs::remove_dir_all(root);
    }

    #[test]
    fn newest_version_of_one_program_wins() {
        let found = vec![
            (identify("gimp-2.10.exe").unwrap(), PathBuf::from(r"C:\a\gimp-2.10.exe")),
            (identify("gimp-3.0.exe").unwrap(), PathBuf::from(r"C:\b\gimp-3.0.exe")),
        ];
        let out = pick_detected(found);
        assert_eq!(out.len(), 1);
        assert_eq!(out[0].path, r"C:\b\gimp-3.0.exe");
    }

    #[test]
    fn detection_keeps_the_users_own_editors_and_drops_stale_ones() {
        let mine = Editor { id: "gimp".into(), name: "My GIMP".into(), path: r"C:\mine\gimp.exe".into(), detected: false, launch: Launch::File };
        let stale = Editor { id: "krita".into(), name: "Krita".into(), path: r"C:\old\krita.exe".into(), detected: true, launch: Launch::File };
        let reg = Registry { editors: vec![mine.clone(), stale], default: Some("krita".into()) };
        let fresh = vec![
            Editor { id: "gimp".into(), name: "GIMP".into(), path: r"C:\g\gimp.exe".into(), detected: true, launch: Launch::File },
            Editor { id: "darktable".into(), name: "darktable".into(), path: r"C:\d\darktable.exe".into(), detected: true, launch: Launch::File },
        ];
        let merged = merge_detected(reg, fresh);
        assert_eq!(merged.editors.iter().map(|e| e.id.as_str()).collect::<Vec<_>>(), vec!["gimp", "darktable"]);
        assert_eq!(merged.editors[0], mine);
        assert_eq!(merged.default, None);
    }

    #[test]
    fn exe_paths_must_be_absolute_existing_exe_files() {
        let dir = scratch();
        let exe = dir.join("tool.exe");
        fs::write(&exe, b"x").unwrap();
        fs::write(dir.join("notes.txt"), b"x").unwrap();
        assert!(valid_exe_path(exe.to_str().unwrap()).is_ok());
        assert!(valid_exe_path(&format!("\"{}\"", exe.display())).is_ok());
        assert!(valid_exe_path("tool.exe").is_err());
        assert!(valid_exe_path(dir.join("notes.txt").to_str().unwrap()).is_err());
        assert!(valid_exe_path(dir.join("missing.exe").to_str().unwrap()).is_err());
        assert!(valid_exe_path(&format!("{}\\..\\tool.exe", dir.display())).is_err());
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn only_files_below_the_work_folder_are_accepted() {
        let base = scratch();
        let outside = scratch();
        let sub = base.join("12");
        fs::create_dir_all(&sub).unwrap();
        let file = sub.join("a.jpg");
        fs::write(&file, b"x").unwrap();
        fs::write(outside.join("secret.jpg"), b"x").unwrap();

        assert!(inside(&base, &file).is_ok());
        // Not there yet (an export about to be written) is fine inside the folder.
        assert!(inside(&base, &sub.join("new.png")).is_ok());
        // Outside, relative, `..`, the folder itself, and a missing folder are refused.
        assert!(inside(&base, &outside.join("secret.jpg")).is_err());
        assert!(inside(&base, Path::new("a.jpg")).is_err());
        assert!(inside(&base, Path::new("12\\a.jpg")).is_err());
        let tricky = format!("{}\\12\\..\\..\\{}\\secret.jpg", base.display(), outside.file_name().unwrap().to_string_lossy());
        assert!(inside(&base, Path::new(&tricky)).is_err());
        assert!(inside(&base, &base.join("..").join("x.jpg")).is_err());
        assert!(inside(&base, &base).is_err());
        assert!(inside(&base, &base.join("nodir").join("a.jpg")).is_err());
        // A sibling whose name starts with the same text is not inside.
        let sibling = PathBuf::from(format!("{}-evil", base.display()));
        fs::create_dir_all(&sibling).unwrap();
        fs::write(sibling.join("a.jpg"), b"x").unwrap();
        assert!(inside(&base, &sibling.join("a.jpg")).is_err());
        for d in [base, outside, sibling] {
            let _ = fs::remove_dir_all(d);
        }
    }

    #[test]
    fn file_names_are_made_safe() {
        assert_eq!(safe_file_name("IMG_001.jpg"), "IMG_001.jpg");
        assert_eq!(safe_file_name("../../evil.jpg"), "evil.jpg");
        assert_eq!(safe_file_name(r"C:\x\y\a.png"), "a.png");
        assert_eq!(safe_file_name("a:b*c?.jpg"), "a_b_c_.jpg");
        assert_eq!(safe_file_name("חג שמח 2019.jpg"), "חג שמח 2019.jpg");
        assert_eq!(safe_file_name("CON.jpg"), "_CON.jpg");
        assert_eq!(safe_file_name("com1"), "_com1");
        assert_eq!(safe_file_name("COM10.jpg"), "COM10.jpg");
        assert_eq!(safe_file_name("name. "), "name");
        assert_eq!(safe_file_name(""), "photo.jpg");
        assert_eq!(safe_file_name("..."), "photo.jpg");
        let long = format!("{}.jpg", "x".repeat(300));
        let cut = safe_file_name(&long);
        assert_eq!(cut.chars().count(), 120);
        assert!(cut.ends_with(".jpg"));
    }

    #[test]
    fn ai_tools_are_known_with_their_launch_style() {
        assert_eq!(identify("Upscayl.exe").map(|k| (k.id, k.launch)), Some(("upscayl", Launch::App)));
        assert_eq!(identify("chaiNNer.exe").map(|k| (k.id, k.launch)), Some(("chainner", Launch::App)));
        assert_eq!(identify("iopaint.exe").map(|k| (k.id, k.launch)), Some(("iopaint", Launch::Web)));
        assert_eq!(identify("krita.exe").map(|k| k.launch), Some(Launch::File));
    }

    #[test]
    fn finds_iopaint_from_pip_in_listed_folders() {
        let dir = scratch();
        fs::write(dir.join("IOPaint.exe"), b"x").unwrap();
        fs::write(dir.join("pip.exe"), b"x").unwrap();
        let found = pick_detected(find_pip_tools(&[dir.clone(), dir.join("missing")]));
        assert_eq!(found.len(), 1);
        assert_eq!((found[0].id.as_str(), found[0].launch), ("iopaint", Launch::Web));
        let _ = fs::remove_dir_all(dir);
    }

    #[test]
    fn web_tools_get_a_fixed_loopback_command_line() {
        let args = web_tool_args(8090, r"C:\w\1\a.jpg", r"C:\w\1");
        assert_eq!(args[0], "start");
        assert!(args.contains(&"--host=127.0.0.1".to_string()));
        assert!(args.contains(&"--port=8090".to_string()));
        assert!(args.contains(&r"--input=C:\w\1\a.jpg".to_string()));
        assert_eq!(args.len(), 6);
        assert_eq!(local_url(8090), "http://127.0.0.1:8090");
    }

    #[test]
    fn only_loopback_addresses_are_opened() {
        assert!(open_in_browser("https://example.com").is_err());
        assert!(open_in_browser("http://127.0.0.1.evil.com:80").is_err());
        assert!(open_in_browser("http://localhost:80").is_err());
        assert!(open_in_browser("http://127.0.0.1:").is_err());
    }

    #[test]
    fn only_image_files_count_as_edits() {
        assert!(is_image(Path::new("a.JPG")));
        assert!(is_image(Path::new("a.tiff")));
        assert!(!is_image(Path::new("a.xcf")));
        assert!(!is_image(Path::new("a.jpg.part")));
        assert!(!is_image(Path::new("noext")));
    }

    #[test]
    fn upload_body_has_the_three_fields_and_the_bytes_untouched() {
        let data = [0u8, 255, 13, 10, 45, 45, 1];
        let body = multipart_body("BOUND", "חג \"x\".jpg", "image/jpeg", &data, "gimp", "external_edit");
        let text = String::from_utf8_lossy(&body);
        assert!(text.starts_with("--BOUND\r\n"));
        assert!(text.contains("name=\"tool\"\r\n\r\ngimp\r\n"));
        assert!(text.contains("name=\"kind\"\r\n\r\nexternal_edit\r\n"));
        assert!(text.contains("name=\"file\"; filename=\"חג _x_.jpg\""));
        assert!(text.ends_with("\r\n--BOUND--\r\n"));
        assert!(body.windows(data.len()).any(|w| w == data));
    }

    #[test]
    fn server_errors_become_status_and_code() {
        assert_eq!(http_error(409, "{\"code\":\"library_read_only\",\"message\":\"x\"}"), "http 409 library_read_only");
        assert_eq!(http_error(502, "<html>"), "http 502 ");
    }

    #[test]
    fn plain_paths_lose_the_verbatim_prefix() {
        assert_eq!(plain(Path::new(r"\\?\C:\a\b.jpg")), r"C:\a\b.jpg");
        assert_eq!(plain(Path::new(r"\\?\UNC\nas\x")), r"\\?\UNC\nas\x");
        assert_eq!(plain(Path::new(r"C:\a")), r"C:\a");
    }
}
