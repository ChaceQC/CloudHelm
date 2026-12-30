use crate::{bridge, security};
use reqwest::header::{HeaderName, HeaderValue};
use reqwest::Url;
use serde_json::Value;
use std::collections::HashSet;
use std::sync::atomic::{AtomicU64, Ordering};
use tauri::{AppHandle, Manager, WebviewWindow};

static SCOPE: AtomicU64 = AtomicU64::new(0);

const MAX_REQUEST_BYTES: usize = 32 * 1024 * 1024;
const MAX_RESPONSE_BYTES: usize = 64 * 1024 * 1024;

#[derive(Clone)]
struct Target {
    app: AppHandle,
    generation: String,
    scope: u64,
    endpoint_base: Url,
    service: Option<String>,
    port: Option<u16>,
}

struct ProxyReply {
    status: u16,
    headers: Vec<(String, Vec<u8>)>,
    body: Vec<u8>,
}

fn is_hop_or_blocked_request_header(lower: &str) -> bool {
    matches!(
        lower,
        "host" | "origin" | "referer" | "connection" | "keep-alive" | "proxy-authenticate"
            | "proxy-authorization" | "te" | "trailer" | "transfer-encoding" | "upgrade"
            | "proxy-connection" | "content-length" | "accept-encoding" | "forwarded"
    ) || lower.starts_with("x-cloudhelm-")
        || lower.starts_with("x-internal-")
        || lower.starts_with("x-forwarded-")
        || lower.starts_with("sec-fetch-")
        || lower.starts_with("sec-ch-")
}

fn is_hop_or_blocked_response_header(lower: &str, connection_nominated: &HashSet<String>) -> bool {
    matches!(
        lower,
        "connection" | "keep-alive" | "proxy-authenticate" | "proxy-authorization" | "te"
            | "trailer" | "transfer-encoding" | "upgrade" | "proxy-connection" | "content-length"
            | "clear-site-data" | "x-request-id"
    ) || connection_nominated.contains(lower)
        || lower.starts_with("x-cloudhelm-")
        || lower.starts_with("x-internal-")
}

fn safe_location_header(value: &[u8]) -> bool {
    let Ok(text) = std::str::from_utf8(value) else { return false; };
    if text.contains('\\') || text.bytes().any(|b| b < 32 || b == 127) {
        return false;
    }
    if text.starts_with('/') && !text.starts_with("//") {
        return true;
    }
    Url::parse(text)
        .map(|u| matches!(u.scheme(), "http" | "https"))
        .unwrap_or(false)
}

fn set_cookie_has_domain_attr(value: &[u8]) -> bool {
    let Ok(text) = std::str::from_utf8(value) else { return true; };
    text.split(';').skip(1).any(|attr| {
        attr.trim()
            .split_once('=')
            .is_some_and(|(k, _)| k.trim().eq_ignore_ascii_case("domain"))
    })
}

fn extract_hub_error_code(reply: &ProxyReply) -> Option<String> {
    if reply.status < 400 {
        return None;
    }
    let is_json = reply.headers.iter().any(|(name, value)| {
        name.eq_ignore_ascii_case("content-type")
            && std::str::from_utf8(value)
                .ok()
                .and_then(|ct| ct.split(';').next())
                .is_some_and(|media| media.trim().eq_ignore_ascii_case("application/json"))
    });
    if !is_json {
        return None;
    }
    let Value::Object(map) = serde_json::from_slice::<Value>(&reply.body).ok()? else {
        return None;
    };
    if map.keys().any(|k| !matches!(k.as_str(), "code" | "blocking_object_ids")) {
        return None;
    }
    let code = map.get("code")?.as_str()?;
    let mut bytes = code.bytes();
    let first = bytes.next()?;
    if code.len() > 64
        || !first.is_ascii_lowercase()
        || !bytes.all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
    {
        return None;
    }
    Some(code.to_owned())
}

