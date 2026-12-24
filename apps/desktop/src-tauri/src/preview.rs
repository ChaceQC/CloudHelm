use crate::{bridge, security};
use reqwest::Url;
use serde::Deserialize;
use std::time::Duration;
use tauri::{AppHandle, State, WebviewWindow};

#[cfg(windows)]
#[path = "preview_windows.rs"]
mod platform;

#[derive(Deserialize)]
struct PreviewEntry {
    entry_origin: String,
}

#[derive(Deserialize)]
struct Environment {
    environment_id: String,
    state: String,
    management_start_url: Option<String>,
    entry_origin: Option<String>,
    #[serde(default)]
    entries: Vec<PreviewEntry>,
    client_route: Option<String>,
}

pub(crate) type OriginKey = (String, String, u16);

#[derive(Clone)]
pub struct Target {
    pub management: Url,
    pub allowed_instances: Vec<Url>,
}

#[derive(Default)]
pub(crate) struct NavState {
    pub entered: bool,
    pub oauth_origin: Option<OriginKey>,
}

pub(crate) fn is_local_dev_host(host: &str) -> bool {
    let lower = host.to_ascii_lowercase();
    lower == "localhost" || lower.ends_with(".localhost") || lower == "127.0.0.1"
}

pub(crate) fn origin_key(url: &Url) -> Option<OriginKey> {
    let scheme = match url.scheme() {
        "https" | "wss" => "https",
        "http" | "ws" => "http",
        _ => return None,
    };
    let host = url.host_str()?.to_ascii_lowercase();
    let port = url.port_or_known_default()?;
    Some((scheme.to_owned(), host, port))
}

fn is_allowed_http_scheme(url: &Url) -> bool {
    match url.scheme() {
        "https" => url.host_str().is_some(),
        "http" => url.host_str().is_some_and(is_local_dev_host),
        _ => false,
    }
}

fn is_allowed_resource_scheme(url: &Url) -> bool {
    match url.scheme() {
        "https" | "wss" => url.host_str().is_some(),
        "http" | "ws" => url.host_str().is_some_and(is_local_dev_host),
        _ => false,
    }
}

pub(crate) fn has_forbidden_url_secret(url: &Url) -> bool {
    if !url.username().is_empty() || url.password().is_some() {
        return true;
    }
    const FORBIDDEN_KEYS: &[&str] = &[
        "ticket", "preview_ticket", "cloudhelm_ticket", "__cloudhelm_ticket",
        "session_cookie", "session_token", "access_token", "id_token",
        "refresh_token", "api_key", "password", "credential", "authorization", "bearer",
    ];
    for (key, _) in url.query_pairs() {
        let lower = key.to_ascii_lowercase();
        if FORBIDDEN_KEYS.contains(&lower.as_str()) {
            return true;
        }
    }
    if let Some(fragment) = url.fragment() {
        let lower = fragment.to_ascii_lowercase();
        for key in FORBIDDEN_KEYS {
            if lower.contains(&format!("{key}=")) {
                return true;
            }
        }
    }
    false
}

fn host_matches_environment(host: &str, environment_id: &str) -> bool {
    let lower = host.to_ascii_lowercase();
    if lower == "localhost" || lower == "127.0.0.1" {
        return true;
    }
    let id = environment_id.to_ascii_lowercase();
    lower.starts_with(&format!("{id}."))
        || lower.starts_with(&format!("{id}-"))
        || lower.contains(&format!("-{id}."))
}

fn validate_instance_origin(raw: &str, environment_id: &str, management_origin: &OriginKey) -> Result<Url, &'static str> {
    let invalid = "preview_route_unavailable";
    let url = Url::parse(raw).map_err(|_| invalid)?;
    if url.path() != "/" || url.query().is_some() || url.fragment().is_some()
        || !url.username().is_empty() || url.password().is_some()
        || !is_allowed_http_scheme(&url)
    {
        return Err(invalid);
    }
    let host = url.host_str().ok_or(invalid)?;
    if !host_matches_environment(host, environment_id) {
        return Err(invalid);
    }
    let key = origin_key(&url).ok_or(invalid)?;
    if &key == management_origin {
        return Err(invalid);
    }
    Ok(url)
}

