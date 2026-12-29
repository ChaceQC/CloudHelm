use crate::conv_cache::{BeforeReadResult, ConvCacheHandle, PutTurnsParams, TailReadResult};
use crate::conv_crypto::compute_scope_id_from_account;
use crate::journal::JournalStore;
use crate::security::{self, API_SCHEMA, MAX_BYTES, MAX_FILE_EDIT_BYTES, MAX_FILE_READ_BYTES};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    path::PathBuf,
    sync::{Arc, Mutex},
    time::Duration,
};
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
pub struct SessionState {
    pub generation: u64,
    pub current: Option<Session>,
}

#[derive(Default)]
pub struct HubState {
    pub session: Mutex<SessionState>,
    pub stream: Mutex<Option<(String, tauri::async_runtime::JoinHandle<()>)>>,
    pub agent_stream: Mutex<Option<(String, tauri::async_runtime::JoinHandle<()>)>>,
    pub service_logs_stream: Mutex<Option<(String, tauri::async_runtime::JoinHandle<()>)>>,
    pub conv_cache: Mutex<Option<Arc<ConvCacheHandle>>>,
}

#[derive(Clone, Deserialize, Serialize)]
pub struct Reply {
    pub status: u16,
    pub body: Value,
    #[serde(default)]
    pub command_id: Option<String>,
    #[serde(default)]
    pub affected_domains: Vec<String>,
    #[serde(default)]
    pub affected_binding_ids: Vec<String>,
}

#[derive(Serialize)]
pub struct CommandReceipt {
    command_id: String,
    idempotency_key: String,
    status: u16,
    result: Value,
    affected_domains: Vec<String>,
    affected_binding_ids: Vec<String>,
}

#[derive(Serialize)]
pub struct CommandRejection {
    idempotency_key: String,
    status: u16,
    code: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    message: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    hint: Option<String>,
    result: Value,
}

#[derive(Serialize)]
#[serde(untagged)]
pub enum HubReply {
    Confirmed { receipt: CommandReceipt },
    Rejected { rejection: CommandRejection },
    Unconfirmed { status: u16, body: Value, receipt: () },
}

#[derive(Clone, Debug, Deserialize, PartialEq, Serialize)]
#[serde(deny_unknown_fields)]
pub struct HubRequest {
    pub method: String,
    pub route: String,
    pub body: Option<Value>,
    pub idempotency_key: Option<String>,
}

#[derive(Serialize)]
pub struct Connected {
    identity: Value,
    generation: String,
}

pub fn selected_session(state: &HubState, generation: &str) -> Result<Session, String> {
    let guard = state.session.lock().map_err(|_| "session_unavailable")?;
    let value = guard.current.as_ref().ok_or("session_changed")?;
    if value.generation != generation {
        return Err("session_changed".into());
    }
    Ok(value.clone())
}

pub fn resolve_session(state: &HubState, generation: Option<&str>) -> Result<Session, String> {
    match generation {
        Some(expected) => selected_session(state, expected),
        None => {
            let guard = state.session.lock().map_err(|_| "session_unavailable")?;
            guard
                .current
                .as_ref()
                .cloned()
                .ok_or_else(|| "session_changed".to_owned())
        }
    }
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
    if let Some((_, previous)) = stream.replace((subscription_id, handle)) {
        previous.abort();
    }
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

// Agent 会话流单槽管理（对应 hub_subscribe_agent_session / hub_unsubscribe_agent_session）：
// 切换主/子会话轨道时中止上一条订阅，登出或切换连接时由 close_session_locally 统一中止。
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
    if let Some((_, previous)) = stream.replace((subscription_id, handle)) {
        previous.abort();
    }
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
    if let Some((_, previous)) = stream.replace((subscription_id, handle)) {
        previous.abort();
    }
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
    window
        .set_theme(Some(parsed))
        .map_err(|_| "window_theme_update_failed".to_owned())?;
    Ok(())
}

fn parse_csv_header(headers: &reqwest::header::HeaderMap, name: &str) -> Vec<String> {
    let Some(raw) = headers.get(name).and_then(|v| v.to_str().ok()) else {
        return Vec::new();
    };
    let mut out = Vec::new();
    for item in raw.split(',') {
        let trimmed = item.trim();
        if !trimmed.is_empty() && !out.iter().any(|existing| existing == trimmed) {
            out.push(trimmed.to_owned());
        }
    }
    out
}

pub async fn bounded_reply(response: reqwest::Response) -> Result<Reply, String> {
    bounded_reply_with_mode(response, false, MAX_BYTES).await
}

async fn bounded_reply_with_mode(
    mut response: reqwest::Response,
    allow_markdown: bool,
    max_bytes: usize,
) -> Result<Reply, String> {
    let status = response.status().as_u16();
    let schema = response
        .headers()
        .get("x-cloudhelm-api-schema")
        .and_then(|v| v.to_str().ok());
    if schema.is_none() && matches!(status, 502 | 503 | 504) {
        return Err("hub_unreachable".into());
    }
    if schema != Some(API_SCHEMA) {
        return Err("api_schema_not_supported".into());
    }
    let command_id = response
        .headers()
        .get("x-cloudhelm-command-id")
        .and_then(|v| v.to_str().ok())
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_owned);
    let affected_domains = parse_csv_header(response.headers(), "x-cloudhelm-affected-domains");
    let affected_binding_ids = parse_csv_header(response.headers(), "x-cloudhelm-affected-bindings");
    let is_markdown = allow_markdown
        && status == 200
        && response
            .headers()
            .get(reqwest::header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .map(|v| {
                v.split(';')
                    .next()
                    .unwrap_or("")
                    .trim()
                    .eq_ignore_ascii_case("text/markdown")
            })
            .unwrap_or(false);
    let mut bytes = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|_| "response_unconfirmed")? {
        if bytes.len() + chunk.len() > max_bytes {
            return Err("response_too_large".into());
        }
        bytes.extend_from_slice(&chunk);
    }
    let body: Value = if is_markdown {
        let text = String::from_utf8(bytes).map_err(|_| "response_schema_invalid")?;
        json!({ "markdown": text })
    } else {
        serde_json::from_slice(&bytes).map_err(|_| "response_schema_invalid")?
    };
    Ok(Reply {
        status,
        body,
        command_id,
        affected_domains,
        affected_binding_ids,
    })
}

pub(crate) fn format_api_error_for_ipc(reply: &Reply, fallback_code: &str) -> String {
    if let Some(obj) = reply.body.as_object() {
        if let Some(code) = obj.get("code").and_then(Value::as_str).filter(|s| !s.is_empty()) {
            let mut payload = serde_json::Map::new();
            payload.insert("code".into(), Value::String(code.to_owned()));
            payload.insert("status".into(), Value::from(reply.status));
            if let Some(message) = obj.get("message").and_then(Value::as_str) {
                payload.insert("message".into(), Value::String(message.to_owned()));
            }
            if let Some(hint) = obj.get("hint").and_then(Value::as_str) {
                payload.insert("hint".into(), Value::String(hint.to_owned()));
            }
            if let Some(ids) = obj.get("blocking_object_ids").and_then(Value::as_array) {
                payload.insert("blocking_object_ids".into(), Value::Array(ids.clone()));
            }
            if let Ok(serialized) = serde_json::to_string(&Value::Object(payload)) {
                return serialized;
            }
            return code.to_owned();
        }
    }
    fallback_code.to_owned()
}

fn conv_cache_root(app: &AppHandle) -> Result<PathBuf, String> {
    Ok(app
        .path()
        .app_local_data_dir()
        .map_err(|_| "conv_cache_unavailable")?
        .join("conv-cache"))
}

fn active_conv_cache(state: &HubState) -> Option<Arc<ConvCacheHandle>> {
    let session_guard = state.session.lock().ok()?;
    if session_guard.current.is_none() {
        return None;
    }
    let cache_guard = state.conv_cache.lock().ok()?;
    cache_guard.clone()
}

fn destroy_conv_cache_for_account(app: &AppHandle, account: &str) {
    if let Ok(root) = conv_cache_root(app) {
        let scope_id = compute_scope_id_from_account(account);
        let _ = ConvCacheHandle::destroy_scope_dir(&root, &scope_id);
    }
}

fn take_conv_cache_for_generation(state: &HubState, generation: &str) -> Option<Arc<ConvCacheHandle>> {
    let session_guard = state.session.lock().ok()?;
    if session_guard.current.as_ref().map(|s| s.generation.as_str()) != Some(generation) {
        return None;
    }
    let mut cache_guard = state.conv_cache.lock().ok()?;
    cache_guard.take()
}