fn is_hub_auth_401(
    status: u16,
    headers: &reqwest::header::HeaderMap,
    body: &[u8],
) -> bool {
    if status != 401 {
        return false;
    }
    let is_json = headers
        .get(reqwest::header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .and_then(|ct| ct.split(';').next())
        .is_some_and(|media| media.trim().eq_ignore_ascii_case("application/json"));
    if !is_json {
        return false;
    }
    let Ok(Value::Object(map)) = serde_json::from_slice::<Value>(body) else {
        return false;
    };
    if map
        .keys()
        .any(|k| !matches!(k.as_str(), "code" | "message" | "hint" | "blocking_object_ids"))
    {
        return false;
    }
    if let Some(message) = map.get("message") {
        if !(message.is_string() || message.is_null()) {
            return false;
        }
    }
    if let Some(hint) = map.get("hint") {
        if !(hint.is_string() || hint.is_null()) {
            return false;
        }
    }
    if let Some(ids) = map.get("blocking_object_ids") {
        if !ids
            .as_array()
            .is_some_and(|arr| arr.iter().all(|v| v.is_string()))
        {
            return false;
        }
    }
    matches!(
        map.get("code").and_then(Value::as_str),
        Some("authentication_required" | "authentication_failed")
    )
}

impl Target {
    fn session(&self) -> Result<bridge::Session, String> {
        if self.scope != SCOPE.load(Ordering::Acquire) {
            return Err("session_changed".into());
        }
        bridge::selected_session(&self.app.state::<bridge::HubState>(), &self.generation)
    }

    fn build_url(&self, method: &str, raw_path: &str, query: Option<&str>) -> Result<Url, String> {
        let normalized_path = if raw_path.is_empty() { "/" } else { raw_path };
        if !normalized_path.starts_with('/') {
            return Err("deployed_app_route_denied".into());
        }
        let base_path = self.endpoint_base.path().trim_end_matches('/');
        let relative = match query {
            Some(q) => format!("{base_path}{normalized_path}?{q}"),
            None => format!("{base_path}{normalized_path}"),
        };
        if !security::deployed_app_route_allowed(method, &relative) {
            return Err("deployed_app_route_denied".into());
        }
        let base_str = self.endpoint_base.as_str().trim_end_matches('/');
        let full = match query {
            Some(q) => format!("{base_str}{normalized_path}?{q}"),
            None => format!("{base_str}{normalized_path}"),
        };
        let parsed = Url::parse(&full).map_err(|_| "deployed_app_route_denied")?;
        let prefix = format!("{base_path}/");
        if parsed.scheme() != self.endpoint_base.scheme()
            || parsed.host_str() != self.endpoint_base.host_str()
            || parsed.port() != self.endpoint_base.port()
            || !(parsed.path() == base_path || parsed.path().starts_with(&prefix))
        {
            return Err("deployed_app_route_denied".into());
        }
        Ok(parsed)
    }

    async fn forward_once(
        &self,
        session: &bridge::Session,
        req_method: reqwest::Method,
        url: Url,
        access_token: &str,
        req_headers: &[(String, Vec<u8>)],
        body: Vec<u8>,
    ) -> Result<(ProxyReply, bool), String> {
        let mut builder = session
            .client
            .request(req_method, url)
            .bearer_auth(access_token)
            .header("X-CloudHelm-Api-Schema", security::API_SCHEMA);

        if let Some(ref svc) = self.service {
            builder = builder.header("X-CloudHelm-App-Service", svc);
        }
        if let Some(port) = self.port {
            builder = builder.header("X-CloudHelm-App-Port", port.to_string());
        }

        for (name, value) in req_headers {
            let lower = name.to_ascii_lowercase();
            if lower == "authorization" {
                if let Ok(val) = HeaderValue::from_bytes(value) {
                    builder = builder.header("X-CloudHelm-App-Authorization", val);
                }
                continue;
            }
            if is_hop_or_blocked_request_header(&lower) {
                continue;
            }
            if let (Ok(hname), Ok(hval)) = (
                HeaderName::from_bytes(lower.as_bytes()),
                HeaderValue::from_bytes(value),
            ) {
                builder = builder.header(hname, hval);
            }
        }

        if !body.is_empty() {
            builder = builder.body(body);
        }

        let mut response = builder.send().await.map_err(|_| "hub_unreachable")?;
        if response
            .headers()
            .get("x-cloudhelm-api-schema")
            .and_then(|v| v.to_str().ok())
            != Some(security::API_SCHEMA)
        {
            return Err("api_schema_not_supported".into());
        }

        let status = response.status().as_u16();
        let raw_response_headers = response.headers().clone();
        let mut connection_nominated = HashSet::new();
        for conn in raw_response_headers.get_all(reqwest::header::CONNECTION) {
            if let Ok(text) = conn.to_str() {
                for token in text.split(',') {
                    let trimmed = token.trim().to_ascii_lowercase();
                    if !trimmed.is_empty() {
                        connection_nominated.insert(trimmed);
                    }
                }
            }
        }

        let mut headers = Vec::new();
        let mut cache_controls: Vec<Vec<u8>> = Vec::new();
        for (name, value) in &raw_response_headers {
            let lower = name.as_str().to_ascii_lowercase();
            if is_hop_or_blocked_response_header(&lower, &connection_nominated) {
                continue;
            }
            if lower == "cache-control" {
                cache_controls.push(value.as_bytes().to_vec());
                continue;
            }
            if lower == "set-cookie" && set_cookie_has_domain_attr(value.as_bytes()) {
                continue;
            }
            if lower == "location" && !safe_location_header(value.as_bytes()) {
                continue;
            }
            headers.push((lower, value.as_bytes().to_vec()));
        }

        // Hub 中间件会在末尾统一追加 Cache-Control: no-store；若上游自带缓存头，优先保留上游策略。
        if cache_controls.len() > 1
            && cache_controls
                .last()
                .is_some_and(|v| v.eq_ignore_ascii_case(b"no-store"))
        {
            cache_controls.pop();
        }
        for cc in cache_controls {
            headers.push(("cache-control".into(), cc));
        }

        let mut bytes = Vec::new();
        while let Some(chunk) = response.chunk().await.map_err(|_| "deployed_app_unreachable")? {
            if bytes.len() + chunk.len() > MAX_RESPONSE_BYTES {
                return Err("deployed_app_response_too_large".into());
            }
            bytes.extend_from_slice(&chunk);
        }

        let hub_auth_401 = is_hub_auth_401(status, &raw_response_headers, &bytes);
        Ok((ProxyReply { status, headers, body: bytes }, hub_auth_401))
    }

    async fn forward(
        &self,
        method: &str,
        raw_path: &str,
        query: Option<&str>,
        req_headers: &[(String, Vec<u8>)],
        body: Vec<u8>,
    ) -> Result<ProxyReply, String> {
        if body.len() > MAX_REQUEST_BYTES {
            return Err("deployed_app_request_too_large".into());
        }
        let url = self.build_url(method, raw_path, query)?;
        let req_method = reqwest::Method::from_bytes(method.as_bytes())
            .map_err(|_| "deployed_app_route_denied")?;
        let hub_state = self.app.state::<bridge::HubState>();
        let session = self.session()?;
        let (access_token, token_version) = session
            .ensure_fresh_access_token(&self.app, &hub_state)
            .await?;

        let (reply, hub_auth_401) = self
            .forward_once(
                &session,
                req_method.clone(),
                url.clone(),
                &access_token,
                req_headers,
                body.clone(),
            )
            .await?;
        if hub_auth_401 {
            let refreshed_token = session
                .refresh_after_401(&self.app, &hub_state, token_version)
                .await?;
            let (retry_reply, _) = self
                .forward_once(
                    &session,
                    req_method,
                    url,
                    &refreshed_token,
                    req_headers,
                    body,
                )
                .await?;
            return Ok(retry_reply);
        }
        Ok(reply)
    }
}

#[tauri::command]
pub async fn deployed_app_open(
    window: WebviewWindow,
    app: AppHandle,
    generation: String,
    project_id: String,
    plan_id: String,
    service: Option<String>,
    port: Option<u16>,
) -> Result<(), String> {
    security::trusted(&window)?;
    if !cfg!(windows) {
        return Err("deployed_app_windows_required".into());
    }
    if !security::is_safe_segment(&project_id) || !security::is_safe_segment(&plan_id) {
        return Err("deployed_app_target_invalid".into());
    }
    if let Some(ref svc) = service {
        if !security::is_safe_segment(svc) {
            return Err("deployed_app_service_invalid".into());
        }
    }
    if port == Some(0) {
        return Err("deployed_app_target_invalid".into());
    }
    let scope = SCOPE.load(Ordering::Acquire);
    let base = bridge::selected_session(&app.state::<bridge::HubState>(), &generation)?.base;
    let mut endpoint_base = Url::parse(&base).map_err(|_| "hub_url_invalid")?;
    endpoint_base
        .path_segments_mut()
        .map_err(|_| "hub_url_invalid")?
        .extend([
            "api", "projects", &project_id, "deployment-plans", &plan_id, "application",
        ]);
    let target = Target {
        app: app.clone(),
        generation,
        scope,
        endpoint_base,
        service,
        port,
    };
    // 打开窗口前先做一次首页请求，校验权限、隧道和入口状态；首次导航直接复用此次响应。
    let page = target.forward("GET", "/", None, &[], Vec::new()).await?;
    if let Some(code) = extract_hub_error_code(&page) {
        return Err(code);
    }
    let (sender, mut receiver) = tauri::async_runtime::channel(1);
    app.run_on_main_thread(move || {
        let result = target.session().and_then(|_| open(target, page));
        let _ = sender.try_send(result);
    })
    .map_err(|_| "deployed_app_window_unavailable")?;
    receiver
        .recv()
        .await
        .ok_or_else(|| "deployed_app_window_unavailable".to_owned())?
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
        if label.starts_with("deployed-app-") {
            let _ = window.destroy();
        }
    }
}

