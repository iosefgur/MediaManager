//! The video player. Videos play in an outside program (VLC unless the user chose another) that
//! reads the file from the photo server through a short-lived link (`createStreamLink`).
//!
//! This is deliberately as narrow as the editor list:
//!
//! * the only program that can be started is the one saved here as an `.exe` file (or VLC at its
//!   usual install path), and it is given exactly one argument: the address of the configured
//!   photo server plus a stream path that matches `/api/v1/stream/<43 characters>/<name>`;
//! * the web view cannot choose the server, the program or any other argument;
//! * the link is a password for a few hours: it is never logged, never written to disk and never
//!   put in an error message.

use std::{
    fs,
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::Mutex,
};

use serde::{Deserialize, Serialize};
use tauri::State;

use crate::{
    editors::valid_exe_path,
    net::{target, Net},
    saver::{data_dir, quiet},
};

static PLAYER_LOCK: Mutex<()> = Mutex::new(());

#[derive(Serialize, Deserialize, Default, Clone, PartialEq, Debug)]
struct Saved {
    path: Option<String>,
}

/// What the settings page shows.
#[derive(Serialize, Clone, PartialEq, Debug)]
pub struct PlayerInfo {
    /// The program that will play: the saved one, else VLC if it is installed.
    pub path: Option<String>,
    /// Chosen by the user (as opposed to VLC found at its usual place).
    pub chosen: bool,
    /// The program is there now.
    pub exists: bool,
    /// Name of the file, for display.
    pub name: Option<String>,
}

fn saved_path() -> Result<PathBuf, String> {
    Ok(data_dir()?.join("player.json"))
}

fn load() -> Saved {
    let Ok(path) = saved_path() else { return Saved::default() };
    let Ok(text) = fs::read_to_string(path) else { return Saved::default() };
    serde_json::from_str(&text).unwrap_or_default()
}

fn save(s: &Saved) -> Result<(), String> {
    let path = saved_path()?;
    if let Some(dir) = path.parent() {
        fs::create_dir_all(dir).map_err(|e| e.to_string())?;
    }
    fs::write(path, serde_json::to_string_pretty(s).map_err(|e| e.to_string())?).map_err(|e| e.to_string())
}

/// The folders VLC is usually installed in, below the given program-files style folders.
pub fn vlc_candidates(roots: &[PathBuf]) -> Vec<PathBuf> {
    roots.iter().map(|r| r.join("VideoLAN").join("VLC").join("vlc.exe")).collect()
}

fn vlc_roots() -> Vec<PathBuf> {
    ["ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"]
        .iter()
        .filter_map(|k| std::env::var_os(k))
        .map(PathBuf::from)
        .chain(std::env::var_os("LOCALAPPDATA").map(|l| PathBuf::from(l).join("Programs")))
        .collect()
}

fn find_vlc() -> Option<PathBuf> {
    vlc_candidates(&vlc_roots()).into_iter().find(|p| p.is_file())
}

fn info_for(saved: &Saved, vlc: Option<PathBuf>) -> PlayerInfo {
    let (path, chosen) = match (&saved.path, vlc) {
        (Some(p), _) => (Some(p.clone()), true),
        (None, Some(v)) => (Some(v.to_string_lossy().into_owned()), false),
        (None, None) => (None, false),
    };
    let exists = path.as_deref().map(|p| Path::new(p).is_file()).unwrap_or(false);
    let name = path.as_deref().and_then(|p| Path::new(p).file_name()).map(|n| n.to_string_lossy().into_owned());
    PlayerInfo { path, chosen, exists, name }
}

#[tauri::command]
pub fn player_get() -> PlayerInfo {
    let _g = PLAYER_LOCK.lock().unwrap();
    info_for(&load(), find_vlc())
}

/// Save the program (an existing `.exe`, absolute path) or, with `None`, go back to VLC.
#[tauri::command]
pub fn player_set(path: Option<String>) -> Result<PlayerInfo, String> {
    let _g = PLAYER_LOCK.lock().unwrap();
    let saved = match path {
        Some(p) => Saved { path: Some(valid_exe_path(&p)?.to_string_lossy().into_owned()) },
        None => Saved::default(),
    };
    save(&saved)?;
    Ok(info_for(&saved, find_vlc()))
}