impl Target {
    pub(crate) fn matches_instance_http(&self, url: &Url) -> bool {
        if !is_allowed_http_scheme(url) {
            return false;
        }
        let Some(key) = origin_key(url) else { return false; };
        self.allowed_instances.iter().any(|item| origin_key(item).as_ref() == Some(&key))
    }

    pub(crate) fn matches_instance_any(&self, url: &Url) -> bool {
        if !is_allowed_resource_scheme(url) {
            return false;
        }
        let Some(key) = origin_key(url) else { return false; };
        self.allowed_instances.iter().any(|item| origin_key(item).as_ref() == Some(&key))
    }
}

pub(crate) fn is_oauth_url(url: &Url) -> bool {
    if !is_allowed_http_scheme(url) {
        return false;
    }
    let path = url.path().to_ascii_lowercase();
    let oauth_path = ["/oauth", "/authorize", "/login/oauth", "/auth/", "/oidc", "/saml", "/sso", "/realms/", "/consent"]
        .iter()
        .any(|segment| path.contains(segment));
    if oauth_path {
        return true;
    }
    let (mut has_client_id, mut has_oauth_param) = (false, false);
    for (key, _) in url.query_pairs() {
        match key.to_ascii_lowercase().as_str() {
            "client_id" => has_client_id = true,
            "redirect_uri" | "response_type" => has_oauth_param = true,
            _ => {}
        }
    }
    has_client_id && has_oauth_param
}

pub(crate) fn allow_navigation(target: &Target, state: &mut NavState, raw_url: &str) -> bool {
    let Ok(url) = Url::parse(raw_url) else { return false; };
    if has_forbidden_url_secret(&url) || !is_allowed_http_scheme(&url) {
        return false;
    }
    let Some(key) = origin_key(&url) else { return false; };
    let management_key = origin_key(&target.management);
    if !state.entered {
        if url == target.management {
            return true;
        }
        return target.matches_instance_http(&url)
            && url.path() == "/__cloudhelm/redeem"
            && url.query().is_none()
            && url.fragment().is_none();
    }
    if management_key.as_ref() == Some(&key) {
        return false;
    }
    if target.matches_instance_http(&url) {
        state.oauth_origin = None;
        return true;
    }
    if is_oauth_url(&url) || state.oauth_origin.as_ref() == Some(&key) {
        state.oauth_origin = Some(key);
        return true;
    }
    false
}

pub(crate) fn allow_resource(target: &Target, state: &mut NavState, raw_url: &str, method: &str) -> bool {
    let Ok(url) = Url::parse(raw_url) else { return false; };
    if has_forbidden_url_secret(&url) || !is_allowed_resource_scheme(&url) {
        return false;
    }
    let Some(key) = origin_key(&url) else { return false; };
    let management_key = origin_key(&target.management);
    if !state.entered {
        if matches!(url.scheme(), "ws" | "wss") {
            return false;
        }
        if target.matches_instance_http(&url)
            && url.path() == "/__cloudhelm/redeem"
            && url.query().is_none()
            && url.fragment().is_none()
            && method == "POST"
        {
            // Even a failed or lost exchange requires closing and authenticating in a new container.
            state.entered = true;
            return true;
        }
        if management_key.as_ref() != Some(&key) || url.query().is_some() || url.fragment().is_some() {
            return false;
        }
        let id = target.management.path().trim_start_matches("/preview/start/");
        let revoke = url.path().strip_prefix("/api/preview-authorizations/")
            .and_then(|path| path.strip_suffix("/revoke"))
            .is_some_and(|id| !id.is_empty() && !id.contains('/'));
        return (method == "GET" && (url == target.management
            || url.path() == format!("/api/preview-environments/{id}/access-request")))
            || (method == "POST" && (url.path() == format!("/api/preview-environments/{id}/access") || revoke));
    }
    if management_key.as_ref() == Some(&key) {
        return false;
    }
    if target.matches_instance_any(&url) {
        return true;
    }
    if matches!(url.scheme(), "ws" | "wss") {
        return false;
    }
    if state.oauth_origin.as_ref() == Some(&key) {
        return true;
    }
    if method == "GET" && is_oauth_url(&url) {
        state.oauth_origin = Some(key);
        return true;
    }
    false
}

