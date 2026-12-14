//! The Windows screensaver side of the app. When Windows starts `FamilyPhotos.scr` it passes `/s`
//! (run), `/c` (settings) or `/p <hwnd>` (preview). This module reads those arguments, arranges
//! the windows, and offers a few narrow commands: keep the chosen set and timing in one small
//! file, install or remove the per-user screensaver, and quit.
//!
//! Nothing here touches the photo library. Installing changes only this Windows user: one file in
//! the user's local app folder and two values under `HKCU\Control Panel\Desktop`.

use std::{fs, path::PathBuf, process::Command};

use serde::{Deserialize, Serialize};
use tauri::{
    AppHandle, LogicalSize, Manager, State, WebviewUrl, WebviewWindowBuilder,
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Normal,
    Saver,
    Config,
    Preview,
}

impl Mode {
    fn as_str(self) -> &'static str {
        match self {
            Mode::Normal => "normal",
            Mode::Saver => "saver",
            Mode::Config => "config",
            Mode::Preview => "preview",
        }
    }
}

/// Read the first argument after the program name. `/s`, `/c`, `/p` in any case, with or without
/// `:window-handle` (`/c:1234`); `-s` style is accepted too. Anything else is the normal app.
pub fn parse_mode<I: IntoIterator<Item = String>>(args: I) -> Mode {
    let Some(first) = args.into_iter().next() else {
        return Mode::Normal;
    };
    let lower = first.trim().to_ascii_lowercase();
    let Some(flag) = lower.strip_prefix('/').or_else(|| lower.strip_prefix('-')) else {
        return Mode::Normal;
    };
    match flag.split(':').next().unwrap_or("") {
        "s" => Mode::Saver,
        "c" => Mode::Config,
        "p" => Mode::Preview,
        _ => Mode::Normal,
    }
}

pub struct LaunchMode(pub Mode);

const SETTINGS_MAX: usize = 4096;
const SCR_NAME: &str = "FamilyPhotos.scr";
const DESKTOP_KEY: &str = r"HKCU\Control Panel\Desktop";

pub(crate) fn data_dir() -> Result<PathBuf, String> {
    let base = std::env::var_os("LOCALAPPDATA").ok_or("The local app folder is not known.")?;
    Ok(PathBuf::from(base).join("FamilyPhotos"))
}

fn settings_path() -> Result<PathBuf, String> {
    Ok(data_dir()?.join("screensaver.json"))
}
fn scr_path() -> Result<PathBuf, String> {
    Ok(data_dir()?.join(SCR_NAME))
}
fn backup_path() -> Result<PathBuf, String> {
    Ok(data_dir()?.join("previous-screensaver.json"))
}

fn check_settings(json: &str) -> Result<(), String> {
    if json.len() > SETTINGS_MAX {
        return Err("The settings are too large.".into());
    }
    match serde_json::from_str::<serde_json::Value>(json) {
        Ok(v) if v.is_object() => Ok(()),
        _ => Err("The settings are not valid.".into()),
    }
}

fn write_settings(json: &str) -> Result<(), String> {
    check_settings(json)?;
    let dir = data_dir()?;
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    fs::write(settings_path()?, json).map_err(|e| e.to_string())
}

/// Should the screensaver cover every monitor? Yes unless the settings say otherwise.
fn all_monitors() -> bool {
    settings_path()
        .ok()
        .and_then(|p| fs::read_to_string(p).ok())
        .and_then(|t| serde_json::from_str::<serde_json::Value>(&t).ok())
        .and_then(|v| v.get("all_monitors").and_then(|b| b.as_bool()))
        .unwrap_or(true)
}

// ---- Windows registry through reg.exe: fixed arguments only, no shell ----

pub(crate) fn reg_exe() -> PathBuf {
    let root = std::env::var_os("SystemRoot").map(PathBuf::from).unwrap_or_else(|| PathBuf::from(r"C:\Windows"));
    root.join("System32").join("reg.exe")
}

pub(crate) fn quiet(mut cmd: Command) -> Command {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    cmd
}

/// Pull the value out of `reg query` output: `    NAME    REG_SZ    value`.
fn parse_reg_value(output: &str, name: &str) -> Option<String> {
    for line in output.lines() {
        let line = line.trim();
        if !line.to_ascii_lowercase().starts_with(&name.to_ascii_lowercase()) {
            continue;
        }
        let rest = line[name.len()..].trim_start();
        if let Some(value) = rest.strip_prefix("REG_SZ").or_else(|| rest.strip_prefix("REG_EXPAND_SZ")) {
            return Some(value.trim().to_string());
        }
    }
    None
}

