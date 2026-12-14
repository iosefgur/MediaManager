//! Remembers the main window's size, position and maximised state between runs, and switches
//! full screen on and off. The state is one small file in the user's local app folder. Nothing
//! here is reachable from the web view except the two full-screen commands.

use std::{
    fs,
    path::PathBuf,
    sync::Mutex,
    time::{Duration, Instant},
};

use serde::{Deserialize, Serialize};
use tauri::{PhysicalPosition, PhysicalSize, WebviewWindow, WindowEvent};

use crate::saver::data_dir;

/// Smallest size worth restoring (physical pixels); the window's own minimum applies as well.
const MIN_W: u32 = 720;
const MIN_H: u32 = 480;

#[derive(Serialize, Deserialize, Clone, Copy, PartialEq, Debug)]
pub struct WinState {
    pub x: i32,
    pub y: i32,
    pub width: u32,
    pub height: u32,
    pub maximized: bool,
}

fn file() -> Result<PathBuf, String> {
    Ok(data_dir()?.join("window.json"))
}

fn load() -> Option<WinState> {
    let text = fs::read_to_string(file().ok()?).ok()?;
    serde_json::from_str(&text).ok()
}

fn store(state: &WinState) {
    let Ok(path) = file() else { return };
    if let Some(dir) = path.parent() {
        let _ = fs::create_dir_all(dir);
    }
    if let Ok(text) = serde_json::to_string(state) {
        let _ = fs::write(path, text);
    }
}

/// A monitor as `(x, y, width, height)` in physical pixels.
pub type Area = (i32, i32, u32, u32);

/// Is enough of the window's title bar on some monitor for the user to grab it? A window saved
/// on a screen that has since been unplugged must not come back out of reach.
pub fn reachable(state: &WinState, monitors: &[Area]) -> bool {
    let (wx0, wy0) = (state.x as i64, state.y as i64);
    let wx1 = wx0 + state.width as i64;
    let wy1 = wy0 + 40; // the title bar
    monitors.iter().any(|&(mx, my, mw, mh)| {
        let (mx0, my0) = (mx as i64, my as i64);
        let (mx1, my1) = (mx0 + mw as i64, my0 + mh as i64);
        let w = wx1.min(mx1) - wx0.max(mx0);
        let h = wy1.min(my1) - wy0.max(my0);
        w >= 120 && h >= 30
    })
}

/// Make a loaded state usable: not smaller than a sensible minimum.
pub fn sanitize(mut state: WinState) -> WinState {
    state.width = state.width.max(MIN_W);
    state.height = state.height.max(MIN_H);
    state
}

/// Put the window where it was. Call before it is shown.
pub fn restore(window: &WebviewWindow) {
    let Some(state) = load().map(sanitize) else { return };
    let monitors: Vec<Area> = window
        .available_monitors()
        .map(|list| list.iter().map(|m| (m.position().x, m.position().y, m.size().width, m.size().height)).collect())
        .unwrap_or_default();
    let _ = window.set_size(PhysicalSize::new(state.width, state.height));
    if monitors.is_empty() || reachable(&state, &monitors) {
        let _ = window.set_position(PhysicalPosition::new(state.x, state.y));
    } else {
        let _ = window.center();
    }
    if state.maximized {
        let _ = window.maximize();
    }
}

fn capture(window: &WebviewWindow) {
    // Full screen and minimised windows have geometry that is not the user's choice.
    if window.is_fullscreen().unwrap_or(false) || window.is_minimized().unwrap_or(false) {
        return;
    }
    let maximized = window.is_maximized().unwrap_or(false);
    let mut state = load().unwrap_or(WinState { x: 0, y: 0, width: 1280, height: 800, maximized });
    state.maximized = maximized;
    if !maximized {
        let (Ok(pos), Ok(size)) = (window.outer_position(), window.inner_size()) else { return };
        state.x = pos.x;
        state.y = pos.y;
        state.width = size.width;
        state.height = size.height;
    }
    store(&state);
}

/// Save the state when the window is moved or resized (at most about once a second) and closed.
pub fn track(window: &WebviewWindow) {
    let handle = window.clone();
    let last = Mutex::new(Instant::now() - Duration::from_secs(5));
    window.on_window_event(move |event| match event {
        WindowEvent::Moved(_) | WindowEvent::Resized(_) => {
            let mut at = last.lock().unwrap();
            if at.elapsed() > Duration::from_secs(1) {
                *at = Instant::now();
                capture(&handle);
            }
        }
        WindowEvent::CloseRequested { .. } | WindowEvent::Destroyed => capture(&handle),
        _ => {}
    });
}

#[tauri::command]
pub fn window_set_fullscreen(window: WebviewWindow, on: bool) -> Result<(), String> {
    window.set_fullscreen(on).map_err(|e| e.to_string())
}

#[tauri::command]
pub fn window_is_fullscreen(window: WebviewWindow) -> Result<bool, String> {
    window.is_fullscreen().map_err(|e| e.to_string())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn at(x: i32, y: i32) -> WinState {
        WinState { x, y, width: 1280, height: 800, maximized: false }
    }

    #[test]
    fn a_window_on_a_connected_screen_is_reachable() {
        let screens = [(0, 0, 1920, 1080)];
        assert!(reachable(&at(100, 50), &screens));
        assert!(reachable(&at(-1200, 10), &[(-1920, 0, 1920, 1080), (0, 0, 1920, 1080)]));
        // Partly off the edge but with the title bar still in reach.
        assert!(reachable(&at(1800, 100), &screens));
    }

    #[test]
    fn a_window_on_a_missing_screen_is_not() {
        let screens = [(0, 0, 1920, 1080)];
        assert!(!reachable(&at(2500, 100), &screens));
        assert!(!reachable(&at(-1900, 100), &screens));
        assert!(!reachable(&at(100, 1500), &screens));
        assert!(!reachable(&at(1900, 100), &screens));
    }

    #[test]
    fn tiny_saved_sizes_are_raised() {
        let s = sanitize(WinState { x: 0, y: 0, width: 100, height: 100, maximized: true });
        assert_eq!((s.width, s.height, s.maximized), (MIN_W, MIN_H, true));
        let big = sanitize(at(0, 0));
        assert_eq!((big.width, big.height), (1280, 800));
    }
}