pub(crate) async fn revoke_conv_cache_on_401(app: &AppHandle, state: &HubState, generation: &str, account: &str) {
    let handle = take_conv_cache_for_generation(state, generation);
    let root = conv_cache_root(app).ok();
    let scope_id = compute_scope_id_from_account(account);
    let _ = tauri::async_runtime::spawn_blocking(move || {
        if let Some(cache) = handle {
            let _ = cache.close_and_destroy();
        } else if let Some(cache_root) = root {
            let _ = ConvCacheHandle::destroy_scope_dir(&cache_root, &scope_id);
        }
    })
    .await;
}

pub fn close_conv_cache_on_exit(state: &HubState) {
    if let Ok(mut cache_guard) = state.conv_cache.lock() {
        if let Some(handle) = cache_guard.take() {
            handle.close();
        }
    }
}

fn close_session_locally(
    app: &AppHandle,
    state: &HubState,
) -> Result<(String, Option<Session>), String> {
    crate::preview::close_all(app);
    crate::deployed_app::close_all(app);
    let (next_generation, previous, detached_cache) = {
        let mut guard = state.session.lock().map_err(|_| "session_unavailable")?;
        guard.generation = guard.generation.checked_add(1).ok_or("session_unavailable")?;
        let previous = guard.current.take();
        let mut stream = state.stream.lock().map_err(|_| "session_unavailable")?;
        if let Some((_, handle)) = stream.take() {
            handle.abort();
        }
        let mut agent_stream = state.agent_stream.lock().map_err(|_| "session_unavailable")?;
        if let Some((_, handle)) = agent_stream.take() {
            handle.abort();
        }
        let mut service_logs_stream = state
            .service_logs_stream
            .lock()
            .map_err(|_| "session_unavailable")?;
        if let Some((_, handle)) = service_logs_stream.take() {
            handle.abort();
        }
        let mut conv_cache = state.conv_cache.lock().map_err(|_| "session_unavailable")?;
        let detached_cache = conv_cache.take();
        (guard.generation.to_string(), previous, detached_cache)
    };
    // 普通退出或切换连接时立即清零内存 DEK 并关闭 SQLite 连接，保留磁盘加密文件。
    if let Some(cache) = detached_cache {
        cache.close();
    }
    Ok((next_generation, previous))
}

fn delete_keyring_credential(base: &str) -> Result<(), String> {
    let entry = security::entry(base)?;
    match entry.delete_credential() {
        Ok(()) | Err(keyring::Error::NoEntry) => Ok(()),
        Err(_) => Err("credential_delete_failed".into()),
    }
}

async fn establish_authenticated_session(
    app: &AppHandle,
    state: &HubState,
    generation: String,
    base: String,
    client: reqwest::Client,
    token: String,
    identity: Value,
    persist_in_keyring: bool,
) -> Result<Connected, String> {
    let user = identity
        .get("user_id")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .ok_or("response_schema_invalid")?;
    identity
        .get("session_id")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty())
        .ok_or("response_schema_invalid")?;
    let account = format!("{base}|{user}");

    {
        let guard = state.session.lock().map_err(|_| "session_unavailable")?;
        if guard.generation.to_string() != generation || guard.current.is_some() {
            return Err("session_changed".into());
        }
    }
    if persist_in_keyring {
        let cred_base = base.clone();
        let cred_token = token.clone();
        tauri::async_runtime::spawn_blocking(move || {
            security::entry(&cred_base)?
                .set_password(&cred_token)
                .map_err(|_| "credential_store_unavailable".to_owned())
        })
        .await
        .map_err(|_| "credential_store_unavailable")??;
    }

    let opened_cache = match conv_cache_root(app) {
        Ok(cache_root) => {
            let cache_base = base.clone();
            let cache_user = user.to_owned();
            tauri::async_runtime::spawn_blocking(move || {
                ConvCacheHandle::open(&cache_root, &cache_base, &cache_user).ok().map(Arc::new)
            })
            .await
            .ok()
            .flatten()
        }
        Err(_) => None,
    };

    let previous_cache = {
        let mut guard = state.session.lock().map_err(|_| "session_unavailable")?;
        if guard.generation.to_string() != generation || guard.current.is_some() {
            drop(guard);
            if let Some(cache) = opened_cache {
                cache.close();
            }
            return Err("session_changed".into());
        }
        guard.current = Some(Session {
            base,
            client,
            generation: generation.clone(),
            account,
            token,
        });
        let mut cache_guard = state.conv_cache.lock().map_err(|_| "session_unavailable")?;
        match opened_cache {
            Some(handle) => cache_guard.replace(handle),
            None => cache_guard.take(),
        }
    };
    if let Some(old_cache) = previous_cache {
        old_cache.close();
    }
    Ok(Connected {
        identity,
        generation,
    })
}

fn ensure_unconnected_generation(state: &HubState, generation: &str) -> Result<(), String> {
    let guard = state.session.lock().map_err(|_| "session_unavailable")?;
    if guard.generation.to_string() != generation || guard.current.is_some() {
        return Err("session_changed".into());
    }
    Ok(())
}

// 单独的串行状态切换，用于立即作废进行中的旧连接。
#[tauri::command]
pub fn hub_transition(
    window: WebviewWindow,
    state: State<'_, HubState>,
    forget: bool,
) -> Result<String, String> {
    security::trusted(&window)?;
    let (next_generation, previous) = close_session_locally(window.app_handle(), &state)?;
    if forget {
        if let Some(current) = previous {
            destroy_conv_cache_for_account(window.app_handle(), &current.account);
            delete_keyring_credential(&current.base)?;
        }
    }
    Ok(next_generation)
}

#[tauri::command]
pub async fn hub_connect(
    window: WebviewWindow,
    state: State<'_, HubState>,
    generation: String,
    base_url: String,
    import_credential: bool,
    dev_loopback: bool,
) -> Result<Connected, String> {
    security::trusted(&window)?;
    ensure_unconnected_generation(&state, &generation)?;
    let base = security::endpoint(&base_url, dev_loopback)?;
    let credential_base = base.clone();
    let token = tauri::async_runtime::spawn_blocking(move || {
        if import_credential {
            security::import_credential()
        } else {
            security::credential(&credential_base)
        }
    })
    .await
    .map_err(|_| "credential_store_unavailable")??;
    let client = security::client()?;
    let reply = bounded_reply(
        client
            .get(format!("{base}/api/auth/me"))
            .bearer_auth(&token)
            .header("X-CloudHelm-Api-Schema", API_SCHEMA)
            .timeout(Duration::from_secs(15))
            .send()
            .await
            .map_err(|_| "hub_unreachable")?,
    )
    .await?;
    if reply.status != 200 {
        return Err(format_api_error_for_ipc(&reply, "authentication_failed"));
    }
    establish_authenticated_session(
        window.app_handle(),
        &state,
        generation,
        base,
        client,
        token,
        reply.body,
        import_credential,
    )
    .await
}

#[tauri::command]
pub async fn hub_login_password(
    window: WebviewWindow,
    state: State<'_, HubState>,
    generation: String,
    base_url: String,
    username: String,
    password: String,
    dev_loopback: bool,
) -> Result<Connected, String> {
    security::trusted(&window)?;
    ensure_unconnected_generation(&state, &generation)?;
    let trimmed_user = username.trim();
    if trimmed_user.is_empty()
        || trimmed_user.chars().count() > 160
        || password.is_empty()
        || password.chars().count() > 128
    {
        return Err("invalid_credentials".into());
    }
    let base = security::endpoint(&base_url, dev_loopback)?;
    let client = security::client()?;
    // 账号密码仅经 HTTPS（或显式本机回环）直发认证接口，不落本地账本，也不把令牌回传前端。
    let reply = bounded_reply(
        client
            .post(format!("{base}/api/auth/login"))
            .header("X-CloudHelm-Api-Schema", API_SCHEMA)
            .timeout(Duration::from_secs(15))
            .json(&json!({ "username": trimmed_user, "password": password }))
            .send()
            .await
            .map_err(|_| "hub_unreachable")?,
    )
    .await?;
    if reply.status != 200 {
        return Err(format_api_error_for_ipc(&reply, "authentication_failed"));
    }
    let token = reply
        .body
        .get("token")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty() && s.len() <= 128)
        .ok_or("response_schema_invalid")?
        .to_owned();
    let identity = reply
        .body
        .get("identity")
        .cloned()
        .ok_or("response_schema_invalid")?;
    establish_authenticated_session(
        window.app_handle(),
        &state,
        generation,
        base,
        client,
        token,
        identity,
        true,
    )
    .await
}