fn reg_get(name: &str) -> Option<String> {
    let out = quiet(Command::new(reg_exe())).args(["query", DESKTOP_KEY, "/v", name]).output().ok()?;
    if !out.status.success() {
        return None;
    }
    parse_reg_value(&String::from_utf8_lossy(&out.stdout), name)
}

fn reg_set(name: &str, value: &str) -> Result<(), String> {
    let status = quiet(Command::new(reg_exe()))
        .args(["add", DESKTOP_KEY, "/v", name, "/t", "REG_SZ", "/d", value, "/f"])
        .status()
        .map_err(|e| e.to_string())?;
    if status.success() { Ok(()) } else { Err("Windows did not accept the screensaver setting.".into()) }
}

fn reg_delete(name: &str) {
    let _ = quiet(Command::new(reg_exe())).args(["delete", DESKTOP_KEY, "/v", name, "/f"]).status();
}

/// Ask Windows to read the per-user settings again, so the change is used without signing out.
fn refresh_settings() {
    let _ = quiet(Command::new("rundll32.exe")).args(["user32.dll,UpdatePerUserSystemParameters"]).status();
}

fn is_ours(current: &Option<String>, scr: &PathBuf) -> bool {
    current.as_deref().map(|c| c.eq_ignore_ascii_case(&scr.to_string_lossy())).unwrap_or(false)
}

#[derive(Serialize, Deserialize, Default)]
struct Backup {
    scrnsave: Option<String>,
    active: Option<String>,
}

// ---- Commands ----

#[tauri::command]
pub fn launch_mode(mode: State<LaunchMode>) -> &'static str {
    mode.0.as_str()
}

/// Close every window and quit. The screensaver calls this on any key, click or big mouse move.
#[tauri::command]
pub fn saver_exit(app: AppHandle) {
    app.exit(0);
}

#[tauri::command]
pub fn saver_settings_get() -> Result<Option<String>, String> {
    match fs::read_to_string(settings_path()?) {
        Ok(text) => Ok(Some(text)),
        Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
        Err(e) => Err(e.to_string()),
    }
}

#[tauri::command]
pub fn saver_settings_set(json: String) -> Result<(), String> {
    write_settings(&json)
}

#[derive(Serialize)]
pub struct SaverStatus {
    installed: bool,
    folder: String,
}

#[tauri::command]
pub fn saver_status() -> Result<SaverStatus, String> {
    let scr = scr_path()?;
    let installed = scr.exists() && is_ours(&reg_get("SCRNSAVE.EXE"), &scr);
    Ok(SaverStatus { installed, folder: data_dir()?.to_string_lossy().into_owned() })
}

#[tauri::command]
pub fn saver_install(json: String) -> Result<(), String> {
    write_settings(&json)?;
    let scr = scr_path()?;
    let exe = std::env::current_exe().map_err(|e| e.to_string())?;
    if exe != scr {
        fs::copy(&exe, &scr).map_err(|e| format!("The screensaver file could not be copied: {e}"))?;
    }
    let current = reg_get("SCRNSAVE.EXE");
    // Remember what was there before, once, so that removing puts it back.
    if !is_ours(&current, &scr) && !backup_path()?.exists() {
        let backup = Backup { scrnsave: current, active: reg_get("ScreenSaveActive") };
        fs::write(backup_path()?, serde_json::to_string(&backup).map_err(|e| e.to_string())?).map_err(|e| e.to_string())?;
    }
    reg_set("SCRNSAVE.EXE", &scr.to_string_lossy())?;
    reg_set("ScreenSaveActive", "1")?;
    if reg_get("ScreenSaveTimeOut").is_none() {
        reg_set("ScreenSaveTimeOut", "600")?;
    }
    refresh_settings();
    Ok(())
}

