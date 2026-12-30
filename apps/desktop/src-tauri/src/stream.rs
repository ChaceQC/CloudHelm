use crate::{
    bridge::{self, HubState},
    security::{self, API_SCHEMA},
};
use serde::Serialize;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;
use tauri::{AppHandle, Emitter, Manager, State, WebviewWindow};

static NEXT_SERVICE_LOG_SUB: AtomicU64 = AtomicU64::new(1);
const MAX_SAFE_INTEGER: u64 = 9_007_199_254_740_991;

#[derive(Clone, Serialize)]
struct Notice {
    subscription_id: String,
    kind: String,
    data: Value,
}

#[derive(Clone, Copy)]
struct SseProfile<'a> {
    allowed: &'a [&'a str],
    terminal: &'a [&'a str],
    close_events: &'a [&'a str],
    default_event: Option<&'a str>,
    forward_heartbeat: bool,
    normalize_error_events: bool,
    max_buffer_bytes: usize,
    connect_timeout: Option<Duration>,
    chunk_timeout: Option<Duration>,
}

const SYNC_PROFILE: SseProfile<'static> = SseProfile {
    allowed: &["batch", "reset", "access_revoked", "unavailable"],
    terminal: &["reset", "access_revoked", "unavailable"],
    close_events: &[],
    default_event: None,
    forward_heartbeat: false,
    normalize_error_events: false,
    max_buffer_bytes: 131_072,
    connect_timeout: None,
    chunk_timeout: None,
};

const AGENT_PROFILE: SseProfile<'static> = SseProfile {
    allowed: &["chunk", "status", "done", "access_revoked", "unavailable"],
    terminal: &["done", "access_revoked", "unavailable"],
    close_events: &[],
    default_event: None,
    forward_heartbeat: false,
    normalize_error_events: false,
    max_buffer_bytes: 524_288,
    connect_timeout: None,
    chunk_timeout: None,
};

const SERVICE_LOGS_PROFILE: SseProfile<'static> = SseProfile {
    allowed: &[
        "log",
        "heartbeat",
        "closed",
        "end",
        "done",
        "error",
        "access_revoked",
        "unavailable",
    ],
    terminal: &["error", "access_revoked", "unavailable"],
    close_events: &["closed", "end", "done"],
    default_event: Some("log"),
    forward_heartbeat: true,
    normalize_error_events: true,
    max_buffer_bytes: 262_144,
    connect_timeout: Some(Duration::from_secs(15)),
    chunk_timeout: Some(Duration::from_secs(90)),
};

fn emit(app: &AppHandle, event_name: &str, subscription_id: &str, kind: &str, data: Value) {
    let _ = app.emit_to(
        "main",
        event_name,
        Notice {
            subscription_id: subscription_id.into(),
            kind: kind.into(),
            data,
        },
    );
}

fn identifier(value: &str) -> bool {
    !value.is_empty()
        && value.chars().count() <= 160
        && !matches!(value, "." | "..")
        && !value.chars().any(|c| c.is_control() || "/\\?#%".contains(c))
}

#[tauri::command]
pub fn hub_subscribe(
    window: WebviewWindow,
    app: AppHandle,
    state: State<'_, HubState>,
    project_id: String,
    stream_id: String,
    after: u64,
    permission_revision: u64,
    subscription_id: String,
    generation: String,
) -> Result<(), String> {
    security::trusted(&window)?;
    if !identifier(&project_id)
        || !identifier(&stream_id)
        || !identifier(&subscription_id)
        || after > MAX_SAFE_INTEGER
        || permission_revision > MAX_SAFE_INTEGER
    {
        return Err("subscription_invalid".into());
    }
    let current = bridge::selected_session(&state, &generation)?;
    let mut url = reqwest::Url::parse(&format!("{}/api/projects/{project_id}/events", current.base))
        .map_err(|_| "subscription_invalid")?;
    url.query_pairs_mut()
        .append_pair("stream_id", &stream_id)
        .append_pair("after", &after.to_string())
        .append_pair("permission_revision", &permission_revision.to_string());
    let emit_sub_id = subscription_id.clone();
    let handle = tauri::async_runtime::spawn(async move {
        let client = current.client.clone();
        run_sse_stream(&app, &current, &client, &url, "hub-sync", &emit_sub_id, SYNC_PROFILE).await;
    });
    // 仅保存后台任务句柄，避免将长连接或响应体留在前端状态中。
    bridge::replace_stream(&state, &generation, subscription_id, handle)
}

