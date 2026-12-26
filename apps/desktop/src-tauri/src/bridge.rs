use crate::security::{self, API_SCHEMA, MAX_BYTES};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{sync::Mutex, time::Duration};
use tauri::{AppHandle, Manager, State, WebviewWindow};

#[derive(Clone)]
pub struct Session {
    pub base: String,
    pub client: reqwest::Client,
    pub generation: String,
    pub account: String,
    pub token: String,
}

#[derive(Default)]
pub struct SessionState { pub generation: u64, pub current: Option<Session> }

#[derive(Default)]
pub struct HubState {
    pub session: Mutex<SessionState>,
    pub stream: Mutex<Option<(String, tauri::async_runtime::JoinHandle<()>)>>,
    pub agent_stream: Mutex<Option<(String, tauri::async_runtime::JoinHandle<()>)>>,
    pub service_logs_stream: Mutex<Option<(String, tauri::async_runtime::JoinHandle<()>)>>,
}

#[derive(Clone, Deserialize, Serialize)]
pub struct Reply { pub status: u16, pub body: Value }

#[derive(Serialize)]
pub struct CommandReceipt {
    command_id: String,
    idempotency_key: String,
    status: u16,
    result: Value,
}

#[derive(Serialize)]
pub struct CommandRejection {
    idempotency_key: String,
    status: u16,
    code: String,
    result: Value,
}

#[derive(Serialize)]
#[serde(untagged)]
pub enum HubReply {
    Confirmed { receipt: CommandReceipt },
    Rejected { rejection: CommandRejection },
    Unconfirmed { status: u16, body: Value, receipt: () },
}

#[derive(Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct HubRequest {
    pub method: String,
    pub route: String,
    pub body: Option<Value>,
    pub idempotency_key: Option<String>,
}

#[derive(Serialize)]
pub struct Connected { identity: Value, generation: String }

pub fn selected_session(state: &HubState, generation: &str) -> Result<Session, String> {
    let guard = state.session.lock().map_err(|_| "session_unavailable")?;
    let value = guard.current.as_ref().ok_or("session_changed")?;
    if value.generation != generation { return Err("session_changed".into()); }
    Ok(value.clone())
}

// 所有流替换、清理和连接切换按相同顺序加锁，避免死锁。
pub fn replace_stream(
    state: &HubState,
    generation: &str,
    subscription_id: String,
    handle: tauri::async_runtime::JoinHandle<()>,
) -> Result<(), String> {
    let guard = state.session.lock().map_err(|_| "session_unavailable")?;
    if guard.current.as_ref().map(|s| s.generation.as_str()) != Some(generation) {
        handle.abort();
        return Err("session_changed".into());
    }
    let mut stream = state.stream.lock().map_err(|_| "session_unavailable")?;
    if let Some((_, previous)) = stream.replace((subscription_id, handle)) { previous.abort(); }
    Ok(())
}

pub fn clear_stream(state: &HubState, subscription_id: Option<&str>) -> Result<(), String> {
    let _guard = state.session.lock().map_err(|_| "session_unavailable")?;
    clear_named_stream(&state.stream, subscription_id)
}

fn clear_named_stream(
    slot: &Mutex<Option<(String, tauri::async_runtime::JoinHandle<()>)>>,
    subscription_id: Option<&str>,
) -> Result<(), String> {
    let mut stream = slot.lock().map_err(|_| "session_unavailable")?;
    let should_clear = match (subscription_id, stream.as_ref()) {
        (None, Some(_)) => true,
        (Some(target), Some((current_id, _))) => current_id == target,
        _ => false,
    };
    if should_clear {
        if let Some((_, previous)) = stream.take() {
            previous.abort();
        }
    }
    Ok(())
}

pub fn replace_agent_stream(
    state: &HubState,
    generation: &str,
    subscription_id: String,
    handle: tauri::async_runtime::JoinHandle<()>,
) -> Result<(), String> {
    let guard = state.session.lock().map_err(|_| "session_unavailable")?;
    if guard.current.as_ref().map(|s| s.generation.as_str()) != Some(generation) {
        handle.abort();
        return Err("session_changed".into());
    }
    let mut stream = state.agent_stream.lock().map_err(|_| "session_unavailable")?;
    if let Some((_, previous)) = stream.replace((subscription_id, handle)) { previous.abort(); }
    Ok(())
}

pub fn clear_agent_stream(state: &HubState, subscription_id: Option<&str>) -> Result<(), String> {
    let _guard = state.session.lock().map_err(|_| "session_unavailable")?;
    clear_named_stream(&state.agent_stream, subscription_id)
}

pub fn replace_service_logs_stream(
    state: &HubState,
    generation: &str,
    subscription_id: String,
    handle: tauri::async_runtime::JoinHandle<()>,
) -> Result<(), String> {
    let guard = state.session.lock().map_err(|_| "session_unavailable")?;
    if guard.current.as_ref().map(|s| s.generation.as_str()) != Some(generation) {
        handle.abort();
        return Err("session_changed".into());
    }
    let mut stream = state.service_logs_stream.lock().map_err(|_| "session_unavailable")?;
    if let Some((_, previous)) = stream.replace((subscription_id, handle)) { previous.abort(); }
    Ok(())
}

pub fn clear_service_logs_stream(state: &HubState, subscription_id: Option<&str>) -> Result<(), String> {
    let _guard = state.session.lock().map_err(|_| "session_unavailable")?;
    clear_named_stream(&state.service_logs_stream, subscription_id)
}

fn validate_external_url(url: &str) -> Result<reqwest::Url, String> {
    if url.is_empty()
        || url.len() > 4096
        || url.chars().any(|c| c.is_control() || c.is_whitespace())
    {
        return Err("external_url_invalid".into());
    }
    let Some((scheme_raw, after_scheme)) = url.split_once("://") else {
        return Err("external_url_scheme_not_allowed".into());
    };
    if !scheme_raw.eq_ignore_ascii_case("http") && !scheme_raw.eq_ignore_ascii_case("https") {
        return Err("external_url_scheme_not_allowed".into());
    }
    if after_scheme.is_empty() || after_scheme.starts_with(['/', '\\', '?', '#']) {
        return Err("external_url_invalid".into());
    }
    let parsed = reqwest::Url::parse(url).map_err(|_| "external_url_invalid")?;
    if !matches!(parsed.scheme(), "http" | "https") {
        return Err("external_url_scheme_not_allowed".into());
    }
    match parsed.host_str() {
        Some(host) if !host.is_empty() => Ok(parsed),
        _ => Err("external_url_invalid".into()),
    }
}