/// Is this the path of a stream link that `createStreamLink` hands out? Nothing else is opened.
pub fn valid_stream_path(path: &str) -> bool {
    let Some(rest) = path.strip_prefix("/api/v1/stream/") else { return false };
    let Some((token, name)) = rest.split_once('/') else { return false };
    token.len() == 43
        && token.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
        && !name.is_empty()
        && name != ".."
        && name != "."
        && !name.contains(['/', '\\', '?', '#', '@'])
        && !name.contains("..")
        && !name.chars().any(|c| c.is_control() || c.is_whitespace())
}

/// Start the player on the link. The error texts never contain the link.
#[tauri::command]
pub fn player_play(net: State<'_, Net>, url_path: String) -> Result<PlayerInfo, String> {
    if !valid_stream_path(&url_path) {
        return Err("That is not a video link.".into());
    }
    let info = {
        let _g = PLAYER_LOCK.lock().unwrap();
        info_for(&load(), find_vlc())
    };
    let Some(program) = info.path.clone() else { return Err("no_player".into()) };
    let exe = valid_exe_path(&program).map_err(|_| "player_missing".to_string())?;
    let (url, _client) = target(&net, &url_path)?;
    let mut cmd = quiet(Command::new(exe));
    cmd.arg(url.as_str());
    cmd.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    cmd.spawn().map_err(|_| "The video player could not be started.".to_string())?;
    Ok(info)
}

#[cfg(test)]
mod tests {
    use super::*;

    const TOKEN: &str = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQ"; // 43 characters

    #[test]
    fn token_length_is_43() {
        assert_eq!(TOKEN.len(), 43);
    }

    #[test]
    fn accepts_only_stream_links() {
        assert!(valid_stream_path(&format!("/api/v1/stream/{TOKEN}/clip%20one.mp4")));
        assert!(valid_stream_path(&format!("/api/v1/stream/{TOKEN}/%D7%A1%D7%A8%D7%98.mov")));
        for bad in [
            "/api/v1/stream/short/clip.mp4".to_string(),
            format!("/api/v1/assets/{TOKEN}/clip.mp4"),
            format!("/api/v1/stream/{TOKEN}/"),
            format!("/api/v1/stream/{TOKEN}"),
            format!("/api/v1/stream/{TOKEN}/a/b.mp4"),
            format!("/api/v1/stream/{TOKEN}/../x"),
            format!("/api/v1/stream/{TOKEN}/a?x=1"),
            format!("/api/v1/stream/{TOKEN}/a#b"),
            format!("/api/v1/stream/{TOKEN}/a@b"),
            format!("/api/v1/stream/{TOKEN}/a b"),
            format!("http://evil.example/api/v1/stream/{TOKEN}/a.mp4"),
            format!("/api/v1/stream/{}%/a.mp4", &TOKEN[..42]),
        ] {
            assert!(!valid_stream_path(&bad), "{bad}");
        }
    }

    #[test]
    fn vlc_is_looked_for_in_its_usual_folders() {
        let c = vlc_candidates(&[PathBuf::from(r"C:\Program Files")]);
        assert_eq!(c, vec![PathBuf::from(r"C:\Program Files").join("VideoLAN").join("VLC").join("vlc.exe")]);
    }

    #[test]
    fn a_saved_program_wins_over_vlc() {
        let saved = Saved { path: Some(r"C:\x\player.exe".into()) };
        let i = info_for(&saved, Some(PathBuf::from(r"C:\v\vlc.exe")));
        assert!(i.chosen && i.path.as_deref() == Some(r"C:\x\player.exe") && !i.exists);
        let none = info_for(&Saved::default(), None);
        assert!(none.path.is_none() && !none.chosen && !none.exists);
        let vlc = info_for(&Saved::default(), Some(PathBuf::from(r"C:\v\vlc.exe")));
        assert!(!vlc.chosen && vlc.path.as_deref() == Some(r"C:\v\vlc.exe"));
    }
}