#[tauri::command]
pub fn hub_unsubscribe(
    window: WebviewWindow,
    state: State<'_, HubState>,
    subscription_id: Option<String>,
) -> Result<(), String> {
    security::trusted(&window)?;
    bridge::clear_stream(&state, subscription_id.as_deref())
}

fn validate_agent_session_subscription(
    task_id: &str,
    session_id: &str,
    after: u64,
    subscription_id: &str,
) -> Result<(), String> {
    if !identifier(task_id)
        || !identifier(session_id)
        || !identifier(subscription_id)
        || after > MAX_SAFE_INTEGER
    {
        return Err("subscription_invalid".into());
    }
    Ok(())
}

fn build_agent_session_stream_url(
    base: &str,
    task_id: &str,
    session_id: &str,
    after: u64,
) -> Result<reqwest::Url, String> {
    if !identifier(task_id) || !identifier(session_id) || after > MAX_SAFE_INTEGER {
        return Err("subscription_invalid".into());
    }
    let mut url = reqwest::Url::parse(&format!(
        "{base}/api/tasks/{task_id}/agent-sessions/{session_id}/stream"
    ))
    .map_err(|_| "subscription_invalid")?;
    url.query_pairs_mut().append_pair("after", &after.to_string());
    Ok(url)
}

#[tauri::command]
pub fn hub_subscribe_agent_session(
    window: WebviewWindow,
    app: AppHandle,
    state: State<'_, HubState>,
    task_id: String,
    session_id: String,
    after: u64,
    subscription_id: String,
    generation: String,
) -> Result<(), String> {
    security::trusted(&window)?;
    validate_agent_session_subscription(&task_id, &session_id, after, &subscription_id)?;
    let current = bridge::selected_session(&state, &generation)?;
    let url = build_agent_session_stream_url(&current.base, &task_id, &session_id, after)?;
    let emit_sub_id = subscription_id.clone();
    let handle = tauri::async_runtime::spawn(async move {
        let client = current.client.clone();
        run_sse_stream(
            &app,
            &current,
            &client,
            &url,
            "hub-agent-stream",
            &emit_sub_id,
            AGENT_PROFILE,
        )
        .await;
    });
    bridge::replace_agent_stream(&state, &generation, subscription_id, handle)
}

#[tauri::command]
pub fn hub_unsubscribe_agent_session(
    window: WebviewWindow,
    state: State<'_, HubState>,
    subscription_id: Option<String>,
) -> Result<(), String> {
    security::trusted(&window)?;
    bridge::clear_agent_stream(&state, subscription_id.as_deref())
}

#[tauri::command]
pub fn hub_subscribe_service_logs(
    window: WebviewWindow,
    app: AppHandle,
    state: State<'_, HubState>,
    generation: String,
    project_id: String,
    binding_id: String,
    service: String,
    tail: u16,
    subscription_id: Option<String>,
) -> Result<String, String> {
    security::trusted(&window)?;
    let sub_id = match subscription_id {
        Some(value) if identifier(&value) => value,
        Some(_) => return Err("subscription_invalid".into()),
        None => format!("svc-logs-{}", NEXT_SERVICE_LOG_SUB.fetch_add(1, Ordering::Relaxed)),
    };
    if !identifier(&project_id)
        || !identifier(&binding_id)
        || !security::is_safe_service_key(&service)
        || !(1..=1000).contains(&tail)
    {
        return Err("subscription_invalid".into());
    }
    let current = bridge::selected_session(&state, &generation)?;
    let mut url = reqwest::Url::parse(&format!(
        "{}/api/projects/{project_id}/environments/{binding_id}/services/{service}/logs",
        current.base
    ))
    .map_err(|_| "subscription_invalid")?;
    url.query_pairs_mut()
        .append_pair("tail", &tail.to_string())
        .append_pair("follow", "true");
    let stream_client = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(10))
        .build()
        .map_err(|_| "hub_client_unavailable")?;
    let emit_sub_id = sub_id.clone();
    let handle = tauri::async_runtime::spawn(async move {
        run_sse_stream(
            &app,
            &current,
            &stream_client,
            &url,
            "service-logs:event",
            &emit_sub_id,
            SERVICE_LOGS_PROFILE,
        )
        .await;
    });
    bridge::replace_service_logs_stream(&state, &generation, sub_id.clone(), handle)?;
    Ok(sub_id)
}