#[tauri::command]
pub fn open_external_url(window: WebviewWindow, url: String) -> Result<(), String> {
    security::trusted(&window)?;
    let parsed = validate_external_url(&url)?;
    #[cfg(target_os = "windows")]
    let mut cmd = {
        let mut c = std::process::Command::new("rundll32");
        c.args(["url.dll,FileProtocolHandler", parsed.as_str()]);
        c
    };
    #[cfg(target_os = "macos")]
    let mut cmd = {
        let mut c = std::process::Command::new("open");
        c.arg(parsed.as_str());
        c
    };
    #[cfg(all(unix, not(target_os = "macos")))]
    let mut cmd = {
        let mut c = std::process::Command::new("xdg-open");
        c.arg(parsed.as_str());
        c
    };
    cmd.spawn().map_err(|_| "external_url_open_failed".to_owned())?;
    Ok(())
}

fn parse_window_theme(theme: &str) -> Result<tauri::Theme, String> {
    match theme {
        "dark" => Ok(tauri::Theme::Dark),
        "light" => Ok(tauri::Theme::Light),
        _ => Err("invalid_theme".into()),
    }
}

#[tauri::command]
pub fn set_window_theme(window: WebviewWindow, theme: String) -> Result<(), String> {
    security::trusted(&window)?;
    let parsed = parse_window_theme(&theme)?;
    window.set_theme(Some(parsed)).map_err(|_| "window_theme_update_failed".to_owned())?;
    Ok(())
}

pub async fn bounded_reply(response: reqwest::Response) -> Result<Reply, String> {
    bounded_reply_with_mode(response, false).await
}

async fn bounded_reply_with_mode(mut response: reqwest::Response, allow_markdown: bool) -> Result<Reply, String> {
    let status = response.status().as_u16();
    let schema = response.headers().get("x-cloudhelm-api-schema").and_then(|v| v.to_str().ok());
    if schema.is_none() && matches!(status, 502 | 503 | 504) {
        return Err("hub_unreachable".into());
    }
    if schema != Some(API_SCHEMA) {
        return Err("api_schema_not_supported".into());
    }
    let is_markdown = allow_markdown && status == 200 && response.headers()
        .get(reqwest::header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .map(|v| v.split(';').next().unwrap_or("").trim().eq_ignore_ascii_case("text/markdown"))
        .unwrap_or(false);
    let mut bytes = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|_| "response_unconfirmed")? {
        if bytes.len() + chunk.len() > MAX_BYTES { return Err("response_too_large".into()); }
        bytes.extend_from_slice(&chunk);
    }
    let body: Value = if is_markdown {
        let text = String::from_utf8(bytes).map_err(|_| "response_schema_invalid")?;
        serde_json::json!({ "markdown": text })
    } else {
        serde_json::from_slice(&bytes).map_err(|_| "response_schema_invalid")?
    };
    Ok(Reply { status, body })
}

// A separate, serialized transition lets the UI invalidate an in-progress connect immediately.
#[tauri::command]
pub fn hub_transition(window: WebviewWindow, state: State<'_, HubState>, forget: bool) -> Result<String, String> {
    security::trusted(&window)?;
    crate::deployed_app::close_all(window.app_handle());
    let mut guard = state.session.lock().map_err(|_| "session_unavailable")?;
    guard.generation = guard.generation.checked_add(1).ok_or("session_unavailable")?;
    let current = guard.current.take();
    let mut stream = state.stream.lock().map_err(|_| "session_unavailable")?;
    if let Some((_, handle)) = stream.take() { handle.abort(); }
    let mut agent_stream = state.agent_stream.lock().map_err(|_| "session_unavailable")?;
    if let Some((_, handle)) = agent_stream.take() { handle.abort(); }
    let mut service_logs_stream = state.service_logs_stream.lock().map_err(|_| "session_unavailable")?;
    if let Some((_, handle)) = service_logs_stream.take() { handle.abort(); }
    if forget {
        if let Some(current) = current {
            security::entry(&current.base)?.delete_credential().map_err(|_| "credential_delete_failed")?;
        }
    }
    Ok(guard.generation.to_string())
}

#[tauri::command]
pub async fn hub_connect(window: WebviewWindow, state: State<'_, HubState>, generation: String,
                         base_url: String, import_credential: bool, dev_loopback: bool) -> Result<Connected, String> {
    security::trusted(&window)?;
    {
        let guard = state.session.lock().map_err(|_| "session_unavailable")?;
        if guard.generation.to_string() != generation || guard.current.is_some() {
            return Err("session_changed".into());
        }
    }
    let base = security::endpoint(&base_url, dev_loopback)?;
    let credential_base = base.clone();
    let token = tauri::async_runtime::spawn_blocking(move || {
        if import_credential { security::import_credential() } else { security::credential(&credential_base) }
    }).await.map_err(|_| "credential_store_unavailable")??;
    let client = security::client()?;
    let reply = bounded_reply(client.get(format!("{base}/api/auth/me"))
        .bearer_auth(&token).header("X-CloudHelm-Api-Schema", API_SCHEMA)
        .timeout(Duration::from_secs(15)).send().await.map_err(|_| "hub_unreachable")?).await?;
    if reply.status != 200 { return Err("authentication_failed".into()); }
    let user = reply.body.get("user_id").and_then(Value::as_str).filter(|s| !s.is_empty())
        .ok_or("response_schema_invalid")?;
    reply.body.get("session_id").and_then(Value::as_str).filter(|s| !s.is_empty())
        .ok_or("response_schema_invalid")?;
    let account = format!("{base}|{user}");
    let mut guard = state.session.lock().map_err(|_| "session_unavailable")?;
    if guard.generation.to_string() != generation || guard.current.is_some() {
        return Err("session_changed".into());
    }
    if import_credential {
        security::entry(&base)?.set_password(&token).map_err(|_| "credential_store_unavailable")?;
    }
    guard.current = Some(Session { base, client, generation: generation.clone(), account, token });
    Ok(Connected { identity: reply.body, generation })
}

enum ValidatedPost<'a> {
    None,
    Readonly(&'a Value),
    Command(&'a str, &'a Value),
}

