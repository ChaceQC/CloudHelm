use crate::{bridge, security};
use reqwest::Url;
use serde::Deserialize;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicU64, Ordering};
use tauri::{AppHandle, Manager, WebviewWindow};

static SCOPE: AtomicU64 = AtomicU64::new(0);

#[derive(Clone)]
struct Target {
    app: AppHandle,
    generation: String,
    scope: u64,
    endpoint: Url,
}

#[derive(Deserialize)]
struct Resource {
    status: u16,
    media_type: String,
    content: String,
}

impl Target {
    fn session(&self) -> Result<bridge::Session, String> {
        if self.scope != SCOPE.load(Ordering::Acquire) {
            return Err("session_changed".into());
        }
        bridge::selected_session(&self.app.state::<bridge::HubState>(), &self.generation)
    }

    async fn fetch(&self, method: &str, path: &str, payload: Value) -> Result<Resource, String> {
        let session = self.session()?;
        let response = session.client.post(self.endpoint.clone())
            .bearer_auth(&session.token)
            .header("X-CloudHelm-Api-Schema", security::API_SCHEMA)
            .json(&json!({ "method": method, "path": path, "payload": payload }))
            .send().await.map_err(|_| "hub_unreachable")?;
        let reply = bridge::bounded_reply(response).await?;
        if reply.status != 200 {
            return Err(reply.body["code"].as_str().unwrap_or("deployed_app_unreachable").into());
        }
        serde_json::from_value(reply.body).map_err(|_| "response_schema_invalid".into())
    }
}

#[tauri::command]
pub async fn deployed_app_open(window: WebviewWindow, app: AppHandle, generation: String,
                               project_id: String, plan_id: String) -> Result<(), String> {
    security::trusted(&window)?;
    if !cfg!(windows) { return Err("deployed_app_windows_required".into()); }
    if !security::is_safe_segment(&project_id) || !security::is_safe_segment(&plan_id) {
        return Err("deployed_app_target_invalid".into());
    }
    let scope = SCOPE.load(Ordering::Acquire);
    let base = bridge::selected_session(&app.state::<bridge::HubState>(), &generation)?.base;
    let mut endpoint = Url::parse(&base).map_err(|_| "hub_url_invalid")?;
    endpoint.path_segments_mut().map_err(|_| "hub_url_invalid")?.extend([
        "api", "projects", &project_id, "deployment-plans", &plan_id, "application",
    ]);
    let target = Target { app: app.clone(), generation, scope, endpoint };
    // Fetch the actual index before opening. The first navigation consumes it once.
    let page = target.fetch("GET", "/", Value::Null).await?;
    let (sender, mut receiver) = tauri::async_runtime::channel(1);
    app.run_on_main_thread(move || {
        let result = target.session().and_then(|_| open(target, page));
        let _ = sender.try_send(result);
    }).map_err(|_| "deployed_app_window_unavailable")?;
    receiver.recv().await.ok_or_else(|| "deployed_app_window_unavailable".to_owned())?
}

#[tauri::command]
pub fn deployed_app_close_all(window: WebviewWindow, app: AppHandle) -> Result<(), String> {
    security::trusted(&window)?;
    close_all(&app);
    Ok(())
}

pub fn close_all(app: &AppHandle) {
    SCOPE.fetch_add(1, Ordering::AcqRel);
    for (label, window) in app.windows() {
        if label.starts_with("deployed-app-") { let _ = window.destroy(); }
    }
}

#[cfg(not(windows))]
fn open(_: Target, _: Resource) -> Result<(), String> {
    Err("deployed_app_windows_required".into())
}

#[cfg(windows)]
use platform::open;

#[cfg(windows)]
mod platform {
    use super::*;
    use std::{cell::RefCell, collections::HashMap, sync::Mutex};
    use tauri::{window::WindowBuilder, WindowEvent};
    use wry::{http::{Request, Response}, NewWindowResponse, PermissionResponse, WebContext, WebView,
              WebViewBuilder, WebViewBuilderExtWindows, WebViewExtWindows};

    static NEXT_WINDOW: AtomicU64 = AtomicU64::new(0);
    thread_local! {
        static VIEWS: RefCell<HashMap<String, (WebView, WebContext)>> = RefCell::new(HashMap::new());
    }

    const CSP: &str = "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; \
        connect-src 'self'; img-src 'self' data:; worker-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'";