#[tauri::command]
pub fn hub_unsubscribe_service_logs(
    window: WebviewWindow,
    state: State<'_, HubState>,
    subscription_id: Option<String>,
) -> Result<(), String> {
    security::trusted(&window)?;
    bridge::clear_service_logs_stream(&state, subscription_id.as_deref())
}

fn find_sse_frame_end(buffer: &[u8]) -> Option<(usize, usize)> {
    let candidates = [
        buffer.windows(2).position(|v| v == b"\n\n").map(|pos| (pos, 2)),
        buffer.windows(4).position(|v| v == b"\r\n\r\n").map(|pos| (pos, 4)),
        buffer.windows(3).position(|v| v == b"\r\n\n").map(|pos| (pos, 3)),
        buffer.windows(3).position(|v| v == b"\n\r\n").map(|pos| (pos, 3)),
    ];
    candidates.into_iter().flatten().min_by_key(|(pos, _)| *pos)
}

#[derive(Debug, PartialEq)]
enum ParsedSseFrame {
    Ignore,
    Close,
    Event { kind: String, data: Value, terminal: bool },
}

#[derive(Debug, PartialEq, Eq)]
enum DrainOutcome {
    Continue,
    Closed,
    Terminated,
}

fn parse_sse_frame(frame: &str, profile: &SseProfile<'_>) -> Result<ParsedSseFrame, &'static str> {
    let mut event_name: Option<&str> = None;
    let mut data_lines: Vec<&str> = Vec::new();
    for raw_line in frame.split('\n') {
        let line = raw_line.trim_end_matches('\r');
        if line.trim().is_empty() || line.starts_with(':') {
            continue;
        }
        if let Some(ev) = line.strip_prefix("event:") {
            event_name = Some(ev.trim());
        } else if let Some(d) = line.strip_prefix("data:") {
            data_lines.push(d.strip_prefix(' ').unwrap_or(d));
        } else if line.starts_with("id:") || line.starts_with("retry:") {
            continue;
        } else {
            return Err("incompatible");
        }
    }
    if event_name.is_none() && data_lines.is_empty() {
        return Ok(ParsedSseFrame::Ignore);
    }
    let kind = match event_name.or(profile.default_event) {
        Some(name) if !name.is_empty() => name,
        _ => return Err("incompatible"),
    };
    let joined = data_lines.join("\n");

    if kind == "heartbeat" {
        if !profile.forward_heartbeat {
            return Ok(ParsedSseFrame::Ignore);
        }
        let data = if joined.trim().is_empty() {
            Value::Null
        } else {
            serde_json::from_str(&joined).unwrap_or(Value::String(joined))
        };
        return Ok(ParsedSseFrame::Event {
            kind: "heartbeat".to_owned(),
            data,
            terminal: false,
        });
    }

    if profile.close_events.contains(&kind) {
        return Ok(ParsedSseFrame::Close);
    }

    if !profile.allowed.contains(&kind) {
        return Err("incompatible");
    }

    let is_terminal = profile.terminal.contains(&kind);
    if profile.normalize_error_events && is_terminal {
        let data = serde_json::from_str::<Value>(&joined)
            .unwrap_or_else(|_| json!({ "code": kind }));
        return Ok(ParsedSseFrame::Event {
            kind: "error".to_owned(),
            data,
            terminal: true,
        });
    }

    if data_lines.is_empty() {
        return Err("incompatible");
    }
    let data: Value = serde_json::from_str(&joined).map_err(|_| "incompatible")?;
    Ok(ParsedSseFrame::Event {
        kind: kind.to_owned(),
        data,
        terminal: is_terminal,
    })
}

fn drain_sse_frames(
    buffer: &mut Vec<u8>,
    profile: &SseProfile<'_>,
) -> Result<(Vec<(String, Value)>, DrainOutcome), &'static str> {
    let mut events = Vec::new();
    while let Some((end, sep_len)) = find_sse_frame_end(buffer) {
        let frame_bytes: Vec<_> = buffer.drain(..end + sep_len).collect();
        let frame = std::str::from_utf8(&frame_bytes[..end]).map_err(|_| "incompatible")?;
        match parse_sse_frame(frame, profile)? {
            ParsedSseFrame::Ignore => continue,
            ParsedSseFrame::Close => return Ok((events, DrainOutcome::Closed)),
            ParsedSseFrame::Event { kind, data, terminal } => {
                events.push((kind, data));
                if terminal {
                    return Ok((events, DrainOutcome::Terminated));
                }
            }
        }
    }
    Ok((events, DrainOutcome::Continue))
}

