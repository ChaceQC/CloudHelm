use crate::{bridge::{self, HubState}, security::{self, API_SCHEMA}};
use serde::Serialize;
use serde_json::{json, Value};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;
use tauri::{AppHandle, Emitter, State, WebviewWindow};

static NEXT_SERVICE_LOG_SUB: AtomicU64 = AtomicU64::new(1);

#[derive(Clone, Serialize)]
struct Notice { subscription_id: String, kind: String, data: Value }

fn emit(app: &AppHandle, event_name: &str, subscription_id: &str, kind: &str, data: Value) {
    let _ = app.emit_to("main", event_name, Notice {
        subscription_id: subscription_id.into(), kind: kind.into(), data,
    });
}

fn identifier(value: &str) -> bool {
    !value.is_empty() && value.chars().count() <= 160 && !matches!(value, "." | "..")
        && !value.chars().any(|c| c.is_control() || "/\\?#%".contains(c))
}

#[tauri::command]
pub fn hub_subscribe(window: WebviewWindow, app: AppHandle, state: State<'_, HubState>,
                     project_id: String, stream_id: String, after: u64,
                     permission_revision: u64, subscription_id: String, generation: String) -> Result<(), String> {
    security::trusted(&window)?;
    if !identifier(&project_id) || !identifier(&stream_id) || !identifier(&subscription_id)
        || after > 9007199254740991 || permission_revision > 9007199254740991 {
        return Err("subscription_invalid".into());
    }
    let current = bridge::selected_session(&state, &generation)?;
    let mut url = reqwest::Url::parse(&format!("{}/api/projects/{project_id}/events", current.base))
        .map_err(|_| "subscription_invalid")?;
    url.query_pairs_mut().append_pair("stream_id", &stream_id).append_pair("after", &after.to_string())
        .append_pair("permission_revision", &permission_revision.to_string());
    let emit_sub_id = subscription_id.clone();
    let handle = tauri::async_runtime::spawn(async move {
        let req = current.client.get(url).bearer_auth(current.token)
            .header("X-CloudHelm-Api-Schema", API_SCHEMA).header("Accept", "text/event-stream");
        let result = consume(&app, "hub-sync", &emit_sub_id, req,
                             &["batch", "reset", "access_revoked", "unavailable"],
                             &["reset", "access_revoked", "unavailable"]).await;
        match result {
            Ok(false) => emit(&app, "hub-sync", &emit_sub_id, "end", Value::Null),
            Ok(true) => {},
            Err(code) => emit(&app, "hub-sync", &emit_sub_id, code, Value::Null),
        }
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

#[tauri::command]
pub fn hub_subscribe_agent_run(window: WebviewWindow, app: AppHandle, state: State<'_, HubState>,
                               task_id: String, run_id: String, after: u64,
                               subscription_id: String, generation: String) -> Result<(), String> {
    security::trusted(&window)?;
    if !identifier(&task_id) || !identifier(&run_id) || !identifier(&subscription_id) || after > 4096 {
        return Err("subscription_invalid".into());
    }
    let current = bridge::selected_session(&state, &generation)?;
    let mut url = reqwest::Url::parse(&format!(
        "{}/api/tasks/{task_id}/agent-runs/{run_id}/stream", current.base
    )).map_err(|_| "subscription_invalid")?;
    url.query_pairs_mut().append_pair("after", &after.to_string());
    let emit_sub_id = subscription_id.clone();
    let handle = tauri::async_runtime::spawn(async move {
        let req = current.client.get(url).bearer_auth(current.token)
            .header("X-CloudHelm-Api-Schema", API_SCHEMA).header("Accept", "text/event-stream");
        let result = consume(&app, "hub-agent-stream", &emit_sub_id, req,
                             &["chunk", "status", "done", "access_revoked", "unavailable"],
                             &["done", "access_revoked", "unavailable"]).await;
        match result {
            Ok(false) => emit(&app, "hub-agent-stream", &emit_sub_id, "end", Value::Null),
            Ok(true) => {},
            Err(code) => emit(&app, "hub-agent-stream", &emit_sub_id, code, Value::Null),
        }
    });
    bridge::replace_agent_stream(&state, &generation, subscription_id, handle)
}

#[tauri::command]
pub fn hub_unsubscribe_agent_run(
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
    if !identifier(&project_id) || !identifier(&binding_id)
        || !security::is_safe_service_key(&service) || !(1..=1000).contains(&tail)
    {
        return Err("subscription_invalid".into());
    }
    let current = bridge::selected_session(&state, &generation)?;
    let mut url = reqwest::Url::parse(&format!(
        "{}/api/projects/{project_id}/environments/{binding_id}/services/{service}/logs",
        current.base
    )).map_err(|_| "subscription_invalid")?;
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
        let req = stream_client.get(url).bearer_auth(current.token)
            .header("X-CloudHelm-Api-Schema", API_SCHEMA)
            .header("Accept", "text/event-stream");
        match consume_service_logs(&app, &emit_sub_id, req).await {
            Ok(false) => emit(&app, "service-logs:event", &emit_sub_id, "closed", Value::Null),
            Ok(true) => {},
            Err(code) => emit(&app, "service-logs:event", &emit_sub_id, "error", json!({ "code": code })),
        }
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

async fn consume_service_logs(app: &AppHandle, id: &str, request: reqwest::RequestBuilder) -> Result<bool, &'static str> {
    let mut response = tokio::time::timeout(Duration::from_secs(15), request.send())
        .await
        .map_err(|_| "offline")?
        .map_err(|_| "offline")?;
    match response.status().as_u16() {
        401 | 403 => return Err("access_revoked"),
        404 => return Err("not_found"),
        409 => return Err("reset"),
        200 => {},
        _ => return Err("offline"),
    }
    if response.headers().get("x-cloudhelm-api-schema").and_then(|v| v.to_str().ok()) != Some(API_SCHEMA) {
        return Err("incompatible");
    }
    let mut buffer = Vec::new();
    loop {
        let next_chunk = tokio::time::timeout(Duration::from_secs(90), response.chunk())
            .await
            .map_err(|_| "offline")?
            .map_err(|_| "offline")?;
        let Some(chunk) = next_chunk else { break; };
        buffer.extend_from_slice(&chunk);
        if buffer.len() > 262_144 { return Err("incompatible"); }
        while let Some((end, sep_len)) = find_sse_frame_end(&buffer) {
            let frame_bytes: Vec<_> = buffer.drain(..end + sep_len).collect();
            let frame = std::str::from_utf8(&frame_bytes).map_err(|_| "incompatible")?;
            let mut event_name: Option<&str> = None;
            let mut data_lines: Vec<&str> = Vec::new();
            for raw_line in frame.lines() {
                let line = raw_line.trim_end_matches('\r');
                if line.is_empty() || line.starts_with(':') { continue; }
                if let Some(ev) = line.strip_prefix("event:") {
                    event_name = Some(ev.trim());
                } else if let Some(d) = line.strip_prefix("data:") {
                    data_lines.push(d.strip_prefix(' ').unwrap_or(d));
                }
            }
            if event_name.is_none() && data_lines.is_empty() { continue; }
            let kind = event_name.unwrap_or("log");
            let joined = data_lines.join("\n");
            match kind {
                "log" => {
                    let parsed: Value = serde_json::from_str(&joined).map_err(|_| "incompatible")?;
                    emit(app, "service-logs:event", id, "log", parsed);
                }
                "heartbeat" => {
                    let parsed = if joined.trim().is_empty() {
                        Value::Null
                    } else {
                        serde_json::from_str(&joined).unwrap_or(Value::String(joined))
                    };
                    emit(app, "service-logs:event", id, "heartbeat", parsed);
                }
                "closed" | "end" | "done" => return Ok(false),
                "error" | "access_revoked" | "unavailable" => {
                    let parsed = serde_json::from_str::<Value>(&joined)
                        .unwrap_or_else(|_| json!({ "code": kind }));
                    emit(app, "service-logs:event", id, "error", parsed);
                    return Ok(true);
                }
                _ => return Err("incompatible"),
            }
        }
    }
    Ok(false)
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
    Event { kind: String, data: Value },
}

fn parse_sse_frame(frame: &str, allowed: &[&str]) -> Result<ParsedSseFrame, &'static str> {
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
    let Some(kind) = event_name else {
        return Err("incompatible");
    };
    if kind == "heartbeat" {
        return Ok(ParsedSseFrame::Ignore);
    }
    if !allowed.contains(&kind) || data_lines.is_empty() {
        return Err("incompatible");
    }
    let joined = data_lines.join("\n");
    let data: Value = serde_json::from_str(&joined).map_err(|_| "incompatible")?;
    Ok(ParsedSseFrame::Event { kind: kind.to_owned(), data })
}

fn drain_sse_frames(
    buffer: &mut Vec<u8>,
    allowed: &[&str],
    terminal: &[&str],
) -> Result<(Vec<(String, Value)>, bool), &'static str> {
    let mut events = Vec::new();
    while let Some((end, sep_len)) = find_sse_frame_end(buffer) {
        let frame_bytes: Vec<_> = buffer.drain(..end + sep_len).collect();
        let frame = std::str::from_utf8(&frame_bytes[..end]).map_err(|_| "incompatible")?;
        match parse_sse_frame(frame, allowed)? {
            ParsedSseFrame::Ignore => continue,
            ParsedSseFrame::Event { kind, data } => {
                let is_terminal = terminal.contains(&kind.as_str());
                events.push((kind, data));
                if is_terminal {
                    return Ok((events, true));
                }
            }
        }
    }
    Ok((events, false))
}

async fn consume(app: &AppHandle, event_name: &str, id: &str, request: reqwest::RequestBuilder,
                 allowed: &[&str], terminal: &[&str]) -> Result<bool, &'static str> {
    let mut response = request.send().await.map_err(|_| "offline")?;
    match response.status().as_u16() {
        401 | 403 => return Err("access_revoked"),
        404 => return Err("not_found"),
        409 => return Err("reset"),
        200 => {},
        _ => return Err("offline"),
    }
    if response.headers().get("x-cloudhelm-api-schema").and_then(|v| v.to_str().ok()) != Some(API_SCHEMA) {
        return Err("incompatible");
    }
    let mut buffer = Vec::new();
    while let Some(chunk) = response.chunk().await.map_err(|_| "offline")? {
        buffer.extend_from_slice(&chunk);
        if buffer.len() > 131072 { return Err("incompatible"); }
        let (events, terminated) = drain_sse_frames(&mut buffer, allowed, terminal)?;
        for (kind, data) in events {
            emit(app, event_name, id, &kind, data);
        }
        if terminated { return Ok(true); }
    }
    if !buffer.is_empty() { return Err("offline"); }
    Ok(false)
}

