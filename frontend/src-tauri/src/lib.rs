//! Desktop shell. The web view never talks to the network itself: every request to the photo
//! server goes through `api_request` and `ws_*`, which only reach the one address the user
//! configured, and only below `/api/v1/`. The session token lives in the OS credential store.
//! Started as `FamilyPhotos.scr` with `/s`, `/c` or `/p`, it is the Windows screensaver (see `saver`).

mod editors;
mod net;
mod player;
mod saver;
mod secrets;
mod stream;
mod winstate;

pub fn run() {
    let mode = saver::parse_mode(std::env::args().skip(1));
    // `/p <hwnd>`: the little preview in the Windows settings. Show nothing and leave.
    if mode == saver::Mode::Preview {
        return;
    }
    tauri::Builder::default()
        .register_asynchronous_uri_scheme_protocol("mmstream", stream::handle)
        .manage(net::Net::default())
        .manage(saver::LaunchMode(mode))
        .setup(move |app| {
            // Only the normal window remembers its place; the screensaver windows do not.
            if mode == saver::Mode::Normal {
                use tauri::Manager;
                if let Some(main) = app.get_webview_window("main") {
                    winstate::restore(&main);
                    winstate::track(&main);
                }
            }
            saver::setup(app, mode)?;
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            net::set_server,
            net::api_request,
            net::api_cancel,
            net::ws_connect,
            net::ws_send,
            net::ws_close,
            secrets::token_get,
            secrets::token_set,
            secrets::token_delete,
            saver::launch_mode,
            saver::saver_exit,
            saver::saver_settings_get,
            saver::saver_settings_set,
            saver::saver_status,
            saver::saver_install,
            saver::saver_remove,
            editors::editors_list,
            editors::editors_detect,
            editors::editors_add,
            editors::editors_remove,
            editors::editors_set_default,
            editors::edit_prepare,
            editors::edit_launch,
            editors::edit_open_folder,
            editors::edit_scan,
            editors::edit_upload,
            editors::edit_stash,
            editors::edit_discard,
            editors::edit_end,
            editors::edit_work_info,
            editors::edit_clear_work,
            player::player_get,
            player::player_set,
            player::player_play,
            winstate::window_set_fullscreen,
            winstate::window_is_fullscreen,
        ])
        .build(tauri::generate_context!())
        .expect("error while building the application")
        .run(|_app, event| {
            // Local web tools started for an edit stop with the app.
            if let tauri::RunEvent::Exit = event {
                editors::stop_servers();
            }
        });
}