#[derive(Debug, PartialEq, Eq)]
enum ConsumeOutcome {
    Ended,
    Terminated,
    Unauthorized,
    Error(&'static str),
}

fn emit_stream_end(app: &AppHandle, event_name: &str, id: &str, profile: SseProfile<'_>) {
    let kind = if profile.normalize_error_events {
        "closed"
    } else {
        "end"
    };
    emit(app, event_name, id, kind, Value::Null);
}

fn emit_stream_error(
    app: &AppHandle,
    event_name: &str,
    id: &str,
    code: &str,
    profile: SseProfile<'_>,
) {
    if profile.normalize_error_events {
        emit(app, event_name, id, "error", json!({ "code": code }));
    } else {
        emit(app, event_name, id, code, Value::Null);
    }
}

async fn run_sse_stream(
    app: &AppHandle,
    session: &bridge::Session,
    client: &reqwest::Client,
    url: &reqwest::Url,
    event_name: &str,
    sub_id: &str,
    profile: SseProfile<'_>,
) {
    let state = app.state::<HubState>();
    let (mut access_token, mut token_version) =
        match session.ensure_fresh_access_token(app, &state).await {
            Ok(pair) => pair,
            Err(_) => {
                if bridge::selected_session(&state, &session.generation).is_ok() {
                    emit_stream_error(app, event_name, sub_id, "offline", profile);
                }
                return;
            }
        };

    let mut retried_after_401 = false;
    loop {
        let req = client
            .get(url.clone())
            .bearer_auth(&access_token)
            .header("X-CloudHelm-Api-Schema", API_SCHEMA)
            .header("Accept", "text/event-stream");
        match consume(app, event_name, sub_id, req, profile).await {
            ConsumeOutcome::Ended => {
                emit_stream_end(app, event_name, sub_id, profile);
                break;
            }
            ConsumeOutcome::Terminated => {
                break;
            }
            ConsumeOutcome::Unauthorized => {
                if retried_after_401 {
                    if bridge::selected_session(&state, &session.generation).is_ok() {
                        emit_stream_error(app, event_name, sub_id, "offline", profile);
                    }
                    break;
                }
                retried_after_401 = true;
                match session
                    .refresh_after_401_with_version(app, &state, token_version)
                    .await
                {
                    Ok((new_token, new_version)) => {
                        access_token = new_token;
                        token_version = new_version;
                        continue;
                    }
                    Err(_) => {
                        // 刷新失败若为 401/403，refresh_after_401 已清理会话并广播 hub-session-revoked；
                        // 仅当会话仍存活（例如网络瞬断）时上报 offline。
                        if bridge::selected_session(&state, &session.generation).is_ok() {
                            emit_stream_error(app, event_name, sub_id, "offline", profile);
                        }
                        break;
                    }
                }
            }
            ConsumeOutcome::Error(code) => {
                emit_stream_error(app, event_name, sub_id, code, profile);
                break;
            }
        }
    }
}

fn classify_sse_http_status(status: u16) -> Option<ConsumeOutcome> {
    match status {
        200 => None,
        401 => Some(ConsumeOutcome::Unauthorized),
        403 => Some(ConsumeOutcome::Error("access_revoked")),
        404 => Some(ConsumeOutcome::Error("not_found")),
        409 => Some(ConsumeOutcome::Error("reset")),
        _ => Some(ConsumeOutcome::Error("offline")),
    }
}

async fn consume(
    app: &AppHandle,
    event_name: &str,
    id: &str,
    request: reqwest::RequestBuilder,
    profile: SseProfile<'_>,
) -> ConsumeOutcome {
    let mut response = match profile.connect_timeout {
        Some(limit) => match tokio::time::timeout(limit, request.send()).await {
            Ok(Ok(resp)) => resp,
            _ => return ConsumeOutcome::Error("offline"),
        },
        None => match request.send().await {
            Ok(resp) => resp,
            Err(_) => return ConsumeOutcome::Error("offline"),
        },
    };
    if let Some(early) = classify_sse_http_status(response.status().as_u16()) {
        return early;
    }
    if response
        .headers()
        .get("x-cloudhelm-api-schema")
        .and_then(|v| v.to_str().ok())
        != Some(API_SCHEMA)
    {
        return ConsumeOutcome::Error("incompatible");
    }
    let mut buffer = Vec::new();
    loop {
        let next_chunk = match profile.chunk_timeout {
            Some(limit) => match tokio::time::timeout(limit, response.chunk()).await {
                Ok(Ok(chunk)) => chunk,
                _ => return ConsumeOutcome::Error("offline"),
            },
            None => match response.chunk().await {
                Ok(chunk) => chunk,
                Err(_) => return ConsumeOutcome::Error("offline"),
            },
        };
        let Some(chunk) = next_chunk else {
            break;
        };
        buffer.extend_from_slice(&chunk);
        if buffer.len() > profile.max_buffer_bytes {
            return ConsumeOutcome::Error("incompatible");
        }
        let (events, outcome) = match drain_sse_frames(&mut buffer, &profile) {
            Ok(parsed) => parsed,
            Err(code) => return ConsumeOutcome::Error(code),
        };
        for (kind, data) in events {
            emit(app, event_name, id, &kind, data);
        }
        match outcome {
            DrainOutcome::Continue => {}
            DrainOutcome::Closed => return ConsumeOutcome::Ended,
            DrainOutcome::Terminated => return ConsumeOutcome::Terminated,
        }
    }
    if !buffer.is_empty() && !profile.normalize_error_events {
        return ConsumeOutcome::Error("offline");
    }
    ConsumeOutcome::Ended
}

#[cfg(test)]
mod tests {
    use super::{
        build_agent_session_stream_url, classify_sse_http_status, drain_sse_frames,
        hub_subscribe_agent_session, hub_unsubscribe_agent_session, parse_sse_frame,
        validate_agent_session_subscription, ConsumeOutcome, DrainOutcome, ParsedSseFrame,
        AGENT_PROFILE, MAX_SAFE_INTEGER, SERVICE_LOGS_PROFILE, SYNC_PROFILE,
    };
    use crate::bridge::HubState;
    use serde_json::json;
    use tauri::{AppHandle, State, WebviewWindow};