fn validate_git_repository_url(value: &str) -> Result<(), String> {
    if value.len() < 3 || value.chars().count() > 1024 || value.starts_with('-')
        || value.contains(['\\', '?', '#']) || value.chars().any(|ch| ch.is_whitespace() || ch.is_control())
    {
        return Err("git_repository_url_invalid".into());
    }
    if let Some(rest) = value.strip_prefix("https://") {
        let authority = rest.split('/').next().unwrap_or_default();
        if authority.is_empty() || authority.contains('@')
            || value.match_indices('%').any(|(i, _)| !value.as_bytes().get(i + 1..i + 3)
                .is_some_and(|pair| pair.iter().all(u8::is_ascii_hexdigit)))
            || reqwest::Url::parse(value).is_err()
        {
            return Err("git_repository_url_invalid".into());
        }
        return Ok(());
    }
    if let Some(raw_rest) = value.strip_prefix("ssh://") {
        let raw_path = raw_rest.split_once('/').map(|(_, p)| p).unwrap_or_default();
        if raw_path.split('/').any(|seg| seg == "..") {
            return Err("git_repository_url_invalid".into());
        }
        let parsed = reqwest::Url::parse(value).map_err(|_| "git_repository_url_invalid")?;
        let host = parsed.host_str().unwrap_or_default();
        let user_ok = parsed.username().bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'));
        let path = parsed.path();
        if parsed.scheme() != "ssh" || parsed.password().is_some() || parsed.query().is_some()
            || parsed.fragment().is_some() || host.is_empty() || host.starts_with('-') || !user_ok
            || !path.starts_with('/') || path.trim_matches('/').is_empty()
            || path.split('/').any(|seg| seg == "..")
        {
            return Err("git_repository_url_invalid".into());
        }
        return Ok(());
    }
    if value.contains("://") {
        return Err("git_repository_url_invalid".into());
    }
    let Some((user, host_and_path)) = value.split_once('@') else {
        return Err("git_repository_url_invalid".into());
    };
    let Some((host, repo_path)) = host_and_path.split_once(':') else {
        return Err("git_repository_url_invalid".into());
    };
    let user_ok = !user.is_empty() && user.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'));
    let host_ok = if let Some(inner) = host.strip_prefix('[').and_then(|s| s.strip_suffix(']')) {
        !inner.is_empty() && inner.bytes().all(|b| b.is_ascii_hexdigit() || b == b':')
    } else {
        !host.is_empty()
            && host.bytes().next().is_some_and(|b| b.is_ascii_alphanumeric())
            && host.bytes().last().is_some_and(|b| b.is_ascii_alphanumeric())
            && host.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-'))
    };
    let path_ok = !repo_path.is_empty() && !repo_path.starts_with('-')
        && !repo_path.split('/').any(|seg| seg == "..")
        && repo_path.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'~' | b'/' | b'@' | b'+' | b'-'));
    if !(user_ok && host_ok && path_ok) {
        return Err("git_repository_url_invalid".into());
    }
    Ok(())
}

fn validate_secret_refs(slots: &Value) -> Result<(), String> {
    let refs = slots.as_object().ok_or("secret_reference_invalid")?;
    for value in refs.values() {
        let (path, version) = value
            .as_str()
            .and_then(|s| s.strip_prefix("secret://"))
            .and_then(|s| s.split_once("@v"))
            .ok_or("secret_reference_invalid")?;
        if path.is_empty()
            || version.is_empty()
            || !version.bytes().all(|b| b.is_ascii_digit())
            || !path.bytes().all(|b| b.is_ascii_alphanumeric() || b"._/-".contains(&b))
        {
            return Err("secret_reference_invalid".into());
        }
    }
    Ok(())
}

fn validate(request: &HubRequest) -> Result<ValidatedPost<'_>, String> {
    if !security::route_allowed(&request.method, &request.route) { return Err("route_not_allowed".into()); }
    if request.method == "GET" { return Ok(ValidatedPost::None); }
    if !matches!(request.method.as_str(), "POST" | "PATCH") {
        return Err("route_not_allowed".into());
    }
    let body = request.body.as_ref().ok_or("command_body_required")?;
    if serde_json::to_vec(body).map_err(|_| "command_invalid")?.len() > 65536 {
        return Err("command_too_large".into());
    }
    if security::is_readonly_post(&request.method, &request.route) {
        return Ok(ValidatedPost::Readonly(body));
    }
    let decoded = security::decode_route_parts(&request.route).ok_or("route_not_allowed")?;
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    if matches!(parts.as_slice(), ["", "api", "projects", _, "releases"]) {
        let map = body.as_object().ok_or("release_request_invalid")?;
        if map.keys().any(|k| !matches!(k.as_str(), "validation_operation_id" | "delivery_id")) {
            return Err("release_request_invalid".into());
        }
        map.get("validation_operation_id")
            .and_then(Value::as_str)
            .filter(|s| security::is_safe_segment(s))
            .ok_or("release_validation_operation_required")?;
        if let Some(delivery_val) = map.get("delivery_id").filter(|v| !v.is_null()) {
            delivery_val
                .as_str()
                .filter(|s| security::is_safe_segment(s))
                .ok_or("release_request_invalid")?;
        }
    }
    if matches!(parts.as_slice(), ["", "api", "projects", _, "environments", _, "configurations"]) {
        if let Some(slots) = body.get("configuration").and_then(|value| value.get("secret_refs")).filter(|v| !v.is_null()) {
            validate_secret_refs(slots)?;
        }
    }
    if matches!(parts.as_slice(), ["", "api", "projects", _, "environments", _, "rollbacks" | "prepare-deployment"]) {
        if let Some(slots) = body.get("secret_refs").filter(|v| !v.is_null()) {
            validate_secret_refs(slots)?;
        }
    }
    if matches!(parts.as_slice(), ["", "api", "projects", _, "repositories"]) {
        let source_kind = match body.get("source_kind") {
            None | Some(Value::Null) => "git_url",
            Some(Value::String(kind)) => kind.as_str(),
            Some(_) => return Err("source_import_request_invalid".into()),
        };
        match source_kind {
            "empty_repo" => {
                let has_repo = body.get("repository_url").is_some_and(|v| !v.is_null());
                let has_cred = body.get("credential_id").is_some_and(|v| !v.is_null());
                if has_repo || has_cred {
                    return Err("empty_repo_unexpected_remote_fields".into());
                }
            }
            "git_url" => {
                let value = body.get("repository_url").and_then(Value::as_str).ok_or("git_repository_url_invalid")?;
                validate_git_repository_url(value)?;
            }
            _ => return Err("source_import_request_invalid".into()),
        }
    }
    if matches!(
        parts.as_slice(),
        ["", "api", "projects", _, "repositories", _, "fetches" | "pushes" | "push-config"]
    ) {
        if let Some(raw_url) = body.get("repository_url").filter(|v| !v.is_null()) {
            let value = raw_url.as_str().ok_or("git_repository_url_invalid")?;
            validate_git_repository_url(value)?;
        }
    }
    let key = request.idempotency_key.as_deref().ok_or("idempotency_key_required")?;
    if key.is_empty() || key.len() > 160 || !key.bytes().all(|b| b.is_ascii_graphic()) {
        return Err("idempotency_key_invalid".into());
    }
    Ok(ValidatedPost::Command(key, body))
}