fn target(environment: Environment, environment_id: &str) -> Result<Target, String> {
    let invalid = "preview_route_unavailable";
    if environment.environment_id != environment_id || environment.state != "ready" {
        return Err(invalid.into());
    }
    let route = environment.client_route.as_deref();
    if !matches!(route, Some("tauri_windows_webview2") | Some("local_dev_browser")) {
        return Err(invalid.into());
    }
    let management = Url::parse(environment.management_start_url.as_deref().ok_or(invalid)?)
        .map_err(|_| invalid)?;
    if management.path() != format!("/preview/start/{environment_id}")
        || management.query().is_some() || management.fragment().is_some()
        || !management.username().is_empty() || management.password().is_some()
        || !is_allowed_http_scheme(&management)
    {
        return Err(invalid.into());
    }
    let management_origin = origin_key(&management).ok_or(invalid)?;
    let instance = validate_instance_origin(
        environment.entry_origin.as_deref().ok_or(invalid)?,
        environment_id,
        &management_origin,
    )?;
    if route == Some("local_dev_browser")
        && (!management.host_str().is_some_and(is_local_dev_host)
            || !instance.host_str().is_some_and(is_local_dev_host))
    {
        return Err(invalid.into());
    }
    let mut allowed_instances = vec![instance.clone()];
    for entry in environment.entries {
        let extra = validate_instance_origin(&entry.entry_origin, environment_id, &management_origin)?;
        if route == Some("local_dev_browser") && !extra.host_str().is_some_and(is_local_dev_host) {
            return Err(invalid.into());
        }
        let extra_key = origin_key(&extra);
        if !allowed_instances.iter().any(|existing| origin_key(existing) == extra_key) {
            allowed_instances.push(extra);
        }
    }
    Ok(Target { management, allowed_instances })
}

// Only public, current Hub metadata crosses this boundary. The WebView authenticates itself.
#[tauri::command]
pub async fn preview_open(window: WebviewWindow, app: AppHandle, state: State<'_, bridge::HubState>,
                          generation: String, environment_id: String) -> Result<String, String> {
    security::trusted(&window)?;
    if !cfg!(windows) { return Err("preview_platform_unsupported".into()); }
    if environment_id.is_empty() || environment_id.len() > 160
        || !environment_id.bytes().all(|c| c.is_ascii_alphanumeric() || b"_-.:".contains(&c)) {
        return Err("preview_environment_invalid".into());
    }
    let session = bridge::selected_session(&state, &generation)?;
    let reply = bridge::bounded_reply(session.client.get(format!(
        "{}/api/preview-environments/{environment_id}?for_open=true", session.base))
        .bearer_auth(&session.token).header("X-CloudHelm-Api-Schema", security::API_SCHEMA)
        .timeout(Duration::from_secs(15)).send().await.map_err(|_| "hub_unreachable")?).await?;
    if reply.status != 200 { return Err("preview_route_unavailable".into()); }
    let target = target(serde_json::from_value(reply.body).map_err(|_| "response_schema_invalid")?,
        &environment_id)?;
    let (sender, mut receiver) = tauri::async_runtime::channel(1);
    let handle = app.clone();
    app.run_on_main_thread(move || {
        use tauri::Manager;
        let result = bridge::selected_session(&handle.state::<bridge::HubState>(), &generation)
            .and_then(|_| open(&handle, target));
        let _ = sender.try_send(result);
    }).map_err(|_| "preview_window_unavailable")?;
    receiver.recv().await.ok_or_else(|| "preview_window_unavailable".to_owned())?
}