#[cfg(not(windows))]
fn open(_: Target, _: ProxyReply) -> Result<(), String> {
    Err("deployed_app_windows_required".into())
}

#[cfg(windows)]
use platform::open;

#[cfg(windows)]
mod platform {
    use super::*;
    use std::{cell::RefCell, collections::HashMap, sync::Mutex};
    use tauri::{window::WindowBuilder, WindowEvent};
    use wry::{
        http::{
            header::{HeaderName as WryHeaderName, HeaderValue as WryHeaderValue},
            Request, Response,
        },
        NewWindowResponse, PermissionResponse, WebContext, WebView, WebViewBuilder,
        WebViewBuilderExtWindows, WebViewExtWindows,
    };

    static NEXT_WINDOW: AtomicU64 = AtomicU64::new(0);
    thread_local! {
        static VIEWS: RefCell<HashMap<String, (WebView, WebContext)>> = RefCell::new(HashMap::new());
    }

    fn build_response(result: Result<ProxyReply, String>) -> Response<Vec<u8>> {
        match result {
            Ok(reply) => {
                let mut builder = Response::builder().status(reply.status);
                for (name, value) in &reply.headers {
                    if let (Ok(hname), Ok(hval)) = (
                        WryHeaderName::from_bytes(name.as_bytes()),
                        WryHeaderValue::from_bytes(value),
                    ) {
                        builder = builder.header(hname, hval);
                    }
                }
                builder.body(reply.body).unwrap_or_default()
            }
            Err(code) => {
                let (status, message) = match code.as_str() {
                    "deployed_app_route_denied" => (403, "请求路径或来源被安全策略拦截。"),
                    "deployed_app_request_too_large" => (413, "请求体超过 32 MiB 上限。"),
                    "deployed_app_response_too_large" => (502, "应用响应内容过大，已拦截。"),
                    _ => (503, "无法访问应用，请返回桌面检查部署状态和访问权限。"),
                };
                Response::builder()
                    .status(status)
                    .header("Content-Type", "text/plain; charset=utf-8")
                    .header("Cache-Control", "no-store")
                    .header("X-Content-Type-Options", "nosniff")
                    .body(message.as_bytes().to_vec())
                    .unwrap_or_default()
            }
        }
    }

