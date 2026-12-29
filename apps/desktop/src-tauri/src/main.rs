#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod bridge;
mod deployed_app;
mod journal;
mod preview;
mod routes_generated;
mod security;
mod stream;

fn main() {
    tauri::Builder::default()
        .manage(bridge::HubState::default())
        .manage(journal::JournalStore::default())
        .invoke_handler(tauri::generate_handler![
            bridge::hub_transition,
            bridge::hub_connect,
            bridge::hub_login_password,
            bridge::hub_login_pairing,
            bridge::hub_change_password,
            bridge::hub_logout,
            bridge::hub_request,
            bridge::hub_retry,
            bridge::hub_submit_secret,
            bridge::hub_pending,
            bridge::hub_ack,
            bridge::open_external_url,
            bridge::set_window_theme,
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
            tauri::RunEvent::Exit => preview::shutdown(app),
            _ => {}
        });
}