    fn response(resource: Result<Resource, String>) -> Response<Vec<u8>> {
        let reply = resource.unwrap_or_else(|_| Resource {
            status: 503,
            media_type: "text/plain".into(),
            content: "无法访问应用，请返回桌面检查部署状态和访问权限。".into(),
        });
        Response::builder().status(reply.status)
            .header("Content-Type", format!("{}; charset=utf-8", reply.media_type))
            .header("Cache-Control", "no-store")
            .header("X-Content-Type-Options", "nosniff")
            .header("Content-Security-Policy", CSP)
            .body(reply.content.into_bytes()).unwrap_or_default()
    }

    async fn request(target: Target, request: Request<Vec<u8>>) -> Result<Resource, String> {
        let payload = if request.body().is_empty() {
            Value::Null
        } else {
            serde_json::from_slice(request.body()).map_err(|_| "deployed_app_payload_invalid")?
        };
        target.fetch(request.method().as_str(), request.uri().path(), payload).await
    }

    fn build(window: &tauri::Window, target: Target, page: Resource) -> Result<(WebView, WebContext), String> {
        let origin = format!("https://{}.localhost", window.label());
        let start = format!("{origin}/");
        let navigation = start.clone();
        let first = Mutex::new(Some(page));
        let titled = window.clone();
        let root = target.app.path().app_local_data_dir().map_err(|_| "deployed_app_window_unavailable")?;
        let mut context = WebContext::new(Some(root.join("deployed-apps")));
        // A raw WebView2 uses its own private origin, without Tauri IPC or a listening socket.
        let view = WebViewBuilder::new_with_web_context(&mut context)
            .with_incognito(true).with_https_scheme(true)
            .with_asynchronous_custom_protocol(window.label().to_owned(), move |_, req, responder| {
                let uri = req.uri();
                if uri.authority().map(|s| s.as_str()) != Some("localhost") || uri.query().is_some()
                    || req.headers().get("origin").is_some_and(|v| v.as_bytes() != origin.as_bytes())
                    || req.body().len() > 65_536 {
                    responder.respond(response(Err("deployed_app_route_denied".into())));
                    return;
                }
                if req.method() == "GET" && uri.path() == "/favicon.ico" {
                    responder.respond(Response::builder().status(204).body(Vec::new()).unwrap());
                    return;
                }
                if req.method() == "GET" && uri.path() == "/" {
                    if let Some(page) = first.lock().ok().and_then(|mut value| value.take()) {
                        responder.respond(response(Ok(page)));
                        return;
                    }
                }
                let target = target.clone();
                tauri::async_runtime::spawn(async move {
                    responder.respond(response(request(target, req).await));
                });
            })
            .with_navigation_handler(move |url| url == navigation || url == format!("{navigation}help"))
            .with_document_title_changed_handler(move |title| {
                let _ = titled.set_title(&format!("CloudHelm · 已部署应用 · {title}"));
            })
            .with_new_window_req_handler(|_, _| NewWindowResponse::Deny)
            .with_permission_handler(|_| PermissionResponse::Deny)
            .with_download_started_handler(|_, _| false)
            .with_drag_drop_handler(|_| true)
            .with_devtools(false).with_default_context_menus(false)
            .with_browser_extensions_enabled(false)
            .build(window).map_err(|_| "deployed_app_window_unavailable")?;
        unsafe {
            let settings = view.webview().Settings().map_err(|_| "deployed_app_isolation_unavailable")?;
            settings.SetIsWebMessageEnabled(false).map_err(|_| "deployed_app_isolation_unavailable")?;
            settings.SetAreHostObjectsAllowed(false).map_err(|_| "deployed_app_isolation_unavailable")?;
            settings.SetAreDefaultScriptDialogsEnabled(false).map_err(|_| "deployed_app_isolation_unavailable")?;
        }
        view.load_url(&start).map_err(|_| "deployed_app_window_unavailable")?;
        Ok((view, context))
    }

    pub(super) fn open(target: Target, page: Resource) -> Result<(), String> {
        let label = format!("deployed-app-{}", NEXT_WINDOW.fetch_add(1, Ordering::Relaxed));
        let window = WindowBuilder::new(&target.app, &label).title("CloudHelm · 已部署应用")
            .inner_size(1100.0, 800.0).visible(false).build()
            .map_err(|_| "deployed_app_window_unavailable")?;
        let view = build(&window, target, page).inspect_err(|_| { let _ = window.destroy(); })?;
        VIEWS.with(|views| views.borrow_mut().insert(label.clone(), view));
        window.on_window_event(move |event| {
            if matches!(event, WindowEvent::Destroyed) {
                VIEWS.with(|views| views.borrow_mut().remove(&label));
            }
        });
        window.show().map_err(|_| {
            let _ = window.destroy();
            "deployed_app_window_unavailable".into()
        })
    }
}