pub fn registered_command_id(reply: &Reply) -> Option<&str> {
    if !(200..500).contains(&reply.status) { return None; }
    // 环境重启和故障预算的审批响应同时含有原申请编号，审批要记到本次命令下。
    if reply.status == 200 {
        if reply.body["operation_id"].as_str().is_some_and(|id| id.starts_with("restart-"))
            || (reply.body["incident_id"].is_string() && reply.body["operation_id"].is_string())
        {
            return reply.body["approval_command_id"].as_str().filter(|id| !id.is_empty());
        }
        if reply.body["incident_id"].is_string() && reply.body["budget_id"].is_string() {
            return reply.body["decision_command_id"].as_str().filter(|id| !id.is_empty());
        }
    }
    reply.body.get("command_id").and_then(Value::as_str)
        .or_else(|| reply.body.pointer("/task/command_id").and_then(Value::as_str))
        .or_else(|| match reply.status {
            202 if reply.body["run_id"].is_string() => reply.body["analysis_id"].as_str()?.strip_prefix("analysis-"),
            201 if reply.body["analysis_id"].is_string() => reply.body["adoption_id"].as_str()?.strip_prefix("adoption-"),
            _ => None,
        })
        .or_else(|| {
            // 交还审批把登记的命令编号放在 Hub 确认记录中。
            if reply.status == 200 && reply.body.get("maintenance_id")?.is_string()
                && reply.body.pointer("/hub_confirmation_ref/kind")? == "approval"
            {
                return reply.body.pointer("/hub_confirmation_ref/object_id")?.as_str();
            }
            None
        })
        .or_else(|| if reply.status == 201 {
            reply.body.get("review_id").and_then(Value::as_str)
                .and_then(|id| id.strip_prefix("merge-review-"))
                .or_else(|| {
                    reply.body.pointer("/reference/object_id").and_then(Value::as_str)
                        .and_then(|_| reply.body.get("source_id").and_then(Value::as_str))
                })
        } else { None })
        .or_else(|| if (200..=202).contains(&reply.status) {
            if reply.body["restore_id"].is_string() {
                reply.body.get("operation_id").and_then(Value::as_str)
                    .or_else(|| reply.body.get("restore_id").and_then(Value::as_str))
            } else if reply.body["backup_id"].is_string() {
                reply.body.get("operation_id").and_then(Value::as_str)
                    .or_else(|| reply.body.get("backup_id").and_then(Value::as_str))
            } else if reply.body["deleted"].as_bool() == Some(true) {
                reply.body.get("channel_id").and_then(Value::as_str)
                    .or_else(|| reply.body.get("probe_key").and_then(Value::as_str))
            } else {
                None
            }
        } else { None })
        .filter(|id| !id.is_empty())
}

pub fn confirmed_rejection_code(reply: &Reply) -> Option<&str> {
    if !matches!(reply.status, 403 | 404 | 409 | 422) { return None; }
    let map = reply.body.as_object()?;
    if map.keys().any(|k| !matches!(k.as_str(), "code" | "blocking_object_ids")) { return None; }
    if let Some(ids) = map.get("blocking_object_ids") {
        let arr = ids.as_array()?;
        if !arr.iter().all(|v| v.as_str().is_some()) { return None; }
    }
    let code = map.get("code")?.as_str()?;
    let mut bytes = code.bytes();
    let first = bytes.next()?;
    if code.len() > 64 || !first.is_ascii_lowercase()
        || !bytes.all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_') {
        return None;
    }
    if matches!(code, "idempotency_digest_conflict" | "idempotency_scope_mismatch" | "command_conflict") {
        return None;
    }
    Some(code)
}

async fn send(app: &AppHandle, state: &HubState, session: &Session, request: &HubRequest,
              post: ValidatedPost<'_>) -> Result<HubReply, String> {
    let method = reqwest::Method::from_bytes(request.method.as_bytes()).map_err(|_| "method_invalid")?;
    let timeout = if request.route.ends_with("/readiness") || request.route.ends_with("/approvals") {
        120
    } else if request.route.ends_with("/deployment-requirements") || request.route.ends_with("/adoptions")
        || request.route.ends_with("/project-tasks") || request.route.ends_with("/rework") {
        // 托管 Git 读取提交和核对文件清单最多用 60 秒。
        75
    } else if request.route.ends_with("/github-actions/dispatch") {
        // Hub 触发最多等 32 秒，按原操作查询最多等 22 秒，另留 10 秒给网络和 Hub。
        42
    } else if request.route.contains("/github-actions/") && request.route.ends_with("/refresh") {
        32
    } else if (request.route.contains("/notification-channels/") && request.route.ends_with("/test"))
        || request.route.ends_with("/rollbacks")
        || request.route.ends_with("/prepare-deployment") {
        35
    } else if request.route.ends_with("/backups")
        || request.route.ends_with("/restore")
        || request.route.contains("/backups/")
        || request.route.contains("/restores/")
        || request.route.ends_with("/restarts")
        || request.route.contains("/restarts/") {
        30
    } else { 15 };
    let mut builder = session.client.request(method, format!("{}{}", session.base, request.route))
        .bearer_auth(&session.token).header("X-CloudHelm-Api-Schema", API_SCHEMA).timeout(Duration::from_secs(timeout));
    let command_key = match post {
        ValidatedPost::None => None,
        ValidatedPost::Readonly(body) => {
            builder = builder.json(body);
            None
        }
        ValidatedPost::Command(key, body) => {
            builder = builder.header("Idempotency-Key", key).json(body);
            Some(key)
        }
    };
    selected_session(state, &session.generation)?;
    let response = builder.send().await.map_err(|_| "request_unconfirmed")?;
    let allow_markdown = security::is_markdown_route(&request.method, &request.route);
    let reply = bounded_reply_with_mode(response, allow_markdown).await?;
    let result = if let Some((key, command_id)) = command_key.and_then(|key| {
        registered_command_id(&reply).map(|id| (key, id))
    }) {
        let stored = crate::journal::record(app, &session.account, key, command_id, &reply)?;
        HubReply::Confirmed { receipt: CommandReceipt {
            command_id: command_id.to_owned(), idempotency_key: key.to_owned(),
            status: stored.status, result: stored.body,
        } }
    } else if let Some((key, code)) = command_key.and_then(|key| {
        confirmed_rejection_code(&reply).map(|c| (key, c))
    }) {
        let stored = crate::journal::record_rejection(app, &session.account, key, code, &reply)?;
        HubReply::Rejected { rejection: CommandRejection {
            idempotency_key: key.to_owned(), status: stored.status,
            code: code.to_owned(), result: stored.body,
        } }
    } else {
        HubReply::Unconfirmed { status: reply.status, body: reply.body, receipt: () }
    };
    selected_session(state, &session.generation)?;
    Ok(result)
}