    #[test]
    fn splits_sse_401_unauthorized_from_403_access_revoked() {
        assert_eq!(classify_sse_http_status(200), None);
        assert_eq!(classify_sse_http_status(401), Some(ConsumeOutcome::Unauthorized));
        assert_eq!(
            classify_sse_http_status(403),
            Some(ConsumeOutcome::Error("access_revoked"))
        );
        assert_eq!(
            classify_sse_http_status(404),
            Some(ConsumeOutcome::Error("not_found"))
        );
        assert_eq!(
            classify_sse_http_status(409),
            Some(ConsumeOutcome::Error("reset"))
        );
        assert_eq!(
            classify_sse_http_status(502),
            Some(ConsumeOutcome::Error("offline"))
        );
    }

    #[test]
    fn agent_session_stream_validates_identifiers_cursor_and_url() {
        // 确保新命令签名保持稳定，不再回退为按 run_id 订阅
        let _subscribe_cmd: fn(
            WebviewWindow,
            AppHandle,
            State<'_, HubState>,
            String,
            String,
            u64,
            String,
            String,
        ) -> Result<(), String> = hub_subscribe_agent_session;
        let _unsubscribe_cmd: fn(
            WebviewWindow,
            State<'_, HubState>,
            Option<String>,
        ) -> Result<(), String> = hub_unsubscribe_agent_session;

        assert_eq!(MAX_SAFE_INTEGER, 9_007_199_254_740_991);
        for after in [0_u64, 4096, 4097, MAX_SAFE_INTEGER] {
            validate_agent_session_subscription("task-1", "sess-1", after, "sub-1")
                .expect("合法会话订阅参数应通过校验");
            let url = build_agent_session_stream_url(
                "https://hub.example.test",
                "task-1",
                "sess-1",
                after,
            )
            .expect("应生成会话流地址");
            assert_eq!(
                url.as_str(),
                format!(
                    "https://hub.example.test/api/tasks/task-1/agent-sessions/sess-1/stream?after={after}"
                )
            );
        }

        // 超过 JS MAX_SAFE_INTEGER 的游标必须拒绝
        assert_eq!(
            validate_agent_session_subscription("task-1", "sess-1", MAX_SAFE_INTEGER + 1, "sub-1"),
            Err("subscription_invalid".into())
        );
        assert_eq!(
            build_agent_session_stream_url(
                "https://hub.example.test",
                "task-1",
                "sess-1",
                MAX_SAFE_INTEGER + 1,
            ),
            Err("subscription_invalid".into())
        );

        let too_long = "a".repeat(161);
        for bad in ["", ".", "..", "a/b", "a\\b", "a?b", "a#b", "a%20b", "a\nb", too_long.as_str()] {
            assert_eq!(
                validate_agent_session_subscription(bad, "sess-1", 0, "sub-1"),
                Err("subscription_invalid".into()),
                "非法 task_id 应被拒绝: {bad:?}"
            );
            assert_eq!(
                validate_agent_session_subscription("task-1", bad, 0, "sub-1"),
                Err("subscription_invalid".into()),
                "非法 session_id 应被拒绝: {bad:?}"
            );
            assert_eq!(
                validate_agent_session_subscription("task-1", "sess-1", 0, bad),
                Err("subscription_invalid".into()),
                "非法 subscription_id 应被拒绝: {bad:?}"
            );
        }
    }