#[tauri::command]
pub async fn hub_login_pairing(
    window: WebviewWindow,
    state: State<'_, HubState>,
    generation: String,
    base_url: String,
    pairing_code: String,
    dev_loopback: bool,
) -> Result<Connected, String> {
    security::trusted(&window)?;
    ensure_unconnected_generation(&state, &generation)?;
    let trimmed_code = pairing_code.trim();
    if trimmed_code.is_empty() || trimmed_code.chars().count() > 64 {
        return Err("pairing_code_invalid".into());
    }
    let base = security::endpoint(&base_url, dev_loopback)?;
    let client = security::client()?;
    let reply = bounded_reply(
        client
            .post(format!("{base}/api/auth/pairing/exchange"))
            .header("X-CloudHelm-Api-Schema", API_SCHEMA)
            .timeout(Duration::from_secs(15))
            .json(&json!({ "pairing_code": trimmed_code }))
            .send()
            .await
            .map_err(|_| "hub_unreachable")?,
    )
    .await?;
    if reply.status != 200 {
        return Err(format_api_error_for_ipc(&reply, "authentication_failed"));
    }
    let token = reply
        .body
        .get("token")
        .and_then(Value::as_str)
        .filter(|s| !s.is_empty() && s.len() <= 128)
        .ok_or("response_schema_invalid")?
        .to_owned();
    let identity = reply
        .body
        .get("identity")
        .cloned()
        .ok_or("response_schema_invalid")?;
    establish_authenticated_session(
        window.app_handle(),
        &state,
        generation,
        base,
        client,
        token,
        identity,
        true,
    )
    .await
}

#[tauri::command]
pub async fn hub_change_password(
    window: WebviewWindow,
    state: State<'_, HubState>,
    generation: String,
    current_password: String,
    new_password: String,
) -> Result<Value, String> {
    security::trusted(&window)?;
    if current_password.is_empty()
        || current_password.chars().count() > 128
        || new_password.is_empty()
        || new_password.chars().count() > 128
    {
        return Err("password_invalid".into());
    }
    let session = selected_session(&state, &generation)?;
    // 自助改密绕开 SQLite 命令账本，确保新旧密码明文绝不落盘。
    let reply = bounded_reply(
        session
            .client
            .post(format!("{}/api/auth/password", session.base))
            .bearer_auth(&session.token)
            .header("X-CloudHelm-Api-Schema", API_SCHEMA)
            .timeout(Duration::from_secs(15))
            .json(&json!({
                "current_password": current_password,
                "new_password": new_password,
            }))
            .send()
            .await
            .map_err(|_| "hub_unreachable")?,
    )
    .await?;
    selected_session(&state, &session.generation)?;
    if reply.status == 401 {
        revoke_conv_cache_on_401(window.app_handle(), &state, &session.generation, &session.account)
            .await;
    }
    if reply.status != 200 {
        return Err(format_api_error_for_ipc(&reply, "request_failed"));
    }
    Ok(reply.body)
}

#[tauri::command]
pub async fn hub_logout(
    window: WebviewWindow,
    state: State<'_, HubState>,
    forget: bool,
) -> Result<String, String> {
    security::trusted(&window)?;
    let snapshot = {
        let guard = state.session.lock().map_err(|_| "session_unavailable")?;
        guard.current.clone()
    };
    // 尝试向服务端吊销当前会话；即使网络不可达也继续完成本地清理与代次递增。
    if let Some(session) = snapshot {
        let _ = session
            .client
            .post(format!("{}/api/auth/logout", session.base))
            .bearer_auth(&session.token)
            .header("X-CloudHelm-Api-Schema", API_SCHEMA)
            .timeout(Duration::from_secs(5))
            .json(&json!({}))
            .send()
            .await;
    }
    let (next_generation, previous) = close_session_locally(window.app_handle(), &state)?;
    if forget {
        if let Some(current) = previous {
            let base = current.base;
            let account = current.account;
            let cache_root = conv_cache_root(window.app_handle()).ok();
            tauri::async_runtime::spawn_blocking(move || {
                if let Some(root) = cache_root {
                    let scope_id = compute_scope_id_from_account(&account);
                    let _ = ConvCacheHandle::destroy_scope_dir(&root, &scope_id);
                }
                delete_keyring_credential(&base)
            })
            .await
            .map_err(|_| "credential_delete_failed")??;
        }
    }
    Ok(next_generation)
}

enum ValidatedRequest<'a> {
    Get,
    Direct(Option<&'a Value>),
    /// 携带幂等键但绕过 commands.sqlite3 账本直传（用于大文本编辑路由，避免将源码大包落入 SQLite）。
    DirectCommand(&'a str, Option<&'a Value>),
    Command(&'a str, Option<&'a Value>),
}

fn validate_git_repository_url(value: &str) -> Result<(), String> {
    if value.len() < 3
        || value.chars().count() > 1024
        || value.starts_with('-')
        || value.contains(['\\', '?', '#'])
        || value.chars().any(|ch| ch.is_whitespace() || ch.is_control())
    {
        return Err("git_repository_url_invalid".into());
    }
    if let Some(rest) = value.strip_prefix("https://") {
        let authority = rest.split('/').next().unwrap_or_default();
        if authority.is_empty()
            || authority.contains('@')
            || value.match_indices('%').any(|(i, _)| {
                !value
                    .as_bytes()
                    .get(i + 1..i + 3)
                    .is_some_and(|pair| pair.iter().all(u8::is_ascii_hexdigit))
            })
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
        let user_ok = parsed
            .username()
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'));
        let path = parsed.path();
        if parsed.scheme() != "ssh"
            || parsed.password().is_some()
            || parsed.query().is_some()
            || parsed.fragment().is_some()
            || host.is_empty()
            || host.starts_with('-')
            || !user_ok
            || !path.starts_with('/')
            || path.trim_matches('/').is_empty()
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
    let user_ok = !user.is_empty()
        && user
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'-'));
    let host_ok = if let Some(inner) = host.strip_prefix('[').and_then(|s| s.strip_suffix(']')) {
        !inner.is_empty() && inner.bytes().all(|b| b.is_ascii_hexdigit() || b == b':')
    } else {
        !host.is_empty()
            && host.bytes().next().is_some_and(|b| b.is_ascii_alphanumeric())
            && host.bytes().last().is_some_and(|b| b.is_ascii_alphanumeric())
            && host
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-'))
    };
    let path_ok = !repo_path.is_empty()
        && !repo_path.starts_with('-')
        && !repo_path.split('/').any(|seg| seg == "..")
        && repo_path.bytes().all(|b| {
            b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b'~' | b'/' | b'@' | b'+' | b'-')
        });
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
            || !path
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"._/-".contains(&b))
        {
            return Err("secret_reference_invalid".into());
        }
    }
    Ok(())
}

fn validate_idempotency_key(raw: Option<&str>) -> Result<&str, String> {
    let key = raw.ok_or("idempotency_key_required")?;
    if key.is_empty() || key.len() > 160 || !key.bytes().all(|b| b.is_ascii_graphic()) {
        return Err("idempotency_key_invalid".into());
    }
    Ok(key)
}

const MAX_COMMAND_BODY_BYTES: usize = 65536;

fn validate_body_size(body: &Value, max_bytes: usize) -> Result<(), String> {
    if serde_json::to_vec(body).map_err(|_| "command_invalid")?.len() > max_bytes {
        return Err("command_too_large".into());
    }
    Ok(())
}