#[tauri::command]
pub async fn hub_request(window: WebviewWindow, app: AppHandle, state: State<'_, HubState>,
                         generation: String, request: HubRequest) -> Result<HubReply, String> {
    security::trusted(&window)?;
    let current = selected_session(&state, &generation)?;
    let post = validate(&request)?;
    if let ValidatedPost::Command(key, _) = post {
        crate::journal::prepare(&app, &current.account, &request, key)?;
    }
    send(&app, &state, &current, &request, post).await
}

#[tauri::command]
pub async fn hub_retry(window: WebviewWindow, app: AppHandle, state: State<'_, HubState>,
                       generation: String, key: String) -> Result<HubReply, String> {
    security::trusted(&window)?;
    let current = selected_session(&state, &generation)?;
    let request = crate::journal::get(&app, &current.account, &key)?;
    selected_session(&state, &generation)?;
    let post = validate(&request)?;
    // Reauthorize even a locally stored receipt before exposing it in a later session.
    send(&app, &state, &current, &request, post).await
}

#[tauri::command]
pub fn hub_pending(window: WebviewWindow, app: AppHandle, state: State<'_, HubState>,
                   generation: String) -> Result<Vec<HubRequest>, String> {
    security::trusted(&window)?;
    let current = selected_session(&state, &generation)?;
    let requests = crate::journal::load(&app, &current.account)?;
    selected_session(&state, &generation)?;
    Ok(requests)
}

#[tauri::command]
pub async fn hub_submit_secret(
    window: WebviewWindow, state: State<'_, HubState>,
    generation: String, route: String, body: Value,
) -> Result<Reply, String> {
    security::trusted(&window)?;
    if !security::is_secret_route("POST", &route) {
        return Err("route_not_allowed".into());
    }
    let (max_bytes, timeout) = security::secret_route_limits(&route);
    if serde_json::to_vec(&body).map_err(|_| "command_invalid")?.len() > max_bytes {
        return Err("command_too_large".into());
    }
    let session = selected_session(&state, &generation)?;
    let long_client = if timeout > Duration::from_secs(30) {
        Some(reqwest::Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .connect_timeout(Duration::from_secs(5))
            .timeout(timeout)
            .build()
            .map_err(|_| "hub_client_unavailable")?)
    } else {
        None
    };
    let client = long_client.as_ref().unwrap_or(&session.client);
    // Deliberately bypasses commands.sqlite3 so plaintext API keys and SSH secrets never touch local disk.
    let response = client
        .post(format!("{}{}", session.base, route))
        .bearer_auth(&session.token)
        .header("X-CloudHelm-Api-Schema", API_SCHEMA)
        .timeout(timeout)
        .json(&body)
        .send()
        .await
        .map_err(|_| "request_unconfirmed")?;
    let reply = bounded_reply(response).await?;
    selected_session(&state, &session.generation)?;
    Ok(reply)
}

#[tauri::command]
pub fn hub_ack(window: WebviewWindow, app: AppHandle, state: State<'_, HubState>,
               generation: String, key: String) -> Result<(), String> {
    security::trusted(&window)?;
    let guard = state.session.lock().map_err(|_| "session_unavailable")?;
    let current = guard.current.as_ref().filter(|s| s.generation == generation).ok_or("session_changed")?;
    crate::journal::settle(&app, &current.account, &key)
}

#[cfg(test)]
mod tests {
    use super::{
        clear_agent_stream, clear_service_logs_stream, clear_stream, confirmed_rejection_code,
        parse_window_theme, registered_command_id, replace_agent_stream,
        replace_service_logs_stream, replace_stream, validate, validate_external_url, HubRequest,
        HubState, Reply, Session, ValidatedPost,
    };
    use serde_json::json;
    use std::sync::{
        atomic::{AtomicBool, Ordering},
        mpsc, Arc,
    };
    use std::time::Duration;

    #[test]
    fn github_actions_journals_every_command_and_refresh_keeps_its_own_id() {
        for suffix in ["link", "dispatch", "actions-1/refresh"] {
            let mut request = HubRequest {
                method: "POST".into(), route: format!("/api/projects/p1/github-actions/{suffix}"),
                body: Some(json!({})), idempotency_key: None,
            };
            assert_eq!(validate(&request).err().as_deref(), Some("idempotency_key_required"));
            request.idempotency_key = Some("request-key".into());
            assert!(matches!(validate(&request), Ok(ValidatedPost::Command(..))));
        }
        let body = json!({"command_id":"refresh-2", "operation_id":"actions-1", "result":null});
        assert_eq!(registered_command_id(&Reply { status: 200, body }), Some("refresh-2"));
    }

    #[test]
    fn checks_delivery_references_and_release_payload_before_journaling() {
        let mut cfg_req = HubRequest {
            method: "POST".into(),
            route: "/api/projects/p1/environments/env/configurations".into(),
            body: None,
            idempotency_key: Some("delivery-key".into()),
        };
        for value in ["not-a-reference", "postgresql://invalid", "secret://path", "secret://path@v"] {
            cfg_req.body = Some(json!({ "configuration": {"secret_refs":{"DATABASE_URL":value}} }));
            assert_eq!(validate(&cfg_req).err().as_deref(), Some("secret_reference_invalid"));
        }
        cfg_req.body = Some(json!({ "configuration": {"secret_refs":{"DATABASE_URL":"secret://reference/db-app-url@v1"}} }));
        assert!(matches!(validate(&cfg_req), Ok(ValidatedPost::Command(..))));

        let mut rel_req = HubRequest {
            method: "POST".into(),
            route: "/api/projects/p1/releases".into(),
            body: Some(json!({ "verification_configuration": {"secret_refs":{"DATABASE_URL":"secret://reference/db-app-url@v1"}} })),
            idempotency_key: Some("release-key".into()),
        };
        assert_eq!(validate(&rel_req).err().as_deref(), Some("release_request_invalid"));
        rel_req.body = Some(json!({}));
        assert_eq!(validate(&rel_req).err().as_deref(), Some("release_validation_operation_required"));
        rel_req.body = Some(json!({ "validation_operation_id": "../bad" }));
        assert_eq!(validate(&rel_req).err().as_deref(), Some("release_validation_operation_required"));
        rel_req.body = Some(json!({ "validation_operation_id": "val-op-1", "delivery_id": "../bad" }));
        assert_eq!(validate(&rel_req).err().as_deref(), Some("release_request_invalid"));
        rel_req.body = Some(json!({ "validation_operation_id": "val-op-1" }));
        assert!(matches!(validate(&rel_req), Ok(ValidatedPost::Command(..))));
        rel_req.body = Some(json!({ "validation_operation_id": "val-op-1", "delivery_id": "del-1" }));
        assert!(matches!(validate(&rel_req), Ok(ValidatedPost::Command(..))));
        rel_req.body = Some(json!({ "validation_operation_id": "val-op-1", "delivery_id": null }));
        assert!(matches!(validate(&rel_req), Ok(ValidatedPost::Command(..))));
    }