    #[test]
    fn agent_profile_supports_512kib_buffer_for_large_session_frames() {
        assert_eq!(AGENT_PROFILE.max_buffer_bytes, 524_288);

        // 构造大于旧 128 KiB 上限、但在新 512 KiB 上限内的单条 SSE 帧
        let large_text = "x".repeat(200_000);
        let payload = json!({
            "schema_revision": "agent-session-stream-r1",
            "seq": 4097,
            "kind": "text_delta",
            "text": large_text,
        });
        let mut buf = format!("event: chunk\ndata: {payload}\n\n").into_bytes();
        assert!(buf.len() > 131_072);
        assert!(buf.len() <= AGENT_PROFILE.max_buffer_bytes);

        let (events, outcome) = drain_sse_frames(&mut buf, &AGENT_PROFILE).unwrap();
        assert_eq!(outcome, DrainOutcome::Continue);
        assert!(buf.is_empty());
        assert_eq!(events.len(), 1);
        assert_eq!(events[0].0, "chunk");
        assert_eq!(events[0].1["seq"], 4097);
    }

    #[test]
    fn parses_standard_and_multiline_sse_frames() {
        let mut buf = b"id: 7\nretry: 3000\nevent: batch\ndata: {\"cursor\":7,\"events\":[]}\n\n".to_vec();
        let (events, outcome) = drain_sse_frames(&mut buf, &SYNC_PROFILE).unwrap();
        assert_eq!(outcome, DrainOutcome::Continue);
        assert!(buf.is_empty());
        assert_eq!(events, vec![("batch".to_owned(), json!({ "cursor": 7, "events": [] }))]);

        let mut agent_buf =
            b"event: chunk\ndata: {\ndata: \"seq\": 1\ndata: }\n\nevent: done\ndata: {\"ok\":true}\n\n".to_vec();
        let (events, outcome) = drain_sse_frames(&mut agent_buf, &AGENT_PROFILE).unwrap();
        assert_eq!(outcome, DrainOutcome::Terminated);
        assert!(agent_buf.is_empty());
        assert_eq!(
            events,
            vec![
                ("chunk".to_owned(), json!({ "seq": 1 })),
                ("done".to_owned(), json!({ "ok": true })),
            ]
        );
    }