fn validate_authorized_request<'a>(
    request: &'a HubRequest,
    requires_idempotency: bool,
    allows_empty_body: bool,
) -> Result<ValidatedRequest<'a>, String> {
    match request.method.as_str() {
        "GET" => Ok(ValidatedRequest::Get),
        "DELETE" => {
            if let Some(body) = request.body.as_ref() {
                validate_body_size(body, MAX_COMMAND_BODY_BYTES)?;
            } else if !allows_empty_body {
                return Err("command_body_required".into());
            }
            if requires_idempotency || request.idempotency_key.is_some() {
                let key = validate_idempotency_key(request.idempotency_key.as_deref())?;
                Ok(ValidatedRequest::Command(key, request.body.as_ref()))
            } else {
                Ok(ValidatedRequest::Direct(request.body.as_ref()))
            }
        }
        "POST" | "PATCH" => {
            let body = request.body.as_ref().ok_or("command_body_required")?;
            let is_file_edit = security::is_file_edit_route(&request.method, &request.route);
            let max_body_bytes = if is_file_edit {
                MAX_FILE_EDIT_BYTES
            } else {
                MAX_COMMAND_BODY_BYTES
            };
            validate_body_size(body, max_body_bytes)?;
            if security::is_readonly_post(&request.method, &request.route) {
                return Ok(ValidatedRequest::Direct(Some(body)));
            }
            let decoded = security::decode_route_parts(&request.route).ok_or("route_not_allowed")?;
            let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
            if matches!(parts.as_slice(), ["", "api", "projects", _, "releases"]) {
                let map = body.as_object().ok_or("release_request_invalid")?;
                if map
                    .keys()
                    .any(|k| !matches!(k.as_str(), "validation_operation_id" | "delivery_id"))
                {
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
            if matches!(
                parts.as_slice(),
                ["", "api", "projects", _, "environments", _, "configurations"]
            ) {
                if let Some(slots) = body
                    .get("configuration")
                    .and_then(|value| value.get("secret_refs"))
                    .filter(|v| !v.is_null())
                {
                    validate_secret_refs(slots)?;
                }
            }
            if matches!(
                parts.as_slice(),
                ["", "api", "projects", _, "environments", _, "rollbacks" | "prepare-deployment"]
            ) {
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
                        let value = body
                            .get("repository_url")
                            .and_then(Value::as_str)
                            .ok_or("git_repository_url_invalid")?;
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
            let key = validate_idempotency_key(request.idempotency_key.as_deref())?;
            if is_file_edit {
                Ok(ValidatedRequest::DirectCommand(key, Some(body)))
            } else {
                Ok(ValidatedRequest::Command(key, Some(body)))
            }
        }
        _ => Err("route_not_allowed".into()),
    }
}

fn validate(request: &HubRequest) -> Result<ValidatedRequest<'_>, String> {
    if !security::route_allowed(&request.method, &request.route) {
        return Err("route_not_allowed".into());
    }
    let requires_idempotency = security::route_requires_idempotency(&request.method, &request.route);
    let allows_empty_body = security::route_allows_empty_body(&request.method, &request.route);
    validate_authorized_request(request, requires_idempotency, allows_empty_body)
}

/// 直接采信后端中间件统一返回的 `X-CloudHelm-Command-Id` 响应头，不再猜测响应体字段。
pub fn registered_command_id(reply: &Reply) -> Option<&str> {
    if !(200..500).contains(&reply.status) {
        return None;
    }
    reply
        .command_id
        .as_deref()
        .map(str::trim)
        .filter(|id| !id.is_empty())
}

pub fn confirmed_rejection_code(reply: &Reply) -> Option<&str> {
    if !matches!(reply.status, 403 | 404 | 409 | 422) {
        return None;
    }
    let map = reply.body.as_object()?;
    if map
        .keys()
        .any(|k| !matches!(k.as_str(), "code" | "message" | "hint" | "blocking_object_ids"))
    {
        return None;
    }
    if let Some(message) = map.get("message") {
        if !(message.is_string() || message.is_null()) {
            return None;
        }
    }
    if let Some(hint) = map.get("hint") {
        if !(hint.is_string() || hint.is_null()) {
            return None;
        }
    }
    if let Some(ids) = map.get("blocking_object_ids") {
        let arr = ids.as_array()?;
        if !arr.iter().all(|v| v.as_str().is_some()) {
            return None;
        }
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
    if matches!(
        code,
        "idempotency_digest_conflict" | "idempotency_scope_mismatch" | "command_conflict"
    ) {
        return None;
    }
    Some(code)
}

async fn send(
    app: &AppHandle,
    state: &HubState,
    journal: &JournalStore,
    session: &Session,
    request: &HubRequest,
    validated: ValidatedRequest<'_>,
) -> Result<HubReply, String> {
    let method = reqwest::Method::from_bytes(request.method.as_bytes()).map_err(|_| "method_invalid")?;
    let is_file_edit = security::is_file_edit_route(&request.method, &request.route);
    let is_file_read = security::is_file_read_route(&request.method, &request.route);
    let timeout = if request.route.ends_with("/readiness") || request.route.ends_with("/approvals") {
        120
    } else if request.route.ends_with("/deployment-requirements")
        || request.route.ends_with("/adoptions")
        || request.route.ends_with("/project-tasks")
        || request.route.ends_with("/rework")
    {
        // 托管 Git 读取提交和核对文件清单最多用 60 秒。
        75
    } else if is_file_edit || is_file_read {
        45
    } else if request.route.ends_with("/github-actions/dispatch") {
        // Hub 触发最多等 32 秒，按原操作查询最多等 22 秒，另留 10 秒给网络和 Hub。
        42
    } else if request.route.contains("/github-actions/") && request.route.ends_with("/refresh") {
        32
    } else if (request.route.contains("/notification-channels/") && request.route.ends_with("/test"))
        || request.route.ends_with("/rollbacks")
        || request.route.ends_with("/prepare-deployment")
    {
        35
    } else if request.route.ends_with("/backups")
        || request.route.ends_with("/restore")
        || request.route.contains("/backups/")
        || request.route.contains("/restores/")
        || request.route.ends_with("/restarts")
        || request.route.contains("/restarts/")
    {
        30
    } else {
        15
    };
    let mut builder = session
        .client
        .request(method, format!("{}{}", session.base, request.route))
        .bearer_auth(&session.token)
        .header("X-CloudHelm-Api-Schema", API_SCHEMA)
        .timeout(Duration::from_secs(timeout));
    let (command_key, journaled) = match validated {
        ValidatedRequest::Get => (None, false),
        ValidatedRequest::Direct(opt_body) => {
            if let Some(body) = opt_body {
                builder = builder.json(body);
            }
            (None, false)
        }
        ValidatedRequest::DirectCommand(key, opt_body) => {
            builder = builder.header("Idempotency-Key", key);
            if let Some(body) = opt_body {
                builder = builder.json(body);
            }
            (Some(key), false)
        }
        ValidatedRequest::Command(key, opt_body) => {
            builder = builder.header("Idempotency-Key", key);
            if let Some(body) = opt_body {
                builder = builder.json(body);
            }
            (Some(key), true)
        }
    };
    selected_session(state, &session.generation)?;
    let response = builder.send().await.map_err(|_| "request_unconfirmed")?;
    let allow_markdown = security::is_markdown_route(&request.method, &request.route);
    let max_reply_bytes = if is_file_read {
        MAX_FILE_READ_BYTES
    } else {
        MAX_BYTES
    };
    let reply = bounded_reply_with_mode(response, allow_markdown, max_reply_bytes).await?;
    if reply.status == 401 {
        revoke_conv_cache_on_401(app, state, &session.generation, &session.account).await;
    }
    let result = if let Some((key, command_id)) = command_key
        .and_then(|key| registered_command_id(&reply).map(|id| (key, id.to_owned())))
    {
        let stored = if journaled {
            journal
                .record(
                    app,
                    session.account.clone(),
                    key.to_owned(),
                    command_id.clone(),
                    reply,
                )
                .await?
        } else {
            reply
        };
        HubReply::Confirmed {
            receipt: CommandReceipt {
                command_id,
                idempotency_key: key.to_owned(),
                status: stored.status,
                result: stored.body,
                affected_domains: stored.affected_domains,
                affected_binding_ids: stored.affected_binding_ids,
            },
        }
    } else if let Some((key, code)) = command_key
        .and_then(|key| confirmed_rejection_code(&reply).map(|c| (key, c.to_owned())))
    {
        let stored = if journaled {
            journal
                .record_rejection(
                    app,
                    session.account.clone(),
                    key.to_owned(),
                    code.clone(),
                    reply,
                )
                .await?
        } else {
            reply
        };
        let message = stored
            .body
            .get("message")
            .and_then(Value::as_str)
            .map(str::to_owned);
        let hint = stored
            .body
            .get("hint")
            .and_then(Value::as_str)
            .map(str::to_owned);
        HubReply::Rejected {
            rejection: CommandRejection {
                idempotency_key: key.to_owned(),
                status: stored.status,
                code,
                message,
                hint,
                result: stored.body,
            },
        }
    } else {
        HubReply::Unconfirmed {
            status: reply.status,
            body: reply.body,
            receipt: (),
        }
    };
    selected_session(state, &session.generation)?;
    Ok(result)
}

#[tauri::command]
pub async fn hub_request(
    window: WebviewWindow,
    app: AppHandle,
    state: State<'_, HubState>,
    journal: State<'_, JournalStore>,
    generation: String,
    request: HubRequest,
) -> Result<HubReply, String> {
    security::trusted(&window)?;
    let current = selected_session(&state, &generation)?;
    let validated = validate(&request)?;
    if let ValidatedRequest::Command(key, _) = validated {
        journal
            .prepare(&app, current.account.clone(), request.clone(), key.to_owned())
            .await?;
    }
    send(&app, &state, &journal, &current, &request, validated).await
}

#[tauri::command]
pub async fn hub_retry(
    window: WebviewWindow,
    app: AppHandle,
    state: State<'_, HubState>,
    journal: State<'_, JournalStore>,
    generation: String,
    key: String,
) -> Result<HubReply, String> {
    security::trusted(&window)?;
    let current = selected_session(&state, &generation)?;
    let request = journal.get(&app, current.account.clone(), key).await?;
    selected_session(&state, &generation)?;
    let validated = validate(&request)?;
    // 即使本地已有回执，重放前也重新校验当前会话权限与有效性。
    send(&app, &state, &journal, &current, &request, validated).await
}

#[tauri::command]
pub async fn hub_pending(
    window: WebviewWindow,
    app: AppHandle,
    state: State<'_, HubState>,
    journal: State<'_, JournalStore>,
    generation: String,
) -> Result<Vec<HubRequest>, String> {
    security::trusted(&window)?;
    let current = selected_session(&state, &generation)?;
    let requests = journal.load(&app, current.account.clone()).await?;
    selected_session(&state, &generation)?;
    Ok(requests)
}

#[tauri::command]
pub async fn hub_submit_secret(
    window: WebviewWindow,
    state: State<'_, HubState>,
    generation: String,
    route: String,
    body: Value,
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
        Some(
            reqwest::Client::builder()
                .redirect(reqwest::redirect::Policy::none())
                .connect_timeout(Duration::from_secs(5))
                .timeout(timeout)
                .build()
                .map_err(|_| "hub_client_unavailable")?,
        )
    } else {
        None
    };
    let client = long_client.as_ref().unwrap_or(&session.client);
    // 刻意绕开 commands.sqlite3，确保 API 密钥与 SSH 凭据明文绝不落盘。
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
    if reply.status == 401 {
        revoke_conv_cache_on_401(window.app_handle(), &state, &session.generation, &session.account)
            .await;
    }
    Ok(reply)
}

#[tauri::command]
pub async fn hub_ack(
    window: WebviewWindow,
    app: AppHandle,
    state: State<'_, HubState>,
    journal: State<'_, JournalStore>,
    generation: String,
    key: String,
) -> Result<(), String> {
    security::trusted(&window)?;
    let current = selected_session(&state, &generation)?;
    journal.settle(&app, current.account, key).await
}

#[tauri::command]
pub async fn hub_conv_cache_read_tail(
    window: WebviewWindow,
    state: State<'_, HubState>,
    project_id: String,
    task_id: String,
    session_id: String,
    limit: u32,
) -> Result<TailReadResult, String> {
    security::trusted(&window)?;
    let Some(cache) = active_conv_cache(&state) else {
        return Ok(TailReadResult::empty());
    };
    if !security::is_safe_segment(&project_id)
        || !security::is_safe_segment(&task_id)
        || !security::is_safe_segment(&session_id)
    {
        return Ok(TailReadResult::empty());
    }
    tauri::async_runtime::spawn_blocking(move || {
        cache.read_tail(&project_id, &task_id, &session_id, limit as usize)
    })
    .await
    .map_err(|_| "conv_cache_unavailable".to_owned())?
}

#[tauri::command]
pub async fn hub_conv_cache_read_before(
    window: WebviewWindow,
    state: State<'_, HubState>,
    project_id: String,
    task_id: String,
    session_id: String,
    before_turn_seq: i64,
    limit: u32,
) -> Result<BeforeReadResult, String> {
    security::trusted(&window)?;
    let Some(cache) = active_conv_cache(&state) else {
        return Ok(BeforeReadResult::miss());
    };
    if !security::is_safe_segment(&project_id)
        || !security::is_safe_segment(&task_id)
        || !security::is_safe_segment(&session_id)
    {
        return Ok(BeforeReadResult::miss());
    }
    tauri::async_runtime::spawn_blocking(move || {
        cache.read_before(
            &project_id,
            &task_id,
            &session_id,
            before_turn_seq,
            limit as usize,
        )
    })
    .await
    .map_err(|_| "conv_cache_unavailable".to_owned())?
}

#[tauri::command]
#[allow(clippy::too_many_arguments)]
pub async fn hub_conv_cache_put_turns(
    window: WebviewWindow,
    state: State<'_, HubState>,
    project_id: String,
    task_id: String,
    session_id: String,
    items: Vec<Value>,
    range_start: Option<i64>,
    range_end: Option<i64>,
    reached_start: Option<bool>,
    stream_cursor: Option<i64>,
) -> Result<(), String> {
    security::trusted(&window)?;
    let Some(cache) = active_conv_cache(&state) else {
        return Ok(());
    };
    if !security::is_safe_segment(&project_id)
        || !security::is_safe_segment(&task_id)
        || !security::is_safe_segment(&session_id)
    {
        return Ok(());
    }
    tauri::async_runtime::spawn_blocking(move || {
        cache.put_turns(PutTurnsParams {
            project_id: &project_id,
            task_id: &task_id,
            session_id: &session_id,
            items: &items,
            range_start,
            range_end,
            reached_start: reached_start.unwrap_or(false),
            stream_cursor,
        })
    })
    .await
    .map_err(|_| "conv_cache_unavailable".to_owned())?
}

#[tauri::command]
pub async fn hub_conv_cache_read_tool_io(
    window: WebviewWindow,
    state: State<'_, HubState>,
    project_id: String,
    task_id: String,
    session_id: String,
    tool_call_id: String,
) -> Result<Option<Value>, String> {
    security::trusted(&window)?;
    let Some(cache) = active_conv_cache(&state) else {
        return Ok(None);
    };
    if !security::is_safe_segment(&project_id)
        || !security::is_safe_segment(&task_id)
        || !security::is_safe_segment(&session_id)
        || !security::is_safe_segment(&tool_call_id)
    {
        return Ok(None);
    }
    tauri::async_runtime::spawn_blocking(move || {
        cache.read_tool_io(&project_id, &task_id, &session_id, &tool_call_id)
    })
    .await
    .map_err(|_| "conv_cache_unavailable".to_owned())?
}

#[tauri::command]
pub async fn hub_conv_cache_put_tool_io(
    window: WebviewWindow,
    state: State<'_, HubState>,
    project_id: String,
    task_id: String,
    session_id: String,
    tool_call_id: String,
    payload: Value,
) -> Result<(), String> {
    security::trusted(&window)?;
    let Some(cache) = active_conv_cache(&state) else {
        return Ok(());
    };
    if !security::is_safe_segment(&project_id)
        || !security::is_safe_segment(&task_id)
        || !security::is_safe_segment(&session_id)
        || !security::is_safe_segment(&tool_call_id)
    {
        return Ok(());
    }
    tauri::async_runtime::spawn_blocking(move || {
        cache.put_tool_io(&project_id, &task_id, &session_id, &tool_call_id, &payload)
    })
    .await
    .map_err(|_| "conv_cache_unavailable".to_owned())?
}

#[tauri::command]
pub async fn hub_conv_cache_purge_project(
    window: WebviewWindow,
    state: State<'_, HubState>,
    project_id: String,
) -> Result<(), String> {
    security::trusted(&window)?;
    let Some(cache) = active_conv_cache(&state) else {
        return Ok(());
    };
    if !security::is_safe_segment(&project_id) {
        return Ok(());
    }
    tauri::async_runtime::spawn_blocking(move || cache.purge_project(&project_id))
        .await
        .map_err(|_| "conv_cache_unavailable".to_owned())?
}

#[tauri::command]
pub async fn hub_conv_cache_purge_task(
    window: WebviewWindow,
    state: State<'_, HubState>,
    task_id: String,
) -> Result<(), String> {
    security::trusted(&window)?;
    let Some(cache) = active_conv_cache(&state) else {
        return Ok(());
    };
    if !security::is_safe_segment(&task_id) {
        return Ok(());
    }
    tauri::async_runtime::spawn_blocking(move || cache.purge_task(&task_id))
        .await
        .map_err(|_| "conv_cache_unavailable".to_owned())?
}

#[tauri::command]
pub async fn hub_conv_cache_purge_session(
    window: WebviewWindow,
    state: State<'_, HubState>,
    session_id: String,
) -> Result<(), String> {
    security::trusted(&window)?;
    let Some(cache) = active_conv_cache(&state) else {
        return Ok(());
    };
    if !security::is_safe_segment(&session_id) {
        return Ok(());
    }
    tauri::async_runtime::spawn_blocking(move || cache.purge_session(&session_id))
        .await
        .map_err(|_| "conv_cache_unavailable".to_owned())?
}

#[cfg(test)]
mod tests {
    use super::{
        clear_agent_stream, clear_service_logs_stream, clear_stream, confirmed_rejection_code,
        format_api_error_for_ipc, parse_csv_header, parse_window_theme, registered_command_id,
        replace_agent_stream, replace_service_logs_stream, replace_stream, resolve_session,
        validate, validate_authorized_request, validate_external_url, HubRequest, HubState, Reply,
        Session, ValidatedRequest,
    };
    use reqwest::header::{HeaderMap, HeaderValue};
    use serde_json::json;
    use std::sync::{
        atomic::{AtomicBool, Ordering},
        mpsc, Arc,
    };
    use std::time::Duration;

    fn make_reply(status: u16, body: serde_json::Value, command_id: Option<&str>) -> Reply {
        Reply {
            status,
            body,
            command_id: command_id.map(str::to_owned),
            affected_domains: Vec::new(),
            affected_binding_ids: Vec::new(),
        }
    }

    #[test]
    fn github_actions_journals_every_command_and_uses_explicit_command_header() {
        for suffix in ["link", "dispatch", "actions-1/refresh"] {
            let mut request = HubRequest {
                method: "POST".into(),
                route: format!("/api/projects/p1/github-actions/{suffix}"),
                body: Some(json!({})),
                idempotency_key: None,
            };
            assert_eq!(validate(&request).err().as_deref(), Some("idempotency_key_required"));
            request.idempotency_key = Some("request-key".into());
            assert!(matches!(validate(&request), Ok(ValidatedRequest::Command(..))));
        }
        let reply = make_reply(200, json!({"operation_id":"actions-1"}), Some("refresh-2"));
        assert_eq!(registered_command_id(&reply), Some("refresh-2"));
    }

    #[test]
    fn delete_validation_supports_optional_body_and_idempotency() {
        // 已从 OpenAPI 移除的 DELETE 镜像凭据路由由统一白名单拦截，不再前后矛盾
        let stale_delete = HubRequest {
            method: "DELETE".into(),
            route: "/api/projects/p1/registry-credentials/rc-1".into(),
            body: None,
            idempotency_key: None,
        };
        assert_eq!(validate(&stale_delete).err().as_deref(), Some("route_not_allowed"));

        // 校验 validate_authorized_request 对 DELETE 的统一支持：允许空 body 或 JSON body，按需校验幂等键
        let delete_no_body = HubRequest {
            method: "DELETE".into(),
            route: "/api/projects/p1/example/item-1".into(),
            body: None,
            idempotency_key: None,
        };
        assert!(matches!(
            validate_authorized_request(&delete_no_body, false, true),
            Ok(ValidatedRequest::Direct(None))
        ));
        assert_eq!(
            validate_authorized_request(&delete_no_body, true, true).err().as_deref(),
            Some("idempotency_key_required")
        );
        assert_eq!(
            validate_authorized_request(&delete_no_body, false, false).err().as_deref(),
            Some("command_body_required")
        );

        let delete_with_key_no_body = HubRequest {
            method: "DELETE".into(),
            route: "/api/projects/p1/example/item-1".into(),
            body: None,
            idempotency_key: Some("del-key-1".into()),
        };
        assert!(matches!(
            validate_authorized_request(&delete_with_key_no_body, true, true),
            Ok(ValidatedRequest::Command("del-key-1", None))
        ));

        let delete_with_json_body = HubRequest {
            method: "DELETE".into(),
            route: "/api/projects/p1/example/item-1".into(),
            body: Some(json!({ "reason": "obsolete" })),
            idempotency_key: Some("del-key-2".into()),
        };
        assert!(matches!(
            validate_authorized_request(&delete_with_json_body, true, false),
            Ok(ValidatedRequest::Command("del-key-2", Some(_)))
        ));
    }

    #[test]
    fn agent_session_commands_require_json_body_and_idempotency_while_stream_uses_dedicated_channel() {
        for route in [
            "/api/tasks/t1/agent-sessions/s1/timeline",
            "/api/tasks/t1/agent-sessions/s1/tools/tc1",
        ] {
            let get_req = HubRequest {
                method: "GET".into(),
                route: route.into(),
                body: None,
                idempotency_key: None,
            };
            assert!(matches!(validate(&get_req), Ok(ValidatedRequest::Get)));
        }

        let stream_req = HubRequest {
            method: "GET".into(),
            route: "/api/tasks/t1/agent-sessions/s1/stream?after=0".into(),
            body: None,
            idempotency_key: None,
        };
        assert_eq!(validate(&stream_req).err().as_deref(), Some("route_not_allowed"));

        for (method, route) in [
            ("POST", "/api/tasks/t1/agent-sessions/s1/messages"),
            ("PATCH", "/api/tasks/t1/agent-sessions/s1/messages/m1"),
            ("DELETE", "/api/tasks/t1/agent-sessions/s1/messages/m1"),
            ("POST", "/api/tasks/t1/agent-sessions/s1/stop"),
        ] {
            let empty_body = HubRequest {
                method: method.into(),
                route: route.into(),
                body: None,
                idempotency_key: Some("sess-cmd-key".into()),
            };
            assert_eq!(
                validate(&empty_body).err().as_deref(),
                Some("command_body_required"),
                "会话写命令必须拒绝空体: {method} {route}"
            );

            let missing_key = HubRequest {
                method: method.into(),
                route: route.into(),
                body: Some(json!({
                    "expected_version": 1,
                    "expected_control_revision": 1,
                    "expected_input_validity_revision": 1,
                })),
                idempotency_key: None,
            };
            assert_eq!(
                validate(&missing_key).err().as_deref(),
                Some("idempotency_key_required"),
                "会话写命令必须校验幂等键: {method} {route}"
            );

            let valid = HubRequest {
                method: method.into(),
                route: route.into(),
                body: Some(json!({
                    "expected_version": 1,
                    "expected_control_revision": 1,
                    "expected_input_validity_revision": 1,
                })),
                idempotency_key: Some("sess-cmd-key".into()),
            };
            assert!(
                matches!(validate(&valid), Ok(ValidatedRequest::Command("sess-cmd-key", Some(_)))),
                "合法会话写命令应放行: {method} {route}"
            );
        }
    }

    #[test]
    fn checks_delivery_references_and_release_payload_before_journaling() {
        let mut cfg_req = HubRequest {
            method: "POST".into(),
            route: "/api/projects/p1/environments/env/configurations".into(),
            body: None,
            idempotency_key: Some("delivery-key".into()),
        };
        for value in [
            "not-a-reference",
            "postgresql://invalid",
            "secret://path",
            "secret://path@v",
        ] {
            cfg_req.body = Some(json!({ "configuration": {"secret_refs":{"DATABASE_URL":value}} }));
            assert_eq!(validate(&cfg_req).err().as_deref(), Some("secret_reference_invalid"));
        }
        cfg_req.body =
            Some(json!({ "configuration": {"secret_refs":{"DATABASE_URL":"secret://reference/db-app-url@v1"}} }));
        assert!(matches!(validate(&cfg_req), Ok(ValidatedRequest::Command(..))));

        let mut rel_req = HubRequest {
            method: "POST".into(),
            route: "/api/projects/p1/releases".into(),
            body: Some(json!({ "verification_configuration": {"secret_refs":{"DATABASE_URL":"secret://reference/db-app-url@v1"}} })),
            idempotency_key: Some("release-key".into()),
        };
        assert_eq!(validate(&rel_req).err().as_deref(), Some("release_request_invalid"));
        rel_req.body = Some(json!({}));
        assert_eq!(
            validate(&rel_req).err().as_deref(),
            Some("release_validation_operation_required")
        );
        rel_req.body = Some(json!({ "validation_operation_id": "val-op-1", "delivery_id": "del-1" }));
        assert!(matches!(validate(&rel_req), Ok(ValidatedRequest::Command(..))));
    }

    #[test]
    fn rejects_unsafe_git_imports_before_journal_preparation() {
        let mut request = HubRequest {
            method: "POST".into(),
            route: "/api/projects/p1/repositories".into(),
            body: None,
            idempotency_key: Some("import-key".into()),
        };
        for invalid in [
            "https://TEST_MARKER_NO_SECRET@git.example.test/repo.git",
            "https://user:TEST_MARKER_NO_SECRET@git.example.test/repo.git",
            "https://@git.example.test/repo.git",
            "https://git.example.test/repo?TEST_MARKER_NO_SECRET",
            "https://git.example.test/repo#TEST_MARKER_NO_SECRET",
            "https://git.example.test:99999/repo",
            "https:///git.example.test/repo",
            "https://git.example.test/bad%zz",
            "https://git.example.test\\repo",
            "https://git.example.test/repo\n",
            "http://localhost/repo",
            "ssh://user:pass@git.example.test/repo.git",
            "ssh://git.example.test/../etc/passwd",
            "git@git.example.test:-flag",
            "git@git.example.test:../repo.git",
            "file:///var/tmp/repo",
            "/var/tmp/repo",
            "C:\\temp\\repo",
        ] {
            request.body = Some(json!({ "expected_project_revision": 1, "repository_url": invalid }));
            assert_eq!(validate(&request).err().as_deref(), Some("git_repository_url_invalid"));
        }
        for valid in [
            "https://git.example.test/repo.git",
            "ssh://git@git.example.test/org/repo.git",
            "ssh://git.example.test/repo.git",
            "git@git.example.test:org/repo.git",
        ] {
            request.body = Some(json!({ "expected_project_revision": 1, "repository_url": valid }));
            assert!(matches!(validate(&request), Ok(ValidatedRequest::Command(..))));
        }

        request.body = Some(json!({
            "expected_project_revision": 1,
            "source_kind": "empty_repo",
            "target_branch": "refs/heads/main",
            "source_prefix": "",
        }));
        assert!(matches!(validate(&request), Ok(ValidatedRequest::Command(..))));
        request.body = Some(json!({
            "expected_project_revision": 1,
            "source_kind": "empty_repo",
            "repository_url": "https://git.example.test/repo.git",
        }));
        assert_eq!(
            validate(&request).err().as_deref(),
            Some("empty_repo_unexpected_remote_fields")
        );
    }

    #[test]
    fn registered_command_id_reads_explicit_header_only() {
        assert_eq!(
            registered_command_id(&make_reply(200, json!({}), Some("cmd-explicit-1"))),
            Some("cmd-explicit-1")
        );
        assert_eq!(
            registered_command_id(&make_reply(202, json!({}), Some("  cmd-explicit-2  "))),
            Some("cmd-explicit-2")
        );
        assert_eq!(
            registered_command_id(&make_reply(409, json!({ "code": "conflict" }), Some("cmd-409"))),
            Some("cmd-409")
        );
        // 缺少显式头时不再猜测响应体字段
        assert_eq!(
            registered_command_id(&make_reply(200, json!({ "command_id": "body-only" }), None)),
            None
        );
        assert_eq!(
            registered_command_id(&make_reply(200, json!({}), Some("   "))),
            None
        );
        // 5xx 不得视为已确认命令
        assert_eq!(
            registered_command_id(&make_reply(500, json!({}), Some("cmd-500"))),
            None
        );
    }

    #[test]
    fn parses_csv_headers_for_affected_domains_and_bindings() {
        let mut headers = HeaderMap::new();
        headers.insert(
            "x-cloudhelm-affected-domains",
            HeaderValue::from_static("tasks, overview, tasks , , deliveries"),
        );
        headers.insert(
            "x-cloudhelm-affected-bindings",
            HeaderValue::from_static("binding-prod, binding-staging"),
        );
        assert_eq!(
            parse_csv_header(&headers, "x-cloudhelm-affected-domains"),
            vec!["tasks", "overview", "deliveries"]
        );
        assert_eq!(
            parse_csv_header(&headers, "x-cloudhelm-affected-bindings"),
            vec!["binding-prod", "binding-staging"]
        );
        assert!(parse_csv_header(&headers, "x-missing").is_empty());
    }

    #[test]
    fn patch_project_rename_and_preview_commands_require_body_and_key() {
        let mut rename = HubRequest {
            method: "PATCH".into(),
            route: "/api/projects/p1".into(),
            body: None,
            idempotency_key: Some("rename-key".into()),
        };
        assert_eq!(validate(&rename).err().as_deref(), Some("command_body_required"));
        rename.body = Some(json!({ "expected_project_revision": 2, "name": "新项目名" }));
        rename.idempotency_key = None;
        assert_eq!(validate(&rename).err().as_deref(), Some("idempotency_key_required"));
        rename.idempotency_key = Some("rename-key".into());
        assert!(matches!(validate(&rename), Ok(ValidatedRequest::Command("rename-key", Some(_)))));

        // pairing-codes 为非记账 POST（不写 SQLite 命令账本）
        let pairing = HubRequest {
            method: "POST".into(),
            route: "/api/auth/pairing-codes".into(),
            body: Some(json!({})),
            idempotency_key: None,
        };
        assert!(matches!(validate(&pairing), Ok(ValidatedRequest::Direct(Some(_)))));

        let access_req = HubRequest {
            method: "GET".into(),
            route: "/api/preview-environments/env-1/access-request".into(),
            body: None,
            idempotency_key: None,
        };
        assert!(matches!(validate(&access_req), Ok(ValidatedRequest::Get)));
    }

    #[test]
    fn recognizes_bounded_api_error_rejections_including_chinese_message_and_hint() {
        assert_eq!(
            confirmed_rejection_code(&make_reply(
                409,
                json!({
                    "code": "human_test_not_active",
                    "message": "当前人工测试会话未处于进行中状态",
                    "hint": "请先刷新任务详情核对当前测试会话。",
                }),
                None,
            )),
            Some("human_test_not_active")
        );
        assert_eq!(
            confirmed_rejection_code(&make_reply(
                422,
                json!({
                    "code": "request_schema_invalid",
                    "message": "请求参数不符合接口要求",
                    "hint": null,
                    "blocking_object_ids": ["t1"],
                }),
                None,
            )),
            Some("request_schema_invalid")
        );
        assert_eq!(
            confirmed_rejection_code(&make_reply(
                403,
                json!({ "code": "human_test_assigned_tester_required" }),
                None,
            )),
            Some("human_test_assigned_tester_required")
        );
        assert_eq!(
            confirmed_rejection_code(&make_reply(404, json!({ "code": "not_found" }), None)),
            Some("not_found")
        );
        assert_eq!(
            confirmed_rejection_code(&make_reply(409, json!({ "code": "idempotency_digest_conflict" }), None)),
            None
        );
        assert_eq!(
            confirmed_rejection_code(&make_reply(409, json!({ "code": "idempotency_scope_mismatch" }), None)),
            None
        );
        assert_eq!(
            confirmed_rejection_code(&make_reply(409, json!({ "code": "command_conflict" }), None)),
            None
        );
        assert_eq!(
            confirmed_rejection_code(&make_reply(401, json!({ "code": "authentication_required" }), None)),
            None
        );
        assert_eq!(
            confirmed_rejection_code(&make_reply(409, json!({ "code": "conflict", "message": 123 }), None)),
            None
        );
        assert_eq!(
            confirmed_rejection_code(&make_reply(409, json!({ "code": "conflict", "extra": true }), None)),
            None
        );
        assert_eq!(
            confirmed_rejection_code(&make_reply(409, json!({ "code": "BAD_CODE" }), None)),
            None
        );

        // 登录等专用认证错误需完整保留 code / message / hint 透传给前端
        let locked = make_reply(
            401,
            json!({
                "code": "account_temporarily_locked",
                "message": "密码连续输入错误过多，账号已临时锁定",
                "hint": "请 5 分钟后再试或使用管理员签发的一次性配对码登录。",
            }),
            None,
        );
        let serialized = format_api_error_for_ipc(&locked, "authentication_failed");
        let parsed: serde_json::Value = serde_json::from_str(&serialized).unwrap();
        assert_eq!(parsed["code"], "account_temporarily_locked");
        assert_eq!(parsed["status"], 401);
        assert_eq!(parsed["message"], "密码连续输入错误过多，账号已临时锁定");
        assert!(parsed["hint"].as_str().unwrap().contains("配对码"));
    }

    #[test]
    fn backup_restore_and_channel_test_validation() {
        let test_req = HubRequest {
            method: "POST".into(),
            route: "/api/projects/p1/environments/b1/notification-channels/ch-1/test".into(),
            body: Some(json!({})),
            idempotency_key: None,
        };
        assert!(matches!(validate(&test_req), Ok(ValidatedRequest::Direct(Some(_)))));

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
            assert!(
                matches!(validate(&cmd), Ok(ValidatedRequest::Command("k-1", Some(_)))),
                "expected command: {route}"
            );
        }

        // 回滚请求可选携带 secret_refs 时，必须校验版本化密钥引用格式。
        let mut rollback_req = HubRequest {
            method: "POST".into(),
            route: "/api/projects/p1/environments/b1/rollbacks".into(),
            body: Some(json!({ "target_release_id": "rel-1", "secret_refs": { "DB_PASS": "plaintext" } })),
            idempotency_key: Some("k-rb".into()),
        };
        assert_eq!(validate(&rollback_req).err().as_deref(), Some("secret_reference_invalid"));
        rollback_req.body =
            Some(json!({ "target_release_id": "rel-1", "secret_refs": { "DB_PASS": "secret://env/db-pass@v2" } }));
        assert!(matches!(validate(&rollback_req), Ok(ValidatedRequest::Command("k-rb", Some(_)))));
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
        let tracker = AbortTracker {
            dropped: Arc::clone(&dropped),
            notify: tx,
        };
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
        rx1.recv_timeout(Duration::from_secs(2))
            .expect("旧项目同步流应被取消");

        clear_stream(&state, Some("sync-1")).unwrap();
        assert_eq!(
            state.stream.lock().unwrap().as_ref().map(|(id, _)| id.as_str()),
            Some("sync-2")
        );
        assert!(!d2.load(Ordering::SeqCst));

        clear_stream(&state, Some("sync-2")).unwrap();
        assert!(state.stream.lock().unwrap().is_none());
        rx2.recv_timeout(Duration::from_secs(2))
            .expect("匹配 ID 退订后应取消当前同步流");

        let (h3, _d3, rx3) = spawn_tracked_task();
        replace_stream(&state, "1", "sync-3".into(), h3).unwrap();
        clear_stream(&state, None).unwrap();
        assert!(state.stream.lock().unwrap().is_none());
        rx3.recv_timeout(Duration::from_secs(2))
            .expect("传 None 退订后应无条件取消当前同步流");
    }

    #[test]
    fn clear_agent_stream_respects_subscription_id() {
        let state = state_with_generation("1");

        let (h1, _d1, rx1) = spawn_tracked_task();
        replace_agent_stream(&state, "1", "sub-1".into(), h1).unwrap();

        let (h2, d2, rx2) = spawn_tracked_task();
        replace_agent_stream(&state, "1", "sub-2".into(), h2).unwrap();
        rx1.recv_timeout(Duration::from_secs(2)).expect("旧流应被取消");

        clear_agent_stream(&state, Some("sub-1")).unwrap();
        assert_eq!(
            state
                .agent_stream
                .lock()
                .unwrap()
                .as_ref()
                .map(|(id, _)| id.as_str()),
            Some("sub-2")
        );
        assert!(!d2.load(Ordering::SeqCst));

        clear_agent_stream(&state, Some("sub-2")).unwrap();
        assert!(state.agent_stream.lock().unwrap().is_none());
        rx2.recv_timeout(Duration::from_secs(2))
            .expect("匹配 ID 退订后应取消当前流");

        let (h3, _d3, rx3) = spawn_tracked_task();
        replace_agent_stream(&state, "1", "sub-3".into(), h3).unwrap();
        clear_agent_stream(&state, None).unwrap();
        assert!(state.agent_stream.lock().unwrap().is_none());
        rx3.recv_timeout(Duration::from_secs(2))
            .expect("传 None 退订后应无条件取消当前流");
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
            state
                .service_logs_stream
                .lock()
                .unwrap()
                .as_ref()
                .map(|(id, _)| id.as_str()),
            Some("log-2")
        );
        assert!(!d2.load(Ordering::SeqCst));

        clear_service_logs_stream(&state, Some("log-2")).unwrap();
        assert!(state.service_logs_stream.lock().unwrap().is_none());
        rx2.recv_timeout(Duration::from_secs(2))
            .expect("匹配 ID 退订后应取消日志流");

        let (h3, _d3, rx3) = spawn_tracked_task();
        replace_service_logs_stream(&state, "1", "log-3".into(), h3).unwrap();
        clear_service_logs_stream(&state, None).unwrap();
        assert!(state.service_logs_stream.lock().unwrap().is_none());
        rx3.recv_timeout(Duration::from_secs(2))
            .expect("传 None 退订后应无条件取消日志流");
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

    #[test]
    fn conv_cache_lifecycle_hooks_enforce_login_detach_and_401_destroy() {
        use super::{active_conv_cache, close_conv_cache_on_exit, take_conv_cache_for_generation};
        use crate::conv_cache::{ConvCacheHandle, PutTurnsParams, DEFAULT_MAX_ACCOUNT_BYTES};
        use crate::conv_crypto::{compute_scope_id_from_account, random_key};
        use zeroize::Zeroizing;

        let root = std::env::temp_dir().join(format!(
            "cloudhelm-bridge-conv-lifecycle-{}",
            std::process::id()
        ));
        let _ = std::fs::remove_dir_all(&root);
        let kek = random_key().unwrap();
        let account = "https://hub.example.test|u1";
        let scope_id = compute_scope_id_from_account(account);
        let handle = Arc::new(
            ConvCacheHandle::open_with_kek(
                &root,
                scope_id.clone(),
                Zeroizing::new(*kek),
                DEFAULT_MAX_ACCOUNT_BYTES,
            )
            .unwrap(),
        );
        handle
            .put_turns(PutTurnsParams {
                project_id: "p1",
                task_id: "t1",
                session_id: "s1",
                items: &[json!({
                    "session_id": "s1",
                    "turn_seq": 1,
                    "run_id": "r1",
                    "kind": "user_message",
                    "payload": { "text": "hello" },
                    "created_at": "2026-12-29T08:00:00Z"
                })],
                range_start: Some(1),
                range_end: Some(1),
                reached_start: true,
                stream_cursor: Some(1),
            })
            .unwrap();
        let scope_dir = handle.scope_dir().to_path_buf();

        // 未登录态（current = None）不得暴露活跃缓存句柄
        let state = HubState::default();
        *state.conv_cache.lock().unwrap() = Some(Arc::clone(&handle));
        assert!(active_conv_cache(&state).is_none());

        // 登录后应可读取，普通卸载应清零内存密钥并关闭句柄但保留磁盘文件
        let state = state_with_generation("1");
        *state.conv_cache.lock().unwrap() = Some(Arc::clone(&handle));
        assert!(active_conv_cache(&state).is_some());
        close_conv_cache_on_exit(&state);
        assert!(state.conv_cache.lock().unwrap().is_none());
        assert!(!handle.is_open(), "普通退出后应立即卸载内存密钥并关闭连接");
        assert!(scope_dir.exists(), "普通退出（forget=false）应保留磁盘加密文件");

        // 重新打开后仍可解密读取；模拟 401 吊销应销毁磁盘整个 <scope_hash> 目录
        let reopened = Arc::new(
            ConvCacheHandle::open_with_kek(
                &root,
                scope_id,
                Zeroizing::new(*kek),
                DEFAULT_MAX_ACCOUNT_BYTES,
            )
            .unwrap(),
        );
        assert_eq!(reopened.read_tail("p1", "t1", "s1", 5).unwrap().items.len(), 1);
        *state.conv_cache.lock().unwrap() = Some(Arc::clone(&reopened));
        assert!(take_conv_cache_for_generation(&state, "wrong-gen").is_none());
        let revoked = take_conv_cache_for_generation(&state, "1").expect("当前代次应取出缓存句柄");
        revoked.close_and_destroy().unwrap();
        assert!(!revoked.is_open());
        assert!(!scope_dir.exists(), "401 吊销必须彻底删除账号加密目录");

        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn file_edit_routes_allow_2mib_direct_command_without_journaling_and_keep_64kib_for_others() {
        let large_text = "x".repeat(256 * 1024);
        let too_large_text = "x".repeat(2 * 1024 * 1024 + 64);

        for route in [
            "/api/projects/p1/repositories/r1/changes",
            "/api/workspaces/ws-1/quick-edit",
            "/api/workspaces/ws-1/files",
        ] {
            let valid_large = HubRequest {
                method: "POST".into(),
                route: route.into(),
                body: Some(json!({ "path": "src/big.ts", "content": large_text })),
                idempotency_key: Some("edit-key-1".into()),
            };
            assert!(
                matches!(
                    validate_authorized_request(&valid_large, true, false),
                    Ok(ValidatedRequest::DirectCommand("edit-key-1", Some(_)))
                ),
                "文件编辑路由应允许 2 MiB 内大包并绕过 SQLite 账本直传: {route}"
            );

            let missing_key = HubRequest {
                method: "POST".into(),
                route: route.into(),
                body: Some(json!({ "path": "src/big.ts", "content": "hi" })),
                idempotency_key: None,
            };
            assert_eq!(
                validate_authorized_request(&missing_key, true, false).err().as_deref(),
                Some("idempotency_key_required")
            );

            let oversized = HubRequest {
                method: "POST".into(),
                route: route.into(),
                body: Some(json!({ "path": "src/huge.ts", "content": too_large_text })),
                idempotency_key: Some("edit-key-2".into()),
            };
            assert_eq!(
                validate_authorized_request(&oversized, true, false).err().as_deref(),
                Some("command_too_large")
            );
        }

        // 普通写路由仍严格保持 64 KiB 上限，且继续进入本地命令账本
        let normal_ok = HubRequest {
            method: "POST".into(),
            route: "/api/projects/p1/tasks".into(),
            body: Some(json!({ "title": "普通任务" })),
            idempotency_key: Some("task-key-1".into()),
        };
        assert!(matches!(
            validate_authorized_request(&normal_ok, true, false),
            Ok(ValidatedRequest::Command("task-key-1", Some(_)))
        ));

        let normal_oversized = HubRequest {
            method: "POST".into(),
            route: "/api/projects/p1/tasks".into(),
            body: Some(json!({ "title": "x".repeat(70 * 1024) })),
            idempotency_key: Some("task-key-2".into()),
        };
        assert_eq!(
            validate_authorized_request(&normal_oversized, true, false).err().as_deref(),
            Some("command_too_large")
        );

        // resolve_session 同时支持显式代次与自动获取当前会话
        let empty = HubState::default();
        assert_eq!(resolve_session(&empty, None).err().as_deref(), Some("session_changed"));
        let active = state_with_generation("1");
        assert_eq!(resolve_session(&active, None).unwrap().generation, "1");
        assert_eq!(resolve_session(&active, Some("1")).unwrap().generation, "1");
        assert_eq!(resolve_session(&active, Some("2")).err().as_deref(), Some("session_changed"));
    }
}