    #[test]
    fn rejects_unsafe_git_imports_before_journal_preparation() {
        let mut request = HubRequest {
            method: "POST".into(), route: "/api/projects/p1/repositories".into(),
            body: None, idempotency_key: Some("import-key".into()),
        };
        for invalid in [
            "https://TEST_MARKER_NO_SECRET@git.example.test/repo.git",
            "https://user:TEST_MARKER_NO_SECRET@git.example.test/repo.git",
            "https://@git.example.test/repo.git", "https://git.example.test/repo?TEST_MARKER_NO_SECRET",
            "https://git.example.test/repo#TEST_MARKER_NO_SECRET", "https://git.example.test:99999/repo",
            "https:///git.example.test/repo", "https://git.example.test/bad%zz", "https://git.example.test\\repo",
            "https://git.example.test/repo\n", "http://localhost/repo",
            "ssh://user:pass@git.example.test/repo.git", "ssh://git.example.test/../etc/passwd",
            "git@git.example.test:-flag", "git@git.example.test:../repo.git",
            "file:///var/tmp/repo", "/var/tmp/repo", "C:\\temp\\repo",
        ] {
            request.body = Some(json!({ "expected_project_revision": 1, "repository_url": invalid }));
            assert_eq!(validate(&request).err().as_deref(), Some("git_repository_url_invalid"));
        }
        request.route = "/api/projects/p1/%72epositories".into();
        assert_eq!(validate(&request).err().as_deref(), Some("git_repository_url_invalid"));
        for valid in [
            "https://git.example.test/repo.git",
            "ssh://git@git.example.test/org/repo.git",
            "ssh://git.example.test/repo.git",
            "git@git.example.test:org/repo.git",
        ] {
            request.body = Some(json!({ "expected_project_revision": 1, "repository_url": valid }));
            assert!(matches!(validate(&request), Ok(ValidatedPost::Command(..))));
        }

        request.route = "/api/projects/p1/repositories".into();
        request.body = Some(json!({
            "expected_project_revision": 1, "source_kind": "empty_repo",
            "target_branch": "refs/heads/main", "source_prefix": "",
        }));
        assert!(matches!(validate(&request), Ok(ValidatedPost::Command(..))));
        request.body = Some(json!({
            "expected_project_revision": 1, "source_kind": "empty_repo",
            "repository_url": "https://git.example.test/repo.git",
        }));
        assert_eq!(validate(&request).err().as_deref(), Some("empty_repo_unexpected_remote_fields"));

        for action in ["fetches", "pushes", "push-config"] {
            request.route = format!("/api/projects/p1/repositories/repo-1/{action}");
            request.body = Some(json!({ "expected_project_revision": 1, "git_ref": "main" }));
            assert!(matches!(validate(&request), Ok(ValidatedPost::Command(..))));
            request.body = Some(json!({ "expected_project_revision": 1, "repository_url": "file:///tmp/repo" }));
            assert_eq!(validate(&request).err().as_deref(), Some("git_repository_url_invalid"));
        }

        // 旧源码路由均已拦截。
        for legacy in [
            "/api/projects/p1/source-imports",
            "/api/projects/p1/git-source-imports",
            "/api/projects/p1/git-source-fetches",
            "/api/projects/p1/git-source-pushes",
            "/api/projects/p1/git-push-config",
        ] {
            request.route = legacy.into();
            request.body = Some(json!({ "expected_project_revision": 1 }));
            assert_eq!(validate(&request).err().as_deref(), Some("route_not_allowed"));
        }
    }

    #[test]
    fn incident_approvals_record_the_decision_command() {
        let restart = json!({"incident_id":"i", "operation_id":"r", "command_id":"request", "approval_command_id":"approve"});
        let env_restart = json!({"incident_id": null, "operation_id":"restart-0123456789abcdef0123456789abcdef", "command_id":"request", "approval_command_id":"approve-env"});
        let budget = json!({"incident_id":"i", "budget_id":"b", "command_id":"request", "decision_command_id":"decide"});
        assert_eq!(registered_command_id(&Reply { status: 201, body: restart.clone() }), Some("request"));
        assert_eq!(registered_command_id(&Reply { status: 200, body: restart }), Some("approve"));
        assert_eq!(registered_command_id(&Reply { status: 201, body: env_restart.clone() }), Some("request"));
        assert_eq!(registered_command_id(&Reply { status: 200, body: env_restart }), Some("approve-env"));
        assert_eq!(registered_command_id(&Reply { status: 200, body: budget }), Some("decide"));
    }

    #[test]
    fn extracts_registered_command_ids_strictly() {
        let analysis = json!({ "analysis_id": "analysis-start", "task_id": "t", "run_id": "r" });
        let adoption = json!({ "analysis_id": "analysis-start", "adoption_id": "adoption-accept" });
        assert_eq!(registered_command_id(&Reply { status: 202, body: analysis }), Some("start"));
        assert_eq!(registered_command_id(&Reply { status: 201, body: adoption.clone() }), Some("accept"));
        assert_eq!(registered_command_id(&Reply { status: 409, body: adoption }), None);
        assert_eq!(registered_command_id(&Reply { status: 200, body: json!({ "command_id": "cmd1" }) }), Some("cmd1"));
        assert_eq!(registered_command_id(&Reply { status: 201, body: json!({ "task": { "command_id": "cmd2" } }) }), Some("cmd2"));
        assert_eq!(registered_command_id(&Reply { status: 201, body: json!({ "review_id": "merge-review-cmd3" }) }), Some("cmd3"));
        assert_eq!(registered_command_id(&Reply { status: 200, body: json!({ "review_id": "merge-review-cmd3" }) }), None);
        let decision = json!({ "maintenance_id": "m1", "hub_confirmation_ref": { "kind": "approval", "object_id": "cmd4" } });
        assert_eq!(registered_command_id(&Reply { status: 200, body: decision.clone() }), Some("cmd4"));
        assert_eq!(registered_command_id(&Reply { status: 202, body: decision }), None);
        assert_eq!(registered_command_id(&Reply { status: 409, body: json!({ "code": "conflict" }) }), None);
        assert_eq!(registered_command_id(&Reply { status: 500, body: json!({ "command_id": "cmd500" }) }), None);
    }