    async fn forward_request(target: Target, request: Request<Vec<u8>>) -> Result<ProxyReply, String> {
        let method = request.method().as_str().to_owned();
        let path = request.uri().path().to_owned();
        let query = request.uri().query().map(str::to_owned);
        let req_headers: Vec<(String, Vec<u8>)> = request
            .headers()
            .iter()
            .map(|(k, v)| (k.as_str().to_owned(), v.as_bytes().to_vec()))
            .collect();
        let body = request.into_body();
        target
            .forward(&method, &path, query.as_deref(), &req_headers, body)
            .await
    }

    fn same_origin_navigation(url: &str, origin: &str) -> bool {
        url == origin
            || url
                .strip_prefix(origin)
                .is_some_and(|rest| rest.starts_with('/') || rest.starts_with('?') || rest.starts_with('#'))
    }

    fn build(
        window: &tauri::Window,
        target: Target,
        page: ProxyReply,
    ) -> Result<(WebView, WebContext), String> {
        let origin = format!("https://{}.localhost", window.label());
        let start = format!("{origin}/");
        let nav_origin = origin.clone();
        let first = Mutex::new(Some(page));
        let titled = window.clone();
        let title_prefix = match (&target.service, target.port) {
            (Some(svc), Some(p)) => format!("CloudHelm · 已部署应用 ({svc}:{p})"),
            (Some(svc), None) => format!("CloudHelm · 已部署应用 ({svc})"),
            _ => "CloudHelm · 已部署应用".to_owned(),
        };
        let root = target
            .app
            .path()
            .app_local_data_dir()
            .map_err(|_| "deployed_app_window_unavailable")?;
        let mut context = WebContext::new(Some(root.join("deployed-apps")));
        // 使用独立隔离原点 + incognito 的 WebView2，无 Tauri IPC 与本地监听端口。
        let view = WebViewBuilder::new_with_web_context(&mut context)
            .with_incognito(true)
            .with_https_scheme(true)
            .with_asynchronous_custom_protocol(window.label().to_owned(), move |_, req, responder| {
                let uri = req.uri();
                if uri.authority().map(|s| s.as_str()) != Some("localhost")
                    || req
                        .headers()
                        .get("origin")
                        .is_some_and(|v| v.as_bytes() != origin.as_bytes())
                {
                    responder.respond(build_response(Err("deployed_app_route_denied".into())));
                    return;
                }
                if req.body().len() > MAX_REQUEST_BYTES {
                    responder.respond(build_response(Err("deployed_app_request_too_large".into())));
                    return;
                }
                if req.method() == "GET" && uri.path() == "/" && uri.query().is_none() {
                    if let Some(page) = first.lock().ok().and_then(|mut value| value.take()) {
                        responder.respond(build_response(Ok(page)));
                        return;
                    }
                }
                let target = target.clone();
                tauri::async_runtime::spawn(async move {
                    responder.respond(build_response(forward_request(target, req).await));
                });
            })
            .with_navigation_handler(move |url| same_origin_navigation(&url, &nav_origin))
            .with_document_title_changed_handler(move |title| {
                let _ = titled.set_title(&format!("{title_prefix} · {title}"));
            })
            .with_new_window_req_handler(|_, _| NewWindowResponse::Deny)
            .with_permission_handler(|_| PermissionResponse::Deny)
            .with_download_started_handler(|_, _| false)
            .with_drag_drop_handler(|_| true)
            .with_devtools(false)
            .with_default_context_menus(false)
            .with_browser_extensions_enabled(false)
            .build(window)
            .map_err(|_| "deployed_app_window_unavailable")?;
        unsafe {
            let settings = view
                .webview()
                .Settings()
                .map_err(|_| "deployed_app_isolation_unavailable")?;
            settings
                .SetIsWebMessageEnabled(false)
                .map_err(|_| "deployed_app_isolation_unavailable")?;
            settings
                .SetAreHostObjectsAllowed(false)
                .map_err(|_| "deployed_app_isolation_unavailable")?;
            settings
                .SetAreDefaultScriptDialogsEnabled(false)
                .map_err(|_| "deployed_app_isolation_unavailable")?;
        }
        view.load_url(&start)
            .map_err(|_| "deployed_app_window_unavailable")?;
        Ok((view, context))
    }