#[cfg(windows)]
fn open(app: &AppHandle, target: Target) -> Result<String, String> { platform::open(app, target) }

#[cfg(not(windows))]
fn open(_app: &AppHandle, _target: Target) -> Result<String, String> {
    Err("preview_platform_unsupported".into())
}

#[tauri::command]
pub fn preview_close(window: WebviewWindow, app: AppHandle, label: String) -> Result<(), String> {
    security::trusted(&window)?;
    #[cfg(windows)]
    {
        app.clone().run_on_main_thread(move || platform::close(&app, &label))
            .map_err(|_| "preview_window_unavailable")?;
    }
    Ok(())
}

#[tauri::command]
pub fn preview_close_all(window: WebviewWindow, app: AppHandle) -> Result<(), String> {
    security::trusted(&window)?;
    #[cfg(windows)]
    {
        app.clone().run_on_main_thread(move || platform::close_all(&app))
            .map_err(|_| "preview_window_unavailable")?;
    }
    Ok(())
}

pub fn shutdown(app: &AppHandle) {
    #[cfg(windows)]
    platform::shutdown(app);
}

#[cfg(test)]
mod tests {
    use super::{allow_navigation, allow_resource, target, Environment, NavState, PreviewEntry};

    fn make_https_env(port: &str, extra_entries: Vec<&str>) -> Environment {
        Environment {
            environment_id: "env1".into(),
            state: "ready".into(),
            management_start_url: Some(format!("https://hub.example.test{port}/preview/start/env1")),
            entry_origin: Some(format!("https://env1.preview.example.test{port}")),
            entries: extra_entries
                .into_iter()
                .map(|origin| PreviewEntry { entry_origin: origin.into() })
                .collect(),
            client_route: Some("tauri_windows_webview2".into()),
        }
    }

    #[test]
    fn allows_custom_https_port_wss_multi_entry_and_oauth() {
        let env = make_https_env(":8443", vec![
            "https://env1.preview.example.test:8443",
            "https://api-env1.preview.example.test:8443",
        ]);
        let tgt = target(env, "env1").expect("custom port 8443 should be accepted");
        assert_eq!(tgt.allowed_instances.len(), 2);

        let mut state = NavState::default();
        assert!(allow_navigation(&tgt, &mut state, "https://hub.example.test:8443/preview/start/env1"));
        assert!(allow_resource(&tgt, &mut state, "https://hub.example.test:8443/api/preview-environments/env1/access", "POST"));
        assert!(!allow_resource(&tgt, &mut state, "wss://env1.preview.example.test:8443/ws", "GET"));

        // Exchange via POST /__cloudhelm/redeem transitions to entered state
        assert!(allow_resource(&tgt, &mut state, "https://env1.preview.example.test:8443/__cloudhelm/redeem", "POST"));
        assert!(state.entered);

        // Management origin must be blocked after entering preview
        assert!(!allow_navigation(&tgt, &mut state, "https://hub.example.test:8443/preview/start/env1"));
        assert!(!allow_resource(&tgt, &mut state, "https://hub.example.test:8443/api/preview-environments/env1/access", "POST"));

        // Same-environment multi-entry switching and wss:// on custom port are allowed
        assert!(allow_navigation(&tgt, &mut state, "https://api-env1.preview.example.test:8443/docs"));
        assert!(allow_resource(&tgt, &mut state, "https://api-env1.preview.example.test:8443/openapi.json", "GET"));
        assert!(allow_resource(&tgt, &mut state, "wss://env1.preview.example.test:8443/ws", "GET"));
        assert!(allow_resource(&tgt, &mut state, "wss://api-env1.preview.example.test:8443/stream", "GET"));

        // Plain ws:// or http:// on non-localhost domain must be denied
        assert!(!allow_resource(&tgt, &mut state, "ws://env1.preview.example.test:8443/ws", "GET"));
        assert!(!allow_resource(&tgt, &mut state, "http://env1.preview.example.test:8443/", "GET"));

        // Unrelated cross-origin requests are blocked
        assert!(!allow_navigation(&tgt, &mut state, "https://evil.example.test/phish"));
        assert!(!allow_resource(&tgt, &mut state, "https://evil.example.test/steal", "POST"));

        // Legitimate cross-origin OAuth flow is allowed and cleared upon returning to preview
        assert!(allow_navigation(
            &tgt, &mut state,
            "https://github.com/login/oauth/authorize?client_id=abc&redirect_uri=https%3A%2F%2Fenv1.preview.example.test%3A8443%2Fcb",
        ));
        assert!(allow_resource(&tgt, &mut state, "https://github.com/assets/login.css", "GET"));
        assert!(allow_navigation(&tgt, &mut state, "https://env1.preview.example.test:8443/cb?code=123&state=ok"));
        assert!(!allow_resource(&tgt, &mut state, "https://github.com/assets/login.css", "GET"));
    }