    #[test]
    fn patch_project_rename_and_preview_commands_require_body_and_key() {
        let mut rename = HubRequest {
            method: "PATCH".into(), route: "/api/projects/p1".into(),
            body: None, idempotency_key: Some("rename-key".into()),
        };
        assert_eq!(validate(&rename).err().as_deref(), Some("command_body_required"));
        rename.body = Some(json!({ "expected_project_revision": 2, "name": "新项目名" }));
        rename.idempotency_key = None;
        assert_eq!(validate(&rename).err().as_deref(), Some("idempotency_key_required"));
        rename.idempotency_key = Some("rename-key".into());
        assert!(matches!(validate(&rename), Ok(ValidatedPost::Command("rename-key", _))));

        for route in [
            "/api/tasks/t1/candidate-previews",
            "/api/tasks/t1/development-previews",
            "/api/preview-environments/env-1/stop",
        ] {
            let preview_req = HubRequest {
                method: "POST".into(), route: route.into(),
                body: Some(json!({})), idempotency_key: Some("preview-key".into()),
            };
            assert!(matches!(validate(&preview_req), Ok(ValidatedPost::Command("preview-key", _))));
        }

        let access_req = HubRequest {
            method: "GET".into(), route: "/api/preview-environments/env-1/access-request".into(),
            body: None, idempotency_key: None,
        };
        assert!(matches!(validate(&access_req), Ok(ValidatedPost::None)));
    }

    #[test]
    fn recognizes_only_bounded_api_error_rejections() {
        assert_eq!(confirmed_rejection_code(&Reply { status: 409, body: json!({ "code": "human_test_not_active" }) }), Some("human_test_not_active"));
        assert_eq!(confirmed_rejection_code(&Reply { status: 422, body: json!({ "code": "request_schema_invalid", "blocking_object_ids": ["t1"] }) }), Some("request_schema_invalid"));
        assert_eq!(confirmed_rejection_code(&Reply { status: 403, body: json!({ "code": "human_test_assigned_tester_required" }) }), Some("human_test_assigned_tester_required"));
        assert_eq!(confirmed_rejection_code(&Reply { status: 404, body: json!({ "code": "not_found" }) }), Some("not_found"));
        assert_eq!(confirmed_rejection_code(&Reply { status: 409, body: json!({ "code": "idempotency_digest_conflict" }) }), None);
        assert_eq!(confirmed_rejection_code(&Reply { status: 409, body: json!({ "code": "idempotency_scope_mismatch" }) }), None);
        assert_eq!(confirmed_rejection_code(&Reply { status: 409, body: json!({ "code": "command_conflict" }) }), None);
        assert_eq!(confirmed_rejection_code(&Reply { status: 401, body: json!({ "code": "authentication_required" }) }), None);
        assert_eq!(confirmed_rejection_code(&Reply { status: 429, body: json!({ "code": "too_many_requests" }) }), None);
        assert_eq!(confirmed_rejection_code(&Reply { status: 500, body: json!({ "code": "response_unavailable" }) }), None);
        assert_eq!(confirmed_rejection_code(&Reply { status: 409, body: json!({ "code": "conflict", "extra": true }) }), None);
        assert_eq!(confirmed_rejection_code(&Reply { status: 409, body: json!({ "code": "BAD_CODE" }) }), None);
    }

    #[test]
    fn backup_restore_and_channel_test_validation() {
        let test_req = HubRequest {
            method: "POST".into(),
            route: "/api/projects/p1/environments/b1/notification-channels/ch-1/test".into(),
            body: Some(json!({})),
            idempotency_key: None,
        };
        assert!(matches!(validate(&test_req), Ok(ValidatedPost::Readonly(_))));

        for route in [
            "/api/projects/p1/environments/b1/backups",
            "/api/projects/p1/environments/b1/backups/bk-1/approve",
            "/api/projects/p1/environments/b1/backups/bk-1/delete",
            "/api/projects/p1/environments/b1/backups/bk-1/restore",
            "/api/projects/p1/environments/b1/restores/rs-1/approve",
            "/api/projects/p1/environments/b1/rollbacks",
            "/api/projects/p1/environments/b1/restarts",
            "/api/projects/p1/environments/b1/restarts/quick-approve",
            "/api/projects/p1/environments/b1/restarts/restart-1/approve",
            "/api/projects/p1/environments/b1/probes/api-health/delete",
            "/api/projects/p1/environments/b1/notification-channels/ch-1/delete",
        ] {
            let cmd = HubRequest {
                method: "POST".into(),
                route: route.into(),
                body: Some(json!({})),
                idempotency_key: Some("k-1".into()),
            };
            assert!(matches!(validate(&cmd), Ok(ValidatedPost::Command("k-1", _))), "expected command: {route}");
        }

        // 回滚请求可选携带 secret_refs 时，必须校验版本化密钥引用格式。
        let mut rollback_req = HubRequest {
            method: "POST".into(),
            route: "/api/projects/p1/environments/b1/rollbacks".into(),
            body: Some(json!({ "target_release_id": "rel-1", "secret_refs": { "DB_PASS": "plaintext" } })),
            idempotency_key: Some("k-rb".into()),
        };
        assert_eq!(validate(&rollback_req).err().as_deref(), Some("secret_reference_invalid"));
        rollback_req.body = Some(json!({ "target_release_id": "rel-1", "secret_refs": { "DB_PASS": "secret://env/db-pass@v2" } }));
        assert!(matches!(validate(&rollback_req), Ok(ValidatedPost::Command("k-rb", _))));
        rollback_req.body = Some(json!({ "target_release_id": "rel-1", "secret_refs": null }));
        assert!(matches!(validate(&rollback_req), Ok(ValidatedPost::Command("k-rb", _))));

        assert_eq!(
            registered_command_id(&Reply {
                status: 201,
                body: json!({ "backup_id": "bk-1", "operation_id": "backup-0123456789abcdef0123456789abcdef" }),
            }),
            Some("backup-0123456789abcdef0123456789abcdef")
        );
        assert_eq!(
            registered_command_id(&Reply {
                status: 200,
                body: json!({ "restore_id": "rs-1", "operation_id": "restore-0123456789abcdef0123456789abcdef" }),
            }),
            Some("restore-0123456789abcdef0123456789abcdef")
        );
        assert_eq!(
            registered_command_id(&Reply {
                status: 200,
                body: json!({ "deleted": true, "probe_key": "api-health" }),
            }),
            Some("api-health")
        );
    }

    struct AbortTracker {
        dropped: Arc<AtomicBool>,
        notify: mpsc::Sender<()>,
    }

    impl Drop for AbortTracker {
        fn drop(&mut self) {
            self.dropped.store(true, Ordering::SeqCst);
            let _ = self.notify.send(());
        }
    }

    fn state_with_generation(generation: &str) -> HubState {
        let state = HubState::default();
        let mut guard = state.session.lock().unwrap();
        guard.generation = 1;
        guard.current = Some(Session {
            base: "https://hub.example.test".into(),
            client: reqwest::Client::new(),
            generation: generation.into(),
            account: "https://hub.example.test|u1".into(),
            token: "test-token".into(),
        });
        drop(guard);
        state
    }