    #[test]
    fn parses_crlf_delimited_frames() {
        let mut buf =
            b"event: batch\r\ndata: {\"cursor\":12}\r\n\r\nevent: reset\r\ndata: {\"reason\":\"stale\"}\r\n\r\n"
                .to_vec();
        let (events, outcome) = drain_sse_frames(&mut buf, &SYNC_PROFILE).unwrap();
        assert_eq!(outcome, DrainOutcome::Terminated);
        assert!(buf.is_empty());
        assert_eq!(
            events,
            vec![
                ("batch".to_owned(), json!({ "cursor": 12 })),
                ("reset".to_owned(), json!({ "reason": "stale" })),
            ]
        );
    }

    #[test]
    fn ignores_keepalive_comments_and_heartbeat_frames_for_sync_and_agent() {
        let mut buf = concat!(
            ": keepalive\n\n",
            ": ping 1\r\n: ping 2\r\n\r\n",
            "event: heartbeat\ndata: {}\n\n",
            "event: heartbeat\r\ndata: ok\r\n\r\n",
            "event: heartbeat\n\n",
            ": lead comment\nevent: status\ndata: {\"state\":\"running\"}\n\n",
        )
        .as_bytes()
        .to_vec();
        let (events, outcome) = drain_sse_frames(&mut buf, &AGENT_PROFILE).unwrap();
        assert_eq!(outcome, DrainOutcome::Continue);
        assert!(buf.is_empty());
        assert_eq!(events, vec![("status".to_owned(), json!({ "state": "running" }))]);
    }

    #[test]
    fn parses_service_logs_frames_including_heartbeat_closed_and_errors() {
        let mut buf = concat!(
            ": comment\n\n",
            "data: {\"line\":\"booting\",\"stream\":\"stdout\"}\n\n",
            "event: log\ndata: {\"line\":\"ready\",\"stream\":\"stdout\"}\n\n",
            "event: heartbeat\n\n",
            "event: heartbeat\ndata: {\"ts\":123}\n\n",
            "event: heartbeat\ndata: ping\n\n",
            "event: closed\ndata: {}\n\n",
        )
        .as_bytes()
        .to_vec();
        let (events, outcome) = drain_sse_frames(&mut buf, &SERVICE_LOGS_PROFILE).unwrap();
        assert_eq!(outcome, DrainOutcome::Closed);
        assert!(buf.is_empty());
        assert_eq!(
            events,
            vec![
                ("log".to_owned(), json!({ "line": "booting", "stream": "stdout" })),
                ("log".to_owned(), json!({ "line": "ready", "stream": "stdout" })),
                ("heartbeat".to_owned(), serde_json::Value::Null),
                ("heartbeat".to_owned(), json!({ "ts": 123 })),
                ("heartbeat".to_owned(), json!("ping")),
            ]
        );

        let mut err_buf = b"event: error\ndata: {\"code\":\"stream_broken\"}\n\n".to_vec();
        let (events, outcome) = drain_sse_frames(&mut err_buf, &SERVICE_LOGS_PROFILE).unwrap();
        assert_eq!(outcome, DrainOutcome::Terminated);
        assert_eq!(events, vec![("error".to_owned(), json!({ "code": "stream_broken" }))]);

        // 非 JSON 载荷的终态事件也应安全归并为 error 事件并带上原事件名作为 code
        let mut fallback_err = b"event: unavailable\ndata: upstream gone\n\n".to_vec();
        let (events, outcome) = drain_sse_frames(&mut fallback_err, &SERVICE_LOGS_PROFILE).unwrap();
        assert_eq!(outcome, DrainOutcome::Terminated);
        assert_eq!(events, vec![("error".to_owned(), json!({ "code": "unavailable" }))]);

        // 服务日志流对未知事件和非法 JSON 日志行仍必须拒绝
        assert_eq!(
            parse_sse_frame("event: unknown\ndata: {}", &SERVICE_LOGS_PROFILE),
            Err("incompatible")
        );
        assert_eq!(
            parse_sse_frame("event: log\ndata: {broken", &SERVICE_LOGS_PROFILE),
            Err("incompatible")
        );
    }