    #[test]
    fn allows_local_dev_loopback_http_and_ws_while_blocking_remote_http() {
        let env = Environment {
            environment_id: "env1".into(),
            state: "ready".into(),
            management_start_url: Some("http://127.0.0.1:19080/preview/start/env1".into()),
            entry_origin: Some("http://env1.localhost:3000".into()),
            entries: vec![PreviewEntry { entry_origin: "http://api-env1.localhost:8000".into() }],
            client_route: Some("local_dev_browser".into()),
        };
        let tgt = target(env, "env1").expect("local_dev_browser loopback origins should be accepted");
        let mut state = NavState { entered: true, oauth_origin: None };

        assert!(allow_navigation(&tgt, &mut state, "http://env1.localhost:3000/dashboard"));
        assert!(allow_navigation(&tgt, &mut state, "http://api-env1.localhost:8000/docs"));
        assert!(allow_resource(&tgt, &mut state, "ws://env1.localhost:3000/hmr", "GET"));
        assert!(allow_resource(&tgt, &mut state, "ws://api-env1.localhost:8000/ws", "GET"));
        assert!(!allow_resource(&tgt, &mut state, "http://127.0.0.1:19080/api/auth/me", "GET"));

        // Non-local http must always be rejected
        let remote_http = Environment {
            environment_id: "env1".into(),
            state: "ready".into(),
            management_start_url: Some("https://hub.example.test/preview/start/env1".into()),
            entry_origin: Some("http://env1.preview.example.test:8080".into()),
            entries: vec![],
            client_route: Some("tauri_windows_webview2".into()),
        };
        assert!(target(remote_http, "env1").is_err());
    }

    #[test]
    fn rejects_url_tickets_and_credentials_everywhere() {
        let env = make_https_env(":8443", vec![]);
        let tgt = target(env, "env1").unwrap();
        let mut state = NavState { entered: true, oauth_origin: None };

        assert!(!allow_navigation(&tgt, &mut state, "https://user:pass@env1.preview.example.test:8443/"));
        assert!(!allow_navigation(&tgt, &mut state, "https://env1.preview.example.test:8443/?ticket=secret123"));
        assert!(!allow_navigation(&tgt, &mut state, "https://env1.preview.example.test:8443/#access_token=tok"));
        assert!(!allow_resource(&tgt, &mut state, "https://env1.preview.example.test:8443/api?preview_ticket=abc", "GET"));

        let mut pre_enter = NavState::default();
        assert!(!allow_navigation(&tgt, &mut pre_enter, "https://env1.preview.example.test:8443/__cloudhelm/redeem?ticket=abc"));
        assert!(!allow_resource(&tgt, &mut pre_enter, "https://env1.preview.example.test:8443/__cloudhelm/redeem?x=1", "POST"));
    }
}