    fn spawn_tracked_task() -> (tauri::async_runtime::JoinHandle<()>, Arc<AtomicBool>, mpsc::Receiver<()>) {
        let dropped = Arc::new(AtomicBool::new(false));
        let (tx, rx) = mpsc::channel();
        let tracker = AbortTracker { dropped: Arc::clone(&dropped), notify: tx };
        let handle = tauri::async_runtime::spawn(async move {
            let _tracker = tracker;
            tokio::time::sleep(Duration::from_secs(60)).await;
        });
        (handle, dropped, rx)
    }

    #[test]
    fn clear_stream_respects_subscription_id() {
        let state = state_with_generation("1");

        let (h1, _d1, rx1) = spawn_tracked_task();
        replace_stream(&state, "1", "sync-1".into(), h1).unwrap();

        let (h2, d2, rx2) = spawn_tracked_task();
        replace_stream(&state, "1", "sync-2".into(), h2).unwrap();
        rx1.recv_timeout(Duration::from_secs(2)).expect("旧项目同步流应被取消");

        clear_stream(&state, Some("sync-1")).unwrap();
        assert_eq!(
            state.stream.lock().unwrap().as_ref().map(|(id, _)| id.as_str()),
            Some("sync-2")
        );
        assert!(!d2.load(Ordering::SeqCst));

        clear_stream(&state, Some("sync-2")).unwrap();
        assert!(state.stream.lock().unwrap().is_none());
        rx2.recv_timeout(Duration::from_secs(2)).expect("匹配 ID 退订后应取消当前同步流");

        let (h3, _d3, rx3) = spawn_tracked_task();
        replace_stream(&state, "1", "sync-3".into(), h3).unwrap();
        clear_stream(&state, None).unwrap();
        assert!(state.stream.lock().unwrap().is_none());
        rx3.recv_timeout(Duration::from_secs(2)).expect("传 None 退订后应无条件取消当前同步流");
    }

    #[test]
    fn clear_agent_stream_respects_subscription_id() {
        let state = state_with_generation("1");

        let (h1, _d1, rx1) = spawn_tracked_task();
        replace_agent_stream(&state, "1", "sub-1".into(), h1).unwrap();

        // 替换为新订阅时，旧流会被取消。
        let (h2, d2, rx2) = spawn_tracked_task();
        replace_agent_stream(&state, "1", "sub-2".into(), h2).unwrap();
        rx1.recv_timeout(Duration::from_secs(2)).expect("旧流应被取消");

        // 用旧 ID 退订不能影响已建立的新流。
        clear_agent_stream(&state, Some("sub-1")).unwrap();
        assert_eq!(
            state.agent_stream.lock().unwrap().as_ref().map(|(id, _)| id.as_str()),
            Some("sub-2")
        );
        assert!(!d2.load(Ordering::SeqCst));

        // 匹配当前 ID 退订会清空并取消该流。
        clear_agent_stream(&state, Some("sub-2")).unwrap();
        assert!(state.agent_stream.lock().unwrap().is_none());
        rx2.recv_timeout(Duration::from_secs(2)).expect("匹配 ID 退订后应取消当前流");

        // 传入 None 无条件取消当前流。
        let (h3, _d3, rx3) = spawn_tracked_task();
        replace_agent_stream(&state, "1", "sub-3".into(), h3).unwrap();
        clear_agent_stream(&state, None).unwrap();
        assert!(state.agent_stream.lock().unwrap().is_none());
        rx3.recv_timeout(Duration::from_secs(2)).expect("传 None 退订后应无条件取消当前流");
    }

    #[test]
    fn clear_service_logs_stream_respects_subscription_id() {
        let state = state_with_generation("1");

        let (h1, _d1, rx1) = spawn_tracked_task();
        replace_service_logs_stream(&state, "1", "log-1".into(), h1).unwrap();

        let (h2, d2, rx2) = spawn_tracked_task();
        replace_service_logs_stream(&state, "1", "log-2".into(), h2).unwrap();
        rx1.recv_timeout(Duration::from_secs(2)).expect("旧日志流应被取消");

        clear_service_logs_stream(&state, Some("log-1")).unwrap();
        assert_eq!(
            state.service_logs_stream.lock().unwrap().as_ref().map(|(id, _)| id.as_str()),
            Some("log-2")
        );
        assert!(!d2.load(Ordering::SeqCst));

        clear_service_logs_stream(&state, Some("log-2")).unwrap();
        assert!(state.service_logs_stream.lock().unwrap().is_none());
        rx2.recv_timeout(Duration::from_secs(2)).expect("匹配 ID 退订后应取消日志流");

        let (h3, _d3, rx3) = spawn_tracked_task();
        replace_service_logs_stream(&state, "1", "log-3".into(), h3).unwrap();
        clear_service_logs_stream(&state, None).unwrap();
        assert!(state.service_logs_stream.lock().unwrap().is_none());
        rx3.recv_timeout(Duration::from_secs(2)).expect("传 None 退订后应无条件取消日志流");
    }

    #[test]
    fn validate_external_url_allows_only_safe_http_and_https() {
        for valid in [
            "https://example.com",
            "https://docs.example.com/guide?tab=1#top",
            "http://127.0.0.1:8080/health",
        ] {
            let parsed = validate_external_url(valid).expect("应放行合法 http/https 链接");
            assert!(matches!(parsed.scheme(), "http" | "https"));
        }

        for invalid in [
            "",
            "javascript:alert(1)",
            "JAVASCRIPT:alert(1)",
            "file:///C:/Windows/System32/calc.exe",
            "file:///etc/passwd",
            "data:text/html,<script>alert(1)</script>",
            "vbscript:msgbox(1)",
            "mailto:user@example.com",
            "ftp://example.com/file",
            "https://example.com/a b",
            "https://example.com/\nfoo",
            "https://example.com/\tbar",
            " https://example.com",
            "https:///no-host",
            "http://",
        ] {
            assert!(
                validate_external_url(invalid).is_err(),
                "应拒绝不安全或格式错误的链接: {invalid:?}"
            );
        }
    }

    #[test]
    fn parse_window_theme_accepts_only_light_and_dark() {
        assert_eq!(parse_window_theme("dark"), Ok(tauri::Theme::Dark));
        assert_eq!(parse_window_theme("light"), Ok(tauri::Theme::Light));
        for invalid in ["", "DARK", "Light", "system", "auto", " dark "] {
            assert_eq!(
                parse_window_theme(invalid),
                Err("invalid_theme".into()),
                "应拒绝非法主题值: {invalid:?}"
            );
        }
    }
}