#[cfg(test)]
mod tests {
    use super::{drain_sse_frames, parse_sse_frame, ParsedSseFrame};
    use serde_json::json;

    const SYNC_ALLOWED: &[&str] = &["batch", "reset", "access_revoked", "unavailable"];
    const SYNC_TERMINAL: &[&str] = &["reset", "access_revoked", "unavailable"];
    const AGENT_ALLOWED: &[&str] = &["chunk", "status", "done", "access_revoked", "unavailable"];
    const AGENT_TERMINAL: &[&str] = &["done", "access_revoked", "unavailable"];

    #[test]
    fn parses_standard_and_multiline_sse_frames() {
        let mut buf = b"id: 7\nretry: 3000\nevent: batch\ndata: {\"cursor\":7,\"events\":[]}\n\n".to_vec();
        let (events, terminated) = drain_sse_frames(&mut buf, SYNC_ALLOWED, SYNC_TERMINAL).unwrap();
        assert!(!terminated);
        assert!(buf.is_empty());
        assert_eq!(events, vec![("batch".to_owned(), json!({ "cursor": 7, "events": [] }))]);

        let mut agent_buf = b"event: chunk\ndata: {\ndata: \"seq\": 1\ndata: }\n\nevent: done\ndata: {\"ok\":true}\n\n".to_vec();
        let (events, terminated) = drain_sse_frames(&mut agent_buf, AGENT_ALLOWED, AGENT_TERMINAL).unwrap();
        assert!(terminated);
        assert!(agent_buf.is_empty());
        assert_eq!(events, vec![
            ("chunk".to_owned(), json!({ "seq": 1 })),
            ("done".to_owned(), json!({ "ok": true })),
        ]);
    }