    #[test]
    fn ignores_blank_and_whitespace_only_frames() {
        let mut buf = b"\n\n   \n\n\r\n\r\n\t \r\n\r\nevent: batch\ndata: {\"cursor\":1}\n\n".to_vec();
        let (events, outcome) = drain_sse_frames(&mut buf, &SYNC_PROFILE).unwrap();
        assert_eq!(outcome, DrainOutcome::Continue);
        assert!(buf.is_empty());
        assert_eq!(events, vec![("batch".to_owned(), json!({ "cursor": 1 }))]);
    }

    #[test]
    fn reassembles_partial_frames_across_chunks() {
        let mut buf = Vec::new();
        buf.extend_from_slice(b"event: batch\r\ndata: {\"cur");
        let (events, outcome) = drain_sse_frames(&mut buf, &SYNC_PROFILE).unwrap();
        assert!(events.is_empty() && outcome == DrainOutcome::Continue);
        assert!(!buf.is_empty());

        // 分隔符 \r\n\r\n 跨片到达
        buf.extend_from_slice(b"sor\":9}\r\n\r");
        let (events, outcome) = drain_sse_frames(&mut buf, &SYNC_PROFILE).unwrap();
        assert!(events.is_empty() && outcome == DrainOutcome::Continue);

        buf.extend_from_slice(b"\nevent: access_rev");
        let (events, outcome) = drain_sse_frames(&mut buf, &SYNC_PROFILE).unwrap();
        assert_eq!(outcome, DrainOutcome::Continue);
        assert_eq!(events, vec![("batch".to_owned(), json!({ "cursor": 9 }))]);
        assert_eq!(buf, b"event: access_rev");

        buf.extend_from_slice(b"oked\ndata: {}\n\n");
        let (events, outcome) = drain_sse_frames(&mut buf, &SYNC_PROFILE).unwrap();
        assert_eq!(outcome, DrainOutcome::Terminated);
        assert!(buf.is_empty());
        assert_eq!(events, vec![("access_revoked".to_owned(), json!({}))]);
    }

    #[test]
    fn rejects_invalid_event_types_and_malformed_frames() {
        for invalid in [
            "event: unknown\ndata: {}",
            "event: chunk\ndata: {}",
            "data: {\"no_event\":true}",
            "event: batch",
            "event: batch\ndata: {not-json}",
            "<html>502 Bad Gateway</html>",
        ] {
            assert_eq!(
                parse_sse_frame(invalid, &SYNC_PROFILE),
                Err("incompatible"),
                "应拒绝非法帧: {invalid:?}"
            );
        }

        // 心跳与注释直接忽略，不报错
        assert_eq!(parse_sse_frame(": keepalive", &SYNC_PROFILE), Ok(ParsedSseFrame::Ignore));
        assert_eq!(
            parse_sse_frame("event: heartbeat\ndata: {}", &SYNC_PROFILE),
            Ok(ParsedSseFrame::Ignore)
        );

        // 非 UTF-8 字节必须拒绝
        let mut bad_utf8 = vec![0xff, 0xfe, b'\n', b'\n'];
        assert_eq!(drain_sse_frames(&mut bad_utf8, &SYNC_PROFILE), Err("incompatible"));
    }
}