    pub(super) fn open(target: Target, page: ProxyReply) -> Result<(), String> {
        let label = format!("deployed-app-{}", NEXT_WINDOW.fetch_add(1, Ordering::Relaxed));
        let initial_title = match (&target.service, target.port) {
            (Some(svc), Some(p)) => format!("CloudHelm · 已部署应用 ({svc}:{p})"),
            (Some(svc), None) => format!("CloudHelm · 已部署应用 ({svc})"),
            _ => "CloudHelm · 已部署应用".to_owned(),
        };
        let window = WindowBuilder::new(&target.app, &label)
            .title(&initial_title)
            .inner_size(1100.0, 800.0)
            .visible(false)
            .build()
            .map_err(|_| "deployed_app_window_unavailable")?;
        let view = build(&window, target, page).inspect_err(|_| {
            let _ = window.destroy();
        })?;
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

#[cfg(test)]
mod tests {
    use super::{
        extract_hub_error_code, is_hub_auth_401, safe_location_header, set_cookie_has_domain_attr,
        ProxyReply,
    };
    use reqwest::header::{HeaderMap, HeaderValue, CONTENT_TYPE};

    #[test]
    fn distinguishes_hub_auth_401_from_upstream_app_401() {
        let mut json_headers = HeaderMap::new();
        json_headers.insert(CONTENT_TYPE, HeaderValue::from_static("application/json; charset=utf-8"));

        assert!(is_hub_auth_401(
            401,
            &json_headers,
            r#"{"code":"authentication_failed","message":"需要重新登录","hint":"请重试"}"#.as_bytes(),
        ));
        assert!(is_hub_auth_401(
            401,
            &json_headers,
            br#"{"code":"authentication_required"}"#,
        ));

        // 上游业务应用自身的 401（非 Hub 鉴权失败）不得误触发 Hub 刷新
        assert!(!is_hub_auth_401(
            401,
            &json_headers,
            br#"{"error":"invalid_jwt","message":"app login expired"}"#,
        ));
        assert!(!is_hub_auth_401(
            401,
            &json_headers,
            br#"{"code":"authentication_failed","extra_upstream_field":true}"#,
        ));
        assert!(!is_hub_auth_401(
            403,
            &json_headers,
            br#"{"code":"authentication_failed"}"#,
        ));

        let mut html_headers = HeaderMap::new();
        html_headers.insert(CONTENT_TYPE, HeaderValue::from_static("text/html; charset=utf-8"));
        assert!(!is_hub_auth_401(401, &html_headers, b"<h1>401 Unauthorized</h1>"));
    }

    #[test]
    fn distinguishes_hub_error_json_from_upstream_responses() {
        let hub_err = ProxyReply {
            status: 409,
            headers: vec![("content-type".into(), b"application/json; charset=utf-8".to_vec())],
            body: br#"{"code":"deployed_app_not_current"}"#.to_vec(),
        };
        assert_eq!(extract_hub_error_code(&hub_err).as_deref(), Some("deployed_app_not_current"));

        let upstream_html_404 = ProxyReply {
            status: 404,
            headers: vec![("content-type".into(), b"text/html; charset=utf-8".to_vec())],
            body: b"<h1>Not Found</h1>".to_vec(),
        };
        assert_eq!(extract_hub_error_code(&upstream_html_404), None);

        let upstream_json_ok = ProxyReply {
            status: 200,
            headers: vec![("content-type".into(), b"application/json".to_vec())],
            body: br#"{"code":"ok"}"#.to_vec(),
        };
        assert_eq!(extract_hub_error_code(&upstream_json_ok), None);

        let upstream_json_400 = ProxyReply {
            status: 400,
            headers: vec![("content-type".into(), b"application/json".to_vec())],
            body: br#"{"code":"bad_input","detail":"missing field"}"#.to_vec(),
        };
        assert_eq!(extract_hub_error_code(&upstream_json_400), None);
    }

    #[test]
    fn validates_location_and_cookie_safety() {
        assert!(safe_location_header(b"/login?next=%2Fhome"));
        assert!(safe_location_header(b"https://example.com/callback"));
        assert!(!safe_location_header(b"//evil.example/path"));
        assert!(!safe_location_header(b"javascript:alert(1)"));
        assert!(!safe_location_header(b"/bad\r\nheader"));

        assert!(!set_cookie_has_domain_attr(b"sid=abc; Path=/; HttpOnly; SameSite=Lax"));
        assert!(set_cookie_has_domain_attr(b"sid=abc; Domain=example.com; Path=/"));
    }
}
