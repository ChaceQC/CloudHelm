#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod accounts;
mod bridge;
mod conv_cache;
mod conv_crypto;
mod deployed_app;
mod file_transfer;
mod journal;
mod preview;
mod routes_generated;
mod security;
mod stream;

#[cfg(windows)]
fn harden_main_webview(app: &tauri::App) {
    use tauri::Manager;
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.with_webview(|webview| unsafe {
            if let Ok(core) = webview.controller().CoreWebView2() {
                if let Ok(settings) = core.Settings() {
                    let _ = settings.SetIsStatusBarEnabled(false);
                    let _ = settings.SetIsZoomControlEnabled(false);
                    let _ = settings.SetIsBuiltInErrorPageEnabled(false);
                    let _ = settings.SetAreDefaultScriptDialogsEnabled(false);
                    #[cfg(not(debug_assertions))]
                    let _ = settings.SetAreDevToolsEnabled(false);
                }
            }
        });
    }
}

fn main() {
    tauri::Builder::default()
        .manage(bridge::HubState::default())
        .manage(journal::JournalStore::default())
        .setup(|app| {
            #[cfg(windows)]
            harden_main_webview(app);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            bridge::hub_transition,
            bridge::hub_login_password,
            bridge::hub_login_pairing,
            bridge::hub_saved_accounts_list,
            bridge::hub_login_saved_account,
            bridge::hub_remove_saved_account,
            bridge::hub_set_account_auto_login,
            bridge::hub_change_password,
            bridge::hub_logout,
            bridge::hub_request,
            bridge::hub_retry,
            bridge::hub_submit_secret,
            bridge::hub_pending,
            bridge::hub_ack,
            bridge::hub_conv_cache_read_tail,
            bridge::hub_conv_cache_read_before,
            bridge::hub_conv_cache_put_turns,
            bridge::hub_conv_cache_read_tool_io,
            bridge::hub_conv_cache_put_tool_io,
            bridge::hub_conv_cache_purge_project,
            bridge::hub_conv_cache_purge_task,
            bridge::hub_conv_cache_purge_session,
            bridge::open_external_url,
            bridge::set_window_theme,
            file_transfer::hub_pick_and_upload_files,
            file_transfer::hub_upload_inline_files,
            file_transfer::hub_download_file,
            file_transfer::hub_fetch_binary_preview,
            stream::hub_subscribe,
            stream::hub_unsubscribe,
            stream::hub_subscribe_agent_session,
            stream::hub_unsubscribe_agent_session,
            stream::hub_subscribe_service_logs,
            stream::hub_unsubscribe_service_logs,
            preview::preview_open,
            preview::preview_close,
            preview::preview_close_all,
            deployed_app::deployed_app_open,
            deployed_app::deployed_app_close_all,
        ])
        .build(tauri::generate_context!())
        .expect("CloudHelm desktop startup failed")
        .run(|app, event| match event {
            tauri::RunEvent::WindowEvent {
                label,
                event: tauri::WindowEvent::Destroyed,
                ..
            } if label == "main" => {
                preview::close_all(app);
                deployed_app::close_all(app);
            }
            tauri::RunEvent::Exit => {
                use tauri::Manager;
                if let Some(hub_state) = app.try_state::<bridge::HubState>() {
                    bridge::close_conv_cache_on_exit(&hub_state);
                }
                preview::shutdown(app);
            }
            _ => {}
        });
}