    #[test]
    fn parses_crlf_delimited_frames() {
        let mut buf = b"event: batch\r\ndata: {\"cursor\":12}\r\n\r\nevent: reset\r\ndata: {\"reason\":\"stale\"}\r\n\r\n".to_vec();
        let (events, terminated) = drain_sse_frames(&mut buf, SYNC_ALLOWED, SYNC_TERMINAL).unwrap();
        assert!(terminated);
        assert!(buf.is_empty());
        assert_eq!(events, vec![
            ("batch".to_owned(), json!({ "cursor": 12 })),
            ("reset".to_owned(), json!({ "reason": "stale" })),
        ]);
    }

    #[test]
    fn ignores_keepalive_comments_and_heartbeat_frames() {
        let mut buf = concat!(
            ": keepalive\n\n",
            ": ping 1\r\n: ping 2\r\n\r\n",
            "event: heartbeat\ndata: {}\n\n",
            "event: heartbeat\r\ndata: ok\r\n\r\n",
            "event: heartbeat\n\n",
            ": lead comment\nevent: status\ndata: {\"state\":\"running\"}\n\n",
        ).as_bytes().to_vec();
        let (events, terminated) = drain_sse_frames(&mut buf, AGENT_ALLOWED, AGENT_TERMINAL).unwrap();
        assert!(!terminated);
        assert!(buf.is_empty());
        assert_eq!(events, vec![("status".to_owned(), json!({ "state": "running" }))]);
    }