#[tauri::command]
pub fn saver_remove() -> Result<(), String> {
    let scr = scr_path()?;
    // Only undo the registry if it still points at our file; the user may have chosen another.
    if is_ours(&reg_get("SCRNSAVE.EXE"), &scr) {
        let backup: Backup = backup_path()
            .ok()
            .and_then(|p| fs::read_to_string(p).ok())
            .and_then(|t| serde_json::from_str(&t).ok())
            .unwrap_or_default();
        match backup.scrnsave {
            Some(previous) => reg_set("SCRNSAVE.EXE", &previous)?,
            None => reg_delete("SCRNSAVE.EXE"),
        }
        match backup.active {
            Some(active) => reg_set("ScreenSaveActive", &active)?,
            None => reg_delete("ScreenSaveActive"),
        }
        refresh_settings();
    }
    let _ = fs::remove_file(&scr);
    let _ = fs::remove_file(backup_path()?);
    let _ = fs::remove_file(settings_path()?);
    Ok(())
}

// ---- Windows ----

/// Arrange the windows for the launch mode, then show the first one.
pub fn setup(app: &tauri::App, mode: Mode) -> tauri::Result<()> {
    let Some(main) = app.get_webview_window("main") else {
        return Ok(());
    };
    match mode {
        Mode::Saver => {
            let monitors = app.available_monitors()?;
            let primary = app.primary_monitor()?;
            if let Some(p) = &primary {
                main.set_position(*p.position())?;
                main.set_size(*p.size())?;
            }
            main.set_decorations(false)?;
            main.set_always_on_top(true)?;
            main.set_skip_taskbar(true)?;
            main.set_fullscreen(true)?;
            if all_monitors() {
                for (i, m) in monitors.iter().enumerate() {
                    if primary.as_ref().map(|p| p.position() == m.position()).unwrap_or(false) {
                        continue;
                    }
                    let extra = WebviewWindowBuilder::new(app, format!("saver-{i}"), WebviewUrl::default())
                        .visible(false)
                        .decorations(false)
                        .always_on_top(true)
                        .skip_taskbar(true)
                        .build()?;
                    extra.set_position(*m.position())?;
                    extra.set_size(*m.size())?;
                    extra.set_fullscreen(true)?;
                    extra.show()?;
                }
            }
        }
        Mode::Config => {
            main.set_min_size(Some(LogicalSize::new(380.0, 300.0)))?;
            main.set_size(LogicalSize::new(480.0, 440.0))?;
            main.set_resizable(false)?;
            main.set_title("Family Photos screensaver settings")?;
            main.center()?;
        }
        Mode::Normal | Mode::Preview => {}
    }
    main.show()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn mode(args: &[&str]) -> Mode {
        parse_mode(args.iter().map(|s| s.to_string()))
    }

    #[test]
    fn reads_the_standard_screensaver_arguments_in_any_case() {
        assert_eq!(mode(&["/s"]), Mode::Saver);
        assert_eq!(mode(&["/S"]), Mode::Saver);
        assert_eq!(mode(&["/c"]), Mode::Config);
        assert_eq!(mode(&["/C"]), Mode::Config);
        assert_eq!(mode(&["/p", "1234"]), Mode::Preview);
        assert_eq!(mode(&["/P", "1234"]), Mode::Preview);
    }

    #[test]
    fn accepts_the_window_handle_after_a_colon() {
        assert_eq!(mode(&["/c:1234"]), Mode::Config);
        assert_eq!(mode(&["/C:99"]), Mode::Config);
        assert_eq!(mode(&["/p:5"]), Mode::Preview);
        assert_eq!(mode(&["/s:0"]), Mode::Saver);
    }

    #[test]
    fn everything_else_is_the_normal_app() {
        assert_eq!(mode(&[]), Mode::Normal);
        assert_eq!(mode(&["s"]), Mode::Normal);
        assert_eq!(mode(&["/x"]), Mode::Normal);
        assert_eq!(mode(&["--version"]), Mode::Normal);
        assert_eq!(mode(&["/screen"]), Mode::Normal);
    }

    #[test]
    fn reads_values_from_reg_output() {
        let out = "\r\nHKEY_CURRENT_USER\\Control Panel\\Desktop\r\n    SCRNSAVE.EXE    REG_SZ    C:\\Users\\A B\\x.scr\r\n\r\n";
        assert_eq!(parse_reg_value(out, "SCRNSAVE.EXE").as_deref(), Some("C:\\Users\\A B\\x.scr"));
        assert_eq!(parse_reg_value(out, "Other"), None);
    }

    #[test]
    fn settings_must_be_a_small_json_object() {
        assert!(check_settings("{\"set_id\":1}").is_ok());
        assert!(check_settings("[1]").is_err());
        assert!(check_settings("nope").is_err());
        assert!(check_settings(&format!("{{\"a\":\"{}\"}}", "x".repeat(5000))).is_err());
    }
}