    #[test]
    fn ignores_blank_and_whitespace_only_frames() {
        let mut buf = b"\n\n   \n\n\r\n\r\n\t \r\n\r\nevent: batch\ndata: {\"cursor\":1}\n\n".to_vec();
        let (events, terminated) = drain_sse_frames(&mut buf, SYNC_ALLOWED, SYNC_TERMINAL).unwrap();
        assert!(!terminated);
        assert!(buf.is_empty());
        assert_eq!(events, vec![("batch".to_owned(), json!({ "cursor": 1 }))]);
    }

    #[test]
    fn reassembles_partial_frames_across_chunks() {
        let mut buf = Vec::new();
        buf.extend_from_slice(b"event: batch\r\ndata: {\"cur");
        let (events, terminated) = drain_sse_frames(&mut buf, SYNC_ALLOWED, SYNC_TERMINAL).unwrap();
        assert!(events.is_empty() && !terminated);
        assert!(!buf.is_empty());

        // 分隔符 \r\n\r\n 跨片到达
        buf.extend_from_slice(b"sor\":9}\r\n\r");
        let (events, terminated) = drain_sse_frames(&mut buf, SYNC_ALLOWED, SYNC_TERMINAL).unwrap();
        assert!(events.is_empty() && !terminated);

        buf.extend_from_slice(b"\nevent: access_rev");
        let (events, terminated) = drain_sse_frames(&mut buf, SYNC_ALLOWED, SYNC_TERMINAL).unwrap();
        assert!(!terminated);
        assert_eq!(events, vec![("batch".to_owned(), json!({ "cursor": 9 }))]);
        assert_eq!(buf, b"event: access_rev");

        buf.extend_from_slice(b"oked\ndata: {}\n\n");
        let (events, terminated) = drain_sse_frames(&mut buf, SYNC_ALLOWED, SYNC_TERMINAL).unwrap();
        assert!(terminated);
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
                parse_sse_frame(invalid, SYNC_ALLOWED),
                Err("incompatible"),
                "应拒绝非法帧: {invalid:?}"
            );
        }

        // 心跳与注释直接忽略，不报错
        assert_eq!(parse_sse_frame(": keepalive", SYNC_ALLOWED), Ok(ParsedSseFrame::Ignore));
        assert_eq!(parse_sse_frame("event: heartbeat\ndata: {}", SYNC_ALLOWED), Ok(ParsedSseFrame::Ignore));

        // 非 UTF-8 字节必须拒绝
        let mut bad_utf8 = vec![0xff, 0xfe, b'\n', b'\n'];
        assert_eq!(drain_sse_frames(&mut bad_utf8, SYNC_ALLOWED, SYNC_TERMINAL), Err("incompatible"));
    }
}
