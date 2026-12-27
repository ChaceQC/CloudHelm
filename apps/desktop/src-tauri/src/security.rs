use reqwest::Url;
use std::time::Duration;
use tauri::WebviewWindow;

pub const API_SCHEMA: &str = "hub-api-r38";
pub const MAX_BYTES: usize = 2 * 1024 * 1024;

pub fn trusted(window: &WebviewWindow) -> Result<(), String> {
    let url = window.url().map_err(|_| "window_not_trusted")?;
    let packaged = url.scheme() == "tauri" || (matches!(url.scheme(), "http" | "https")
        && url.host_str() == Some("tauri.localhost") && url.port().is_none());
    let development = cfg!(debug_assertions) && url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1") && url.port() == Some(14200);
    if window.label() != "main" || !(packaged || development) {
        return Err("window_not_trusted".into());
    }
    Ok(())
}

pub fn endpoint(value: &str, dev_loopback: bool) -> Result<String, String> {
    let url = Url::parse(value.trim()).map_err(|_| "hub_url_invalid")?;
    let local = matches!(url.host_str(), Some("127.0.0.1" | "[::1]" | "::1"));
    if url.host_str().is_none() || !url.username().is_empty() || url.password().is_some()
        || url.query().is_some() || url.fragment().is_some() || url.path() != "/"
        || !(url.scheme() == "https" || (url.scheme() == "http" && local && dev_loopback))
    {
        return Err("hub_https_or_explicit_loopback_required".into());
    }
    Ok(url.as_str().trim_end_matches('/').to_owned())
}

pub fn client() -> Result<reqwest::Client, String> {
    reqwest::Client::builder().redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(5)).timeout(Duration::from_secs(35))
        .build().map_err(|_| "hub_client_unavailable".into())
}

pub fn entry(base: &str) -> Result<keyring::Entry, String> {
    keyring::Entry::new("com.cloudhelm.desktop", base).map_err(|_| "credential_store_unavailable".into())
}

pub fn credential(base: &str) -> Result<String, String> {
    entry(base)?.get_password().map_err(|_| "credential_not_available".into())
}

pub fn import_credential() -> Result<String, String> {
    let file = rfd::FileDialog::new().set_title("导入受保护的 Hub 会话凭据").pick_file()
        .ok_or("credential_import_cancelled")?;
    let metadata = std::fs::metadata(&file).map_err(|_| "credential_file_unavailable")?;
    if !metadata.is_file() || metadata.len() > 128 { return Err("credential_file_invalid".into()); }
    let content = std::fs::read_to_string(file).map_err(|_| "credential_file_invalid")?;
    let token = content.trim();
    if token.len() < 32 || token.len() > 100 || !token.bytes().all(|b| b.is_ascii_graphic()) {
        return Err("credential_file_invalid".into());
    }
    Ok(token.to_owned())
}

pub(crate) fn is_safe_segment(part: &str) -> bool {
    !part.is_empty() && part.chars().count() <= 160 && !matches!(part, "." | "..")
        && !part.chars().any(|c| c.is_control() || "/\\?#%".contains(c))
}

pub(crate) fn is_safe_service_key(service: &str) -> bool {
    !service.is_empty()
        && service.len() <= 63
        && !service.starts_with(['_', '-'])
        && service.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-'))
}

fn is_safe_cursor(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 180
        && value.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

fn is_safe_filter_token(value: &str) -> bool {
    let mut bytes = value.bytes();
    let Some(first) = bytes.next() else { return false; };
    value.len() <= 32
        && first.is_ascii_lowercase()
        && bytes.all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

fn is_safe_search_query(value: &str) -> bool {
    let Ok(decoded) = percent_encoding::percent_decode_str(value).decode_utf8() else {
        return false;
    };
    let count = decoded.chars().count();
    (1..=80).contains(&count) && !decoded.bytes().any(|b| b < 0x20 || b == 0x7f)
}

fn parse_positive_u16(raw_value: &str, max: u16) -> bool {
    !raw_value.is_empty()
        && raw_value.bytes().all(|b| b.is_ascii_digit())
        && raw_value.parse::<u16>().is_ok_and(|v| (1..=max).contains(&v))
}

fn decode_safe_segment(raw_value: &str) -> bool {
    percent_encoding::percent_decode_str(raw_value)
        .decode_utf8()
        .is_ok_and(|value| is_safe_segment(&value))
}

pub(crate) fn decode_route_parts(route: &str) -> Option<Vec<String>> {
    if route.len() > 4096 || route.contains(['?', '#', '\\']) { return None; }
    let decoded: Result<Vec<_>, _> = route.split('/').map(|part|
        percent_encoding::percent_decode_str(part).decode_utf8().map(|v| v.into_owned())).collect();
    let decoded = decoded.ok()?;
    if decoded.iter().skip(1).any(|p| !is_safe_segment(p)) { return None; }
    Some(decoded)
}

fn cursor_page_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 384 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_after, mut seen_limit) = (false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "after" if !seen_after => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_after = true;
            }
            "limit" if !seen_limit => {
                if raw_value.is_empty() || !raw_value.bytes().all(|b| b.is_ascii_digit()) { return false; }
                let Ok(limit) = raw_value.parse::<u16>() else { return false; };
                if !(1..=100).contains(&limit) { return false; }
                seen_limit = true;
            }
            _ => return false,
        }
    }
    true
}

fn is_safe_branch_name(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 200
        && !value.starts_with(['/', '-'])
        && !value.ends_with('/')
        && !value.contains("..")
        && !value.contains("//")
        && !value.chars().any(|c| c.is_control() || c.is_whitespace() || "\\?#%".contains(c))
}

fn merge_queue_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 512 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_source, mut seen_branch, mut seen_state, mut seen_cursor, mut seen_limit) =
        (false, false, false, false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "source_id" if !seen_source => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_source = true;
            }
            "target_branch" if !seen_branch => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_branch_name(&value) { return false; }
                seen_branch = true;
            }
            "state" if !seen_state => {
                if !matches!(raw_value,
                    "queued" | "preparing" | "awaiting_evidence" | "applying" | "merged" | "conflict" | "withdrawn")
                {
                    return false;
                }
                seen_state = true;
            }
            "cursor" if !seen_cursor => {
                if raw_value.is_empty() || !raw_value.bytes().all(|b| b.is_ascii_digit()) { return false; }
                let Ok(cursor) = raw_value.parse::<u32>() else { return false; };
                if cursor > 1_000_000 { return false; }
                seen_cursor = true;
            }
            "limit" if !seen_limit => {
                if raw_value.is_empty() || !raw_value.bytes().all(|b| b.is_ascii_digit()) { return false; }
                let Ok(limit) = raw_value.parse::<u16>() else { return false; };
                if !(1..=128).contains(&limit) { return false; }
                seen_limit = true;
            }
            _ => return false,
        }
    }
    true
}

fn service_logs_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 256 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_tail, mut seen_follow, mut seen_level, mut seen_stream) = (false, false, false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "tail" if !seen_tail => {
                if raw_value.is_empty() || !raw_value.bytes().all(|b| b.is_ascii_digit()) { return false; }
                let Ok(tail) = raw_value.parse::<u16>() else { return false; };
                if !(1..=1000).contains(&tail) { return false; }
                seen_tail = true;
            }
            "follow" if !seen_follow => {
                // SSE 实时流（follow=true）仅允许通过 hub_subscribe_service_logs 订阅，普通查询只允许 follow=false。
                if raw_value != "false" { return false; }
                seen_follow = true;
            }
            "level" if !seen_level => {
                if !matches!(raw_value, "DEBUG" | "INFO" | "WARN" | "ERROR" | "FATAL" | "OTHER") {
                    return false;
                }
                seen_level = true;
            }
            "stream" if !seen_stream => {
                if !matches!(raw_value, "stdout" | "stderr" | "tty") { return false; }
                seen_stream = true;
            }
            _ => return false,
        }
    }
    true
}

fn project_operations_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 384 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_limit, mut seen_after, mut seen_kind) = (false, false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "limit" if !seen_limit => {
                if !parse_positive_u16(raw_value, 100) { return false; }
                seen_limit = true;
            }
            "after" if !seen_after => {
                if !is_safe_cursor(raw_value) { return false; }
                seen_after = true;
            }
            "kind" if !seen_kind => {
                if !matches!(raw_value,
                    "build" | "workspace" | "development" | "source" | "deployment"
                    | "final_check" | "release_check" | "merge" | "preview" | "preview_stop" | "storage" | "runner_warmup"
                    | "source_push" | "github_actions" | "restart" | "backup" | "restore")
                {
                    return false;
                }
                seen_kind = true;
            }
            _ => return false,
        }
    }
    true
}

fn tasks_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 1280 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_limit, mut seen_after, mut seen_state, mut seen_search) =
        (false, false, false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "limit" if !seen_limit => {
                if !parse_positive_u16(raw_value, 100) { return false; }
                seen_limit = true;
            }
            "after" if !seen_after => {
                if !is_safe_cursor(raw_value) { return false; }
                seen_after = true;
            }
            "state" if !seen_state => {
                if !is_safe_filter_token(raw_value) { return false; }
                seen_state = true;
            }
            "search" if !seen_search => {
                if !is_safe_search_query(raw_value) { return false; }
                seen_search = true;
            }
            _ => return false,
        }
    }
    true
}

fn releases_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 384 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_limit, mut seen_after) = (false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "limit" if !seen_limit => {
                if !parse_positive_u16(raw_value, 100) { return false; }
                seen_limit = true;
            }
            "after" if !seen_after => {
                if !is_safe_cursor(raw_value) { return false; }
                seen_after = true;
            }
            _ => return false,
        }
    }
    true
}

fn deployment_plans_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 640 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_limit, mut seen_after, mut seen_binding, mut seen_status) =
        (false, false, false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "limit" if !seen_limit => {
                if !parse_positive_u16(raw_value, 100) { return false; }
                seen_limit = true;
            }
            "after" if !seen_after => {
                if !is_safe_cursor(raw_value) { return false; }
                seen_after = true;
            }
            "binding_id" if !seen_binding => {
                if !decode_safe_segment(raw_value) { return false; }
                seen_binding = true;
            }
            "status" if !seen_status => {
                if !is_safe_filter_token(raw_value) { return false; }
                seen_status = true;
            }
            _ => return false,
        }
    }
    true
}

fn incidents_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 640 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_limit, mut seen_after, mut seen_state, mut seen_binding) =
        (false, false, false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "limit" if !seen_limit => {
                if !parse_positive_u16(raw_value, 100) { return false; }
                seen_limit = true;
            }
            "after" if !seen_after => {
                if !is_safe_cursor(raw_value) { return false; }
                seen_after = true;
            }
            "state" if !seen_state => {
                if !is_safe_filter_token(raw_value) { return false; }
                seen_state = true;
            }
            "binding_id" if !seen_binding => {
                if !decode_safe_segment(raw_value) { return false; }
                seen_binding = true;
            }
            _ => return false,
        }
    }
    true
}

fn deliveries_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 1024 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_limit, mut seen_after, mut seen_task, mut seen_release, mut seen_binding, mut seen_incident) =
        (false, false, false, false, false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "limit" if !seen_limit => {
                if !parse_positive_u16(raw_value, 100) { return false; }
                seen_limit = true;
            }
            "after" if !seen_after => {
                if !is_safe_cursor(raw_value) { return false; }
                seen_after = true;
            }
            "task_id" if !seen_task => {
                if !decode_safe_segment(raw_value) { return false; }
                seen_task = true;
            }
            "release_id" if !seen_release => {
                if !decode_safe_segment(raw_value) { return false; }
                seen_release = true;
            }
            "binding_id" if !seen_binding => {
                if !decode_safe_segment(raw_value) { return false; }
                seen_binding = true;
            }
            "incident_id" if !seen_incident => {
                if !decode_safe_segment(raw_value) { return false; }
                seen_incident = true;
            }
            _ => return false,
        }
    }
    true
}

fn source_revisions_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 256 || query.contains(['?', '#', '\\']) { return false; }
    let mut seen_repo = false;
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "repository_id" if !seen_repo => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_repo = true;
            }
            _ => return false,
        }
    }
    true
}

fn builds_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 512 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_rev, mut seen_task, mut seen_limit) = (false, false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "source_revision_id" if !seen_rev => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_rev = true;
            }
            "task_id" if !seen_task => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_task = true;
            }
            "limit" if !seen_limit => {
                if raw_value.is_empty() || !raw_value.bytes().all(|b| b.is_ascii_digit()) { return false; }
                let Ok(limit) = raw_value.parse::<u16>() else { return false; };
                if !(1..=100).contains(&limit) { return false; }
                seen_limit = true;
            }
            _ => return false,
        }
    }
    true
}

fn validation_list_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 512 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_rev, mut seen_build, mut seen_task, mut seen_limit) = (false, false, false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "source_revision_id" if !seen_rev => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_rev = true;
            }
            "build_operation_id" if !seen_build => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_build = true;
            }
            "task_id" if !seen_task => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_task = true;
            }
            "limit" if !seen_limit => {
                if raw_value.is_empty() || !raw_value.bytes().all(|b| b.is_ascii_digit()) { return false; }
                let Ok(limit) = raw_value.parse::<u16>() else { return false; };
                if !(1..=128).contains(&limit) { return false; }
                seen_limit = true;
            }
            _ => return false,
        }
    }
    true
}

fn config_preview_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 512 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_release, mut seen_delivery, mut seen_config) = (false, false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "release_id" if !seen_release => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_release = true;
            }
            "delivery_id" if !seen_delivery => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_delivery = true;
            }
            "config_revision_id" if !seen_config => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_config = true;
            }
            _ => return false,
        }
    }
    seen_release
}

fn restarts_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 256 || query.contains(['?', '#', '\\']) { return false; }
    let mut seen_incident = false;
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "incident_id" if !seen_incident => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_incident = true;
            }
            _ => return false,
        }
    }
    seen_incident
}

fn repair_source_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 512 || query.contains(['?', '#', '\\']) { return false; }
    let mut seen: Vec<String> = Vec::new();
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        if key != "services" { return false; }
        let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
        if !is_safe_service_key(&value) { return false; }
        let owned = value.into_owned();
        if seen.contains(&owned) || seen.len() >= 16 { return false; }
        seen.push(owned);
    }
    !seen.is_empty()
}

fn incident_priority_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 256 || query.contains(['?', '#', '\\']) { return false; }
    let mut seen_task = false;
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "task_id" if !seen_task => {
                let Ok(value) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else { return false; };
                if !is_safe_segment(&value) { return false; }
                seen_task = true;
            }
            _ => return false,
        }
    }
    seen_task
}

fn interface_proposals_query_allowed(query: &str) -> bool {
    if query.is_empty() || query.len() > 256 || query.contains(['?', '#', '\\']) { return false; }
    let (mut seen_state, mut seen_limit) = (false, false);
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        match key {
            "state" if !seen_state => {
                if !matches!(raw_value, "all" | "open" | "decided") { return false; }
                seen_state = true;
            }
            "limit" if !seen_limit => {
                if !parse_positive_u16(raw_value, 64) { return false; }
                seen_limit = true;
            }
            _ => return false,
        }
    }
    true
}

fn paged_get_route_allowed(route: &str) -> bool {
    let Some((path, query)) = route.split_once('?') else { return false; };
    if route.len() > 1536 { return false; }
    let Some(decoded) = decode_route_parts(path) else { return false; };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    match parts.as_slice() {
        ["", "api", "projects"] | ["", "api", "projects", _, "role-bindings"] => {
            route.len() <= 512 && cursor_page_query_allowed(query)
        }
        ["", "api", "projects", _, "tasks"] => tasks_query_allowed(query),
        ["", "api", "projects", _, "releases"] => releases_query_allowed(query),
        ["", "api", "projects", _, "deployment-plans"] => deployment_plans_query_allowed(query),
        ["", "api", "projects", _, "incidents"] => incidents_query_allowed(query),
        ["", "api", "projects", _, "operations"] => project_operations_query_allowed(query),
        ["", "api", "projects", _, "deliveries"] => deliveries_query_allowed(query),
        ["", "api", "projects", _, "merge-queue"] => merge_queue_query_allowed(query),
        ["", "api", "projects", _, "source-revisions"] => source_revisions_query_allowed(query),
        ["", "api", "projects", _, "builds"] => builds_query_allowed(query),
        ["", "api", "projects", _, "release-validations" | "source-acceptances"] => {
            validation_list_query_allowed(query)
        }
        ["", "api", "projects", _, "environments", _, "config-preview"] => {
            config_preview_query_allowed(query)
        }
        ["", "api", "projects", _, "environments", _, "restarts"] => {
            restarts_query_allowed(query)
        }
        ["", "api", "projects", _, "environments", _, "services", service, "logs"] => {
            is_safe_service_key(service) && service_logs_query_allowed(query)
        }
        ["", "api", "projects", _, "incidents", _, "repair-source"] => {
            repair_source_query_allowed(query)
        }
        ["", "api", "projects", _, "incidents", _, "priority"] => {
            incident_priority_query_allowed(query)
        }
        ["", "api", "tasks", _, "interface-proposals"] => {
            interface_proposals_query_allowed(query)
        }
        _ => false,
    }
}

pub fn is_markdown_route(method: &str, route: &str) -> bool {
    let Some(decoded) = decode_route_parts(route) else { return false; };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    matches!((method, parts.as_slice()), ("GET", ["", "api", "tasks", _, "verifications", _, "markdown"]))
}

pub fn is_secret_route(method: &str, route: &str) -> bool {
    let Some(decoded) = decode_route_parts(route) else { return false; };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    matches!(
        (method, parts.as_slice()),
        ("POST", ["", "api", "model-configs", "secrets" | "test"])
            | ("POST", ["", "api", "projects", _, "model-configs", "secrets" | "test"])
            | ("POST", ["", "api", "projects", _, "targets", "ssh-probe" | "bootstrap-ssh"])
            | ("POST", ["", "api", "projects", _, "targets", _, "reconcile-executor"])
            | ("POST", ["", "api", "projects", _, "targets", _, "tunnel", "reconnect"])
            | ("POST", ["", "api", "projects", _, "environments", _, "secrets" | "config-files" | "notification-channels"])
            | ("POST", ["", "api", "projects", _, "environments", _, "secrets", _, "revoke"])
            | ("POST", ["", "api", "projects", _, "git-credentials"])
            | ("POST", ["", "api", "projects", _, "git-credentials", _, "revoke"])
            | ("POST", ["", "api", "projects", _, "registry-credentials"])
            | ("POST", ["", "api", "projects", _, "registry-credentials", _, "revoke"])
    )
}

pub fn secret_route_limits(route: &str) -> (usize, Duration) {
    let Some(decoded) = decode_route_parts(route) else {
        return (16384, Duration::from_secs(20));
    };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    match parts.as_slice() {
        ["", "api", "projects", _, "targets", "bootstrap-ssh"]
        | ["", "api", "projects", _, "targets", _, "reconcile-executor"] => {
            (65536, Duration::from_secs(300))
        }
        ["", "api", "projects", _, "targets", "ssh-probe"]
        | ["", "api", "projects", _, "targets", _, "tunnel", "reconnect"] => {
            (65536, Duration::from_secs(60))
        }
        ["", "api", "projects", _, "environments", _, "secrets"] => {
            (524288, Duration::from_secs(30))
        }
        ["", "api", "projects", _, "environments", _, "config-files"] => {
            (131072, Duration::from_secs(20))
        }
        ["", "api", "projects", _, "environments", _, "notification-channels"] => {
            (65536, Duration::from_secs(20))
        }
        ["", "api", "projects", _, "git-credentials"]
        | ["", "api", "projects", _, "registry-credentials"] => {
            (65536, Duration::from_secs(20))
        }
        _ => (16384, Duration::from_secs(20)),
    }
}

pub fn deployed_app_route_allowed(method: &str, route: &str) -> bool {
    if !matches!(method, "GET" | "HEAD" | "POST" | "PUT" | "PATCH" | "DELETE" | "OPTIONS") {
        return false;
    }
    if route.len() > 8192 || route.contains('#') || route.chars().any(|c| c.is_control()) {
        return false;
    }
    let (path, query) = match route.split_once('?') {
        Some((p, q)) => (p, Some(q)),
        None => (route, None),
    };
    if path.len() > 4096 || path.contains('\\') || query.is_some_and(|q| q.len() > 4096) {
        return false;
    }
    let raw_parts: Vec<&str> = path.split('/').collect();
    if raw_parts.len() < 7 {
        return false;
    }
    if raw_parts[0] != ""
        || raw_parts[1] != "api"
        || raw_parts[2] != "projects"
        || raw_parts[4] != "deployment-plans"
        || raw_parts[6] != "application"
    {
        return false;
    }
    let Ok(project_id) = percent_encoding::percent_decode_str(raw_parts[3]).decode_utf8() else {
        return false;
    };
    let Ok(plan_id) = percent_encoding::percent_decode_str(raw_parts[5]).decode_utf8() else {
        return false;
    };
    if !is_safe_segment(&project_id) || !is_safe_segment(&plan_id) {
        return false;
    }
    for segment in &raw_parts[7..] {
        if *segment == "." || *segment == ".." {
            return false;
        }
        let Ok(decoded) = percent_encoding::percent_decode_str(segment).decode_utf8() else {
            return false;
        };
        if matches!(decoded.as_ref(), "." | "..")
            || decoded.contains('\\')
            || decoded.chars().any(|c| c.is_control())
        {
            return false;
        }
    }
    true
}

pub fn is_readonly_post(method: &str, route: &str) -> bool {
    let Some(decoded) = decode_route_parts(route) else { return false; };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    matches!(
        (method, parts.as_slice()),
        ("POST", ["", "api", "projects", _, "deployment-plans", _, "preflight"])
            | ("POST", ["", "api", "projects", _, "source-revisions", _, "deployment-requirements"])
            | ("POST", ["", "api", "workspaces", _, "editor"])
            | ("POST", ["", "api", "projects", _, "environments", _, "notification-channels", _, "test"])
    )
}

pub fn route_allowed(method: &str, route: &str) -> bool {
    if method == "GET" && route.contains('?') {
        return paged_get_route_allowed(route);
    }
    let Some(decoded) = decode_route_parts(route) else { return false; };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    match (method, parts.as_slice()) {
        ("GET", ["", "api", "auth", "me"] | ["", "api", "health", "stack"]
            | ["", "api", "projects"] | ["", "api", "model-configs"]) => true,
        ("GET", ["", "api", "projects", _]) => true,
        ("GET", ["", "api", "projects", _, kind]) => matches!(*kind,
            "overview" | "inbox" | "automation-settings" | "merge-queue" | "github-actions" | "model-configs"
            | "role-bindings" | "repositories" | "source-revisions" | "builds"
            | "source-acceptances" | "release-validations"
            | "git-credentials" | "registry-credentials" | "targets" | "tasks" | "releases" | "environments"
            | "deployment-plans" | "deployment-analyses" | "verification-environments" | "emergency-maintenance"
            | "incidents" | "operations" | "deliveries"),
        ("GET", ["", "api", "projects", _, "tasks", _, "development-environments" | "preview-environments"]) => true,
        ("GET", ["", "api", "tasks", _]) => true,
        ("GET", ["", "api", "tasks", _, kind]) => matches!(*kind,
            "agent-summary" | "rework" | "human-tests" | "human-test-options"
            | "completion-report" | "verifications" | "merge-queue" | "resource-reservations"
            | "interface-proposals"),
        ("GET", ["", "api", "tasks", _, kind, _]) => matches!(*kind,
            "agent-runs" | "agent-diff" | "verifications" | "candidates" | "checks"),
        ("GET", ["", "api", "tasks", _, "verifications", _, "markdown"]) => true,
        ("GET", ["", "api", kind, _]) => matches!(*kind,
            "human-tests" | "preview-environments" | "merge-queue" | "workspaces" | "development-environments"),
        ("GET", ["", "api", "preview-environments", _, "access-request"]) => true,
        ("PATCH", ["", "api", "projects", _]) => true,
        ("GET", ["", "api", "projects", _, kind, _]) => matches!(*kind,
            "deployment-plans" | "deployment-operations" | "releases" | "environments" | "environment-configurations"
            | "repositories" | "source-revisions" | "builds" | "source-acceptances"
            | "incidents" | "deployment-analyses" | "operations" | "deliveries" | "release-validations"),
        ("GET", ["", "api", "projects", _, "repositories", _, "operations", _]) => true,
        ("GET", ["", "api", "projects", _, "repositories", _, "pushes" | "push-config"]) => true,
        ("GET", ["", "api", "projects", _, "releases", _, "validity"]) => true,
        ("GET" | "POST", ["", "api", "projects", _, "environments", _, "preauthorization"]) => true,
        ("GET", ["", "api", "projects", _, "deployment-plans", _, "readiness"]
            | ["", "api", "projects", _, "environments", _,
               "config-preview" | "probes" | "notification-policy" | "notification-channels"
               | "secrets" | "config-files" | "backups" | "restores" | "restarts"]
            | ["", "api", "projects", _, "targets", _, "tunnel"]) => true,
        ("GET", ["", "api", "projects", _, "environments", _, "restarts", op]) => *op != "quick-approve",
        ("GET", ["", "api", "projects", _, "environments", _, "services", service, "logs"]) =>
            is_safe_service_key(service),
        ("GET", ["", "api", "projects", _, "environments", _, "evidence", service, minutes, end]) =>
            is_safe_service_key(service)
            && matches!(minutes.parse::<u8>(), Ok(1..=120))
            && matches!(end.parse::<u64>(), Ok(0..=253_402_300_799)),
        ("GET", ["", "api", "projects", _, "incidents", _, kind]) => matches!(*kind,
            "investigation" | "repair-source" | "repair" | "repairs" | "repair-progress"
            | "responses" | "priority" | "budgets"),
        ("GET", ["", "api", "workspaces", _, "operations" | "handoffs" | "candidates", _]) => true,
        ("GET", ["", "api", "workspaces", _, "handoffs", _, "diff"]) => true,
        ("GET", ["", "api", "development-environments", _, "operations", _]) => true,
        ("POST", ["", "api", "projects"] | ["", "api", "model-configs"] | ["", "api", "model-configs", "default"]) => true,
        ("POST", ["", "api", "model-configs", _, "delete"]) => true,
        ("POST", ["", "api", "projects", _, kind]) => matches!(*kind,
            "tasks" | "reference-tasks" | "project-tasks" | "deployment-analyses" | "automation-settings"
            | "releases" | "environments" | "model-configs" | "role-bindings"
            | "repositories" | "builds" | "source-acceptances" | "release-validations" | "deliveries"
            | "verification-environments"),
        ("POST", ["", "api", "projects", _, "role-bindings", "revoke"]) => true,
        ("POST", ["", "api", "projects", _, "repositories", _, "fetches" | "pushes" | "push-config"]) => true,
        ("POST", ["", "api", "projects", _, "source-revisions", _, "deployment-requirements"]) => true,
        ("POST", ["", "api", "projects", _, "source-acceptances" | "release-validations" | "releases", _, "revoke"]) => true,
        ("POST", ["", "api", "projects", _, "deployment-analyses", _, "adoptions" | "cancel"]) => true,
        ("POST", ["", "api", "projects", _, "github-actions", "link" | "dispatch"]
            | ["", "api", "projects", _, "github-actions", _, "refresh"]) => true,
        ("POST", ["", "api", "projects", _, "model-configs", "default"]) => true,
        ("POST", ["", "api", "projects", _, "model-configs", _, "delete"]) => true,
        ("POST", ["", "api", "tasks", _, action]) => matches!(*action,
            "start" | "pause" | "resume" | "cancel" | "reconcile" | "complete" | "delete"
            | "work-plan" | "agent-runs" | "review-runs" | "verification-runs"
            | "human-tests" | "candidate-previews" | "development-previews"
            | "merge-queue" | "verification-selection"
            | "candidates" | "final-verifications"),
        ("POST", ["", "api", "tasks", _, "agent-runs", _, "cancel"]) => true,
        ("POST", ["", "api", "tasks", _, "agent-sessions", _, "delete"]) => true,
        ("POST", ["", "api", "tasks", _, "interface-proposals", _, "resolve"]) => true,
        ("POST", ["", "api", "tasks", _, "rework", "receive" | "resolve"]) => true,
        ("POST", ["", "api", "tasks", _, "work-items", "accept"]) => true,
        ("POST", ["", "api", "tasks", _, "work-plan", "transfer" | "revise" | "expand" | "consolidate" | "compose"]) => true,
        ("POST", ["", "api", "workspaces", _, action]) => matches!(*action,
            "editor" | "handoffs" | "files" | "materialize" | "candidates" | "development-environments"),
        ("POST", ["", "api", "workspaces", _, "handoffs", _, "confirm-input"]) => true,
        ("POST", ["", "api", "development-environments", _, action]) => matches!(*action,
            "suspend" | "resume" | "reset-data" | "dispose"),
        ("POST", ["", "api", "merge-queue", _, action]) => matches!(*action, "review" | "advance"),
        ("POST", ["", "api", "preview-authorizations", _, "revoke"]) => true,
        ("POST", ["", "api", "preview-environments", _, "stop"]) => true,
        ("POST", ["", "api", "human-tests", _, action]) => matches!(*action,
            "ready" | "conclusion" | "activity" | "renew" | "yield" | "cancel"),
        ("POST", ["", "api", "projects", _, "deployment-plans", _, action]) =>
            matches!(*action, "approvals" | "preflight" | "closeout" | "rework"),
        ("POST", ["", "api", "projects", _, "deployment-operations", _, "cancel"]) => true,
        ("POST", ["", "api", "projects", _, "incidents", _, action]) => matches!(*action,
            "actions" | "investigation" | "repair" | "priority" | "budgets"),
        ("POST", ["", "api", "projects", _, "incidents", _, "repair", "quick-start"]
            | ["", "api", "projects", _, "incidents", _, "budgets", _, "decision"]) => true,
        ("POST", ["", "api", "projects", _, "emergency-maintenance", _, "approvals"]) => true,
        ("POST", ["", "api", "projects", _, "environments", _, action]) =>
            matches!(*action,
                "configurations" | "deployment-plans" | "prepare-deployment"
                | "probes" | "notification-policy" | "backups" | "rollbacks" | "restarts"),
        ("POST", ["", "api", "projects", _, "environments", _, "restarts", "quick-approve"]) => true,
        ("POST", ["", "api", "projects", _, "environments", _, "restarts", op, "approve"]) => *op != "quick-approve",
        ("DELETE", ["", "api", "projects", _, "registry-credentials", _]) => true,
        ("POST", ["", "api", "projects", _, "environments", _, "probes", "trials"]) => true,
        ("POST", ["", "api", "projects", _, "environments", _, "probes", _, "delete"]) => true,
        ("POST", ["", "api", "projects", _, "environments", _, "notification-channels", _, "delete" | "test"]) => true,
        ("POST", ["", "api", "projects", _, "environments", _, "backups", _, "approve" | "delete" | "restore"]) => true,
        ("POST", ["", "api", "projects", _, "environments", _, "restores", _, "approve"]) => true,
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::{
        deployed_app_route_allowed, is_markdown_route, is_readonly_post, is_safe_cursor,
        is_safe_filter_token, is_safe_search_query, is_secret_route, route_allowed,
        secret_route_limits, API_SCHEMA,
    };
    use std::time::Duration;

    #[test]
    fn deployment_requirements_only_allow_readonly_post() {
        let route = "/api/projects/p1/source-revisions/srev-1/deployment-requirements";
        assert!(route_allowed("POST", route));
        assert!(is_readonly_post("POST", route));
        assert!(!route_allowed("GET", route));
        assert!(!route_allowed("POST", &format!("{route}/apply")));
        assert!(!is_readonly_post("POST", "/api/projects/p1/repositories"));
        // 旧路径已废弃，必须拒绝。
        let legacy = "/api/projects/p1/source-imports/s1/deployment-requirements";
        assert!(!route_allowed("POST", legacy));
        assert!(!is_readonly_post("POST", legacy));
    }

    #[test]
    fn deployment_analysis_commands_and_queries() {
        let analyses = "/api/projects/p1/deployment-analyses";
        let detail = "/api/projects/p1/deployment-analyses/a1";
        let adopt = "/api/projects/p1/deployment-analyses/a1/adoptions";
        assert!(route_allowed("GET", analyses) && route_allowed("GET", detail));
        for route in [analyses, adopt, "/api/projects/p1/deployment-analyses/a1/cancel", "/api/projects/p1/project-tasks"] {
            assert!(route_allowed("POST", route) && !is_readonly_post("POST", route));
        }
        assert!(!route_allowed("POST", detail));
        assert!(!route_allowed("GET", adopt));
        assert!(!route_allowed("POST", "/api/projects/p1/deployment-analyses/a1/approve"));
    }

    #[test]
    fn github_actions_routes_only_allow_overview_and_project_commands() {
        let base = "/api/projects/p1/github-actions";
        assert!(route_allowed("GET", base));
        assert!(!route_allowed("POST", base));
        for suffix in ["link", "dispatch", "actions-1/refresh"] {
            let route = format!("{base}/{suffix}");
            assert!(route_allowed("POST", &route));
            assert!(!route_allowed("GET", &route));
            assert!(!is_readonly_post("POST", &route));
            assert!(!is_secret_route("POST", &route));
        }
        for suffix in ["refresh", "rerun", "actions-1/dispatch", "actions-1/cancel",
                       "%2e%2e/refresh", "a%2Fb/refresh", "dispatch?ref=main"] {
            assert!(!route_allowed("POST", &format!("{base}/{suffix}")));
        }
        assert!(!route_allowed("POST", "/api/github-actions/dispatch"));
    }

    #[test]
    fn incident_routes_distinguish_reads_requests_and_approvals() {
        for suffix in ["investigation", "repair", "priority", "budgets"] {
            let route = format!("/api/projects/p1/incidents/i1/{suffix}");
            assert!(route_allowed("GET", &route));
            assert!(route_allowed("POST", &route));
            assert!(!is_readonly_post("POST", &route));
        }
        for suffix in ["repair-source", "repair-progress", "responses", "repairs"] {
            let route = format!("/api/projects/p1/incidents/i1/{suffix}");
            assert!(route_allowed("GET", &route));
            assert!(!route_allowed("POST", &route));
        }
        for allowed in [
            "/api/projects/p1/incidents/i1/repair-source?services=api",
            "/api/projects/p1/incidents/i1/repair-source?services=api&services=worker_1",
            "/api/projects/p1/incidents/i1/priority?task_id=task-1",
        ] {
            assert!(route_allowed("GET", allowed), "故障查询路由应放行: GET {allowed}");
            assert!(!route_allowed("POST", allowed));
        }
        for denied in [
            "/api/projects/p1/incidents/i1/repair-source?",
            "/api/projects/p1/incidents/i1/repair-source?services=",
            "/api/projects/p1/incidents/i1/repair-source?services=Api",
            "/api/projects/p1/incidents/i1/repair-source?services=-api",
            "/api/projects/p1/incidents/i1/repair-source?services=..",
            "/api/projects/p1/incidents/i1/repair-source?services=api&services=api",
            "/api/projects/p1/incidents/i1/repair-source?foo=bar",
            "/api/projects/p1/incidents/i1/priority?",
            "/api/projects/p1/incidents/i1/priority?task_id=..",
            "/api/projects/p1/incidents/i1/priority?task_id=t1&task_id=t2",
            "/api/projects/p1/incidents/i1/priority?foo=bar",
        ] {
            assert!(!route_allowed("GET", denied), "非法故障查询路由应拒绝: GET {denied}");
        }
        for suffix in ["repair/quick-start", "budgets/b1/decision"] {
            let route = format!("/api/projects/p1/incidents/i1/{suffix}");
            assert!(route_allowed("POST", &route));
            assert!(!is_readonly_post("POST", &route));
            assert!(!route_allowed("GET", &route));
        }
        // 旧故障重启路由已迁移至环境级，必须拒绝。
        for (method, legacy) in [
            ("GET", "/api/projects/p1/incidents/i1/restarts"),
            ("POST", "/api/projects/p1/incidents/i1/restarts"),
            ("GET", "/api/projects/p1/incidents/i1/restarts/r1"),
            ("POST", "/api/projects/p1/incidents/i1/restarts/r1/approve"),
            ("POST", "/api/projects/p1/incidents/i1/restarts/quick-approve"),
            ("POST", "/api/projects/p1/incidents/i1/restarts/r1/execute"),
            ("POST", "/api/projects/p1/incidents/i1/budgets/b1/approve"),
        ] {
            assert!(!route_allowed(method, legacy), "旧路径或非法路径应被拒绝: {method} {legacy}");
        }
        // 新环境重启路由放行（含可选 incident_id 过滤）。
        for (method, allowed) in [
            ("GET", "/api/projects/p1/environments/b1/restarts"),
            ("GET", "/api/projects/p1/environments/b1/restarts?incident_id=i1"),
            ("GET", "/api/projects/p1/environments/b1/restarts/restart-0123"),
            ("POST", "/api/projects/p1/environments/b1/restarts"),
            ("POST", "/api/projects/p1/environments/b1/restarts/quick-approve"),
            ("POST", "/api/projects/p1/environments/b1/restarts/restart-0123/approve"),
        ] {
            assert!(route_allowed(method, allowed), "环境重启路由应放行: {method} {allowed}");
            if method == "POST" {
                assert!(!is_readonly_post(method, allowed));
                assert!(!is_secret_route(method, allowed));
            }
        }
        for (method, denied) in [
            ("GET", "/api/projects/p1/environments/b1/restarts?"),
            ("GET", "/api/projects/p1/environments/b1/restarts?incident_id=.."),
            ("GET", "/api/projects/p1/environments/b1/restarts?incident_id=i1&incident_id=i2"),
            ("GET", "/api/projects/p1/environments/b1/restarts?foo=bar"),
            ("GET", "/api/projects/p1/environments/b1/restarts/quick-approve"),
            ("GET", "/api/projects/p1/environments/b1/restarts/r1/approve"),
            ("POST", "/api/projects/p1/environments/b1/restarts/r1"),
            ("POST", "/api/projects/p1/environments/b1/restarts/quick-approve/approve"),
            ("POST", "/api/projects/p1/environments/b1/restarts/r1/execute"),
        ] {
            assert!(!route_allowed(method, denied), "非法环境重启路由应拒绝: {method} {denied}");
        }
        for scope in ["backend/15/0", "frontend/1/123", "postgres/120/123", "docs-site_2/15/0"] {
            let route = format!("/api/projects/p1/environments/b1/evidence/{scope}");
            assert!(route_allowed("GET", &route));
            assert!(!route_allowed("POST", &route));
        }
        for scope in ["Site/1/0", "-site/1/0", "site.js/1/0", "backend/0/0", "backend/121/0",
            "backend/15/-1", "backend/15/253402300800"] {
            assert!(!route_allowed("GET", &format!("/api/projects/p1/environments/b1/evidence/{scope}")));
        }
    }

    #[test]
    fn allows_extended_routes_and_rejects_traversal_or_unknown() {
        for (method, route) in [
            ("GET", "/api/health/stack"),
            ("POST", "/api/projects"),
            ("GET", "/api/projects/p1/automation-settings"),
            ("POST", "/api/projects/p1/automation-settings"),
            ("GET", "/api/projects/p1/inbox"),
            ("GET", "/api/projects/p1/role-bindings"),
            ("POST", "/api/projects/p1/role-bindings"),
            ("POST", "/api/projects/p1/role-bindings/revoke"),
            ("GET", "/api/projects/p1/repositories"),
            ("POST", "/api/projects/p1/repositories"),
            ("GET", "/api/projects/p1/repositories/repo-1"),
            ("POST", "/api/projects/p1/repositories/repo-1/fetches"),
            ("GET", "/api/projects/p1/repositories/repo-1/operations/op-1"),
            ("GET", "/api/projects/p1/repositories/repo-1/pushes"),
            ("POST", "/api/projects/p1/repositories/repo-1/pushes"),
            ("GET", "/api/projects/p1/repositories/repo-1/push-config"),
            ("POST", "/api/projects/p1/repositories/repo-1/push-config"),
            ("GET", "/api/projects/p1/source-revisions"),
            ("GET", "/api/projects/p1/source-revisions?repository_id=repo-1"),
            ("GET", "/api/projects/p1/source-revisions/srev-1"),
            ("POST", "/api/projects/p1/source-revisions/srev-1/deployment-requirements"),
            ("GET", "/api/projects/p1/builds"),
            ("GET", "/api/projects/p1/builds?source_revision_id=srev-1&limit=20"),
            ("GET", "/api/projects/p1/builds?task_id=t1"),
            ("POST", "/api/projects/p1/builds"),
            ("GET", "/api/projects/p1/builds/build-op-1"),
            ("GET", "/api/projects/p1/source-acceptances"),
            ("POST", "/api/projects/p1/source-acceptances"),
            ("GET", "/api/projects/p1/source-acceptances/acc-1"),
            ("POST", "/api/projects/p1/source-acceptances/acc-1/revoke"),
            ("GET", "/api/projects/p1/release-validations"),
            ("POST", "/api/projects/p1/release-validations"),
            ("GET", "/api/projects/p1/release-validations/val-1"),
            ("POST", "/api/projects/p1/release-validations/val-1/revoke"),
            ("GET", "/api/projects/p1/releases/rel-1"),
            ("GET", "/api/projects/p1/releases/rel-1/validity"),
            ("POST", "/api/projects/p1/releases/rel-1/revoke"),
            ("POST", "/api/projects/p1/deliveries"),
            ("GET", "/api/projects/p1/environments/b1/config-preview"),
            ("GET", "/api/projects/p1/environments/b1/config-preview?release_id=rel-1"),
            ("GET", "/api/projects/p1/environments/b1/config-preview?release_id=rel-1&delivery_id=del-1&config_revision_id=cfg-1"),
            ("GET", "/api/projects/p1/targets"),
            ("GET", "/api/projects/p1/releases"),
            ("GET", "/api/projects/p1/environments"),
            ("GET", "/api/projects/p1/environments/b1"),
            ("GET", "/api/projects/p1/environments/b1/preauthorization"),
            ("POST", "/api/projects/p1/environments/b1/preauthorization"),
            ("GET", "/api/projects/p1/deliveries/d1"),
            ("GET", "/api/projects/p1/environments/b1/probes"),
            ("POST", "/api/projects/p1/environments/b1/probes"),
            ("POST", "/api/projects/p1/environments/b1/probes/trials"),
            ("GET", "/api/projects/p1/environments/b1/notification-policy"),
            ("POST", "/api/projects/p1/environments/b1/notification-policy"),
            ("GET", "/api/projects/p1/incidents"),
            ("GET", "/api/projects/p1/incidents/i1"),
            ("POST", "/api/projects/p1/incidents/i1/actions"),
            ("GET", "/api/projects/p1/deployment-plans"),
            ("GET", "/api/projects/p1/verification-environments"),
            ("POST", "/api/projects/p1/verification-environments"),
            ("GET", "/api/tasks/t1/verifications"),
            ("GET", "/api/tasks/t1/merge-queue"),
            ("GET", "/api/tasks/t1/resource-reservations"),
            ("GET", "/api/tasks/t1/checks/attempt1"),
            ("POST", "/api/tasks/t1/final-verifications"),
            ("POST", "/api/projects/p1/release-validations"),
            ("GET", "/api/projects/p1/release-validations/b1"),
            ("GET", "/api/projects/p1/deployment-plans/pl1/readiness"),
            ("GET", "/api/projects/p1/deployment-operations/op1"),
            ("POST", "/api/projects/p1/deployment-operations/op1/cancel"),
            ("GET", "/api/projects/p1/emergency-maintenance"),
            ("POST", "/api/projects/p1/emergency-maintenance/m1/approvals"),
            ("GET", "/api/projects/p1/targets/t1/tunnel"),
            ("POST", "/api/preview-authorizations/a1/revoke"),
            ("GET", "/api/model-configs"),
            ("POST", "/api/model-configs"),
            ("POST", "/api/model-configs/default"),
            ("POST", "/api/model-configs/cfg-1/delete"),
            ("GET", "/api/projects/p1/model-configs"),
            ("POST", "/api/projects/p1/model-configs"),
            ("POST", "/api/projects/p1/model-configs/default"),
            ("POST", "/api/projects/p1/model-configs/cfg-1/delete"),
            ("GET", "/api/projects/p1/merge-queue"),
            ("GET", "/api/merge-queue/merge-entry-1"),
            ("POST", "/api/tasks/t1/merge-queue"),
            ("POST", "/api/merge-queue/merge-entry-1/review"),
            ("POST", "/api/merge-queue/merge-entry-1/advance"),
            ("GET", "/api/tasks/t1/verifications/rep-1"),
            ("GET", "/api/tasks/t1/verifications/rep-1/markdown"),
            ("POST", "/api/tasks/t1/verification-selection"),
            ("GET", "/api/tasks/t1/candidates/fixed-candidate-1"),
            ("POST", "/api/tasks/t1/work-items/accept"),
            ("POST", "/api/tasks/t1/work-plan"),
            ("POST", "/api/tasks/t1/work-plan/transfer"),
            ("POST", "/api/tasks/t1/work-plan/revise"),
            ("POST", "/api/tasks/t1/work-plan/expand"),
            ("POST", "/api/tasks/t1/work-plan/consolidate"),
            ("POST", "/api/tasks/t1/work-plan/compose"),
            ("POST", "/api/tasks/t1/pause"),
            ("POST", "/api/tasks/t1/resume"),
            ("POST", "/api/tasks/t1/complete"),
            ("POST", "/api/tasks/t1/delete"),
            ("GET", "/api/tasks/t1/completion-report"),
            ("POST", "/api/projects/p1/releases"),
            ("POST", "/api/projects/p1/environments"),
            ("POST", "/api/projects/p1/environments/b1/configurations"),
            ("GET", "/api/projects/p1/environments/b1/secrets"),
            ("GET", "/api/projects/p1/environments/b1/config-files"),
            ("POST", "/api/projects/p1/environments/b1/deployment-plans"),
            ("POST", "/api/projects/p1/environments/b1/prepare-deployment"),
            ("POST", "/api/projects/p1/deployment-plans/pl1/preflight"),
            ("POST", "/api/projects/p1/deployment-plans/pl1/closeout"),
            ("POST", "/api/tasks/t1/review-runs"),
            ("POST", "/api/tasks/t1/verification-runs"),
            ("POST", "/api/tasks/t1/agent-runs/run-1/cancel"),
            ("POST", "/api/tasks/t1/agent-sessions/sess-1/delete"),
            ("GET", "/api/tasks/t1/rework"),
            ("POST", "/api/tasks/t1/rework/receive"),
            ("POST", "/api/tasks/t1/rework/resolve"),
            ("GET", "/api/workspaces/ws-1"),
            ("POST", "/api/workspaces/ws-1/handoffs"),
            ("GET", "/api/workspaces/ws-1/handoffs/ho-1"),
            ("POST", "/api/workspaces/ws-1/handoffs/ho-1/confirm-input"),
            ("POST", "/api/workspaces/ws-1/files"),
            ("POST", "/api/workspaces/ws-1/editor"),
            ("GET", "/api/workspaces/ws-1/handoffs/ho-1/diff"),
            ("POST", "/api/workspaces/ws-1/development-environments"),
            ("GET", "/api/development-environments/dev-1"),
            ("POST", "/api/development-environments/dev-1/suspend"),
            ("POST", "/api/development-environments/dev-1/resume"),
            ("POST", "/api/development-environments/dev-1/reset-data"),
            ("POST", "/api/development-environments/dev-1/dispose"),
        ] {
            assert!(route_allowed(method, route), "expected allowed: {method} {route}");
        }
        assert!(is_secret_route("POST", "/api/model-configs/secrets"));
        assert!(is_secret_route("POST", "/api/model-configs/test"));
        assert!(is_secret_route("POST", "/api/projects/p1/model-configs/secrets"));
        assert!(is_secret_route("POST", "/api/projects/p1/model-configs/test"));
        assert!(is_secret_route("POST", "/api/projects/p1/targets/ssh-probe"));
        assert!(is_secret_route("POST", "/api/projects/p1/targets/t1/tunnel/reconnect"));
        assert!(!route_allowed("POST", "/api/projects/p1/targets/t1/tunnel/reconnect"));
        assert!(!route_allowed("POST", "/api/projects/p1/deployment-plans/pl1/application"));
        assert!(is_secret_route("POST", "/api/projects/p1/targets/bootstrap-ssh"));
        assert!(is_secret_route("POST", "/api/projects/p1/targets/tgt-1/reconcile-executor"));
        assert!(!is_secret_route("GET", "/api/model-configs/secrets"));
        assert!(!is_secret_route("POST", "/api/projects/../model-configs/secrets"));
        assert!(!is_secret_route("POST", "/api/projects/../targets/bootstrap-ssh"));
        assert!(!route_allowed("POST", "/api/model-configs/secrets"));
        assert!(!route_allowed("POST", "/api/model-configs/test"));
        assert!(!route_allowed("POST", "/api/projects/p1/model-configs/secrets"));
        assert!(!route_allowed("POST", "/api/projects/p1/model-configs/test"));
        assert!(!route_allowed("POST", "/api/projects/p1/targets/ssh-probe"));
        assert!(!route_allowed("POST", "/api/projects/p1/targets/bootstrap-ssh"));
        assert!(!route_allowed("POST", "/api/projects/p1/targets/tgt-1/reconcile-executor"));
        assert_eq!(secret_route_limits("/api/projects/p1/targets/bootstrap-ssh"), (65536, Duration::from_secs(300)));
        assert_eq!(secret_route_limits("/api/projects/p1/targets/tgt-1/reconcile-executor"), (65536, Duration::from_secs(300)));
        assert_eq!(secret_route_limits("/api/projects/p1/targets/ssh-probe"), (65536, Duration::from_secs(60)));
        assert_eq!(secret_route_limits("/api/model-configs/secrets"), (16384, Duration::from_secs(20)));
        assert!(is_readonly_post("POST", "/api/projects/p1/deployment-plans/pl1/preflight"));
        assert!(is_readonly_post("POST", "/api/workspaces/ws-1/editor"));
        assert!(!is_readonly_post("POST", "/api/workspaces/ws-1/files"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/deployment-plans/pl1/closeout"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/deployment-operations/op1/cancel"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/emergency-maintenance/m1/approvals"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/environments/b1/probes/trials"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/environments/b1/notification-policy"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/environments/b1/prepare-deployment"));
        assert!(!route_allowed("GET", "/api/projects/p1/environments/b1/prepare-deployment"));
        assert!(!route_allowed("POST", "/api/projects/p1/inbox"));
        assert!(!route_allowed("POST", "/api/projects/p1/source-imports"));
        assert!(!route_allowed("GET", "/api/projects/p1/source-imports"));
        assert!(!route_allowed("GET", "/api/projects/p1/source-imports/op-1"));
        assert!(!route_allowed("POST", "/api/projects/p1/git-source-imports"));
        assert!(!route_allowed("POST", "/api/projects/p1/git-source-fetches"));
        assert!(!route_allowed("GET", "/api/projects/p1/git-source-pushes"));
        assert!(!route_allowed("POST", "/api/projects/p1/git-source-pushes"));
        assert!(!route_allowed("GET", "/api/projects/p1/git-push-config"));
        assert!(!route_allowed("POST", "/api/projects/p1/git-push-config"));
        assert!(!route_allowed("POST", "/api/tasks/t1/builds"));
        assert!(!route_allowed("GET", "/api/tasks/t1/builds/b1"));
        assert!(!route_allowed("GET", "/api/projects/p1/environments/b1/config-preview?delivery_id=d1"));
        assert!(!route_allowed("GET", "/api/projects/p1/environments/b1/config-preview?release_id=.."));
        assert!(!route_allowed("POST", "/api/projects/p1/environments/b1/config-preview"));
        assert!(!route_allowed("GET", "/api/projects/p1/builds?limit=0"));
        assert!(!route_allowed("GET", "/api/projects/p1/builds?limit=101"));
        assert!(!route_allowed("GET", "/api/projects/p1/source-revisions?foo=bar"));
        assert!(!route_allowed("POST", "/api/projects/p1/deliveries/d1"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/deliveries"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/builds"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/releases/rel-1/revoke"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/release-validations/val-1/revoke"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/source-acceptances/acc-1/revoke"));
        assert!(!is_secret_route("POST", "/api/projects/p1/repositories"));
        assert!(!is_secret_route("POST", "/api/projects/p1/repositories/repo-1/fetches"));
        assert!(!is_secret_route("POST", "/api/projects/p1/repositories/repo-1/pushes"));
        assert!(!is_secret_route("POST", "/api/projects/p1/repositories/repo-1/push-config"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/environments/b1/preauthorization"));
        assert!(!route_allowed("POST", "/api/projects/p1/environments/b1/notification-policy/webhook"));
        assert!(!route_allowed("POST", "/api/projects/p1/environments/b1/drift/restore"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/incidents/i1/actions"));
        assert!(!route_allowed("POST", "/api/projects/p1/incidents"));
        assert!(!route_allowed("GET", "/api/projects/p1/incidents/i1/actions"));
        assert!(!route_allowed("POST", "/api/projects/p1/incidents/i1/resolve"));
        assert!(!route_allowed("GET", "/api/projects/p1/environments/b1/probes/trials"));
        assert!(!route_allowed("POST", "/api/projects/p1/environments/b1/probes/results"));
        assert!(!route_allowed("POST", "/api/projects/p1/emergency-maintenance"));
        assert!(!route_allowed("POST", "/api/tasks/t1/resource-reservations"));
        assert!(!route_allowed("POST", "/api/tasks/t1/release-validations"));
        assert!(!route_allowed("POST", "/api/projects/p1/emergency-maintenance/m1/recover"));
        assert!(!route_allowed("POST", "/api/projects/p1/emergency-maintenance/m1/unlock"));
        assert!(!route_allowed("POST", "/api/projects/p1/deployment-plans/pl1/cancel"));
        assert!(is_markdown_route("GET", "/api/tasks/t1/verifications/rep-1/markdown"));
        assert!(!is_markdown_route("POST", "/api/tasks/t1/verifications/rep-1/markdown"));
        assert!(!is_markdown_route("GET", "/api/tasks/t1/verifications/rep-1"));
        assert!(!route_allowed("GET", "/api/tasks/t1/verifications/../other/markdown"));
        assert!(!route_allowed("POST", "/api/projects/p1/verification-impacts"));
        assert!(!route_allowed("DELETE", "/api/tasks/t1"));
        assert!(!route_allowed("GET", "/api/tasks/t1/pause"));
        assert!(!route_allowed("GET", "/api/tasks/t1/resume"));
        assert!(!route_allowed("GET", "/api/tasks/t1/work-plan/compose"));
        assert!(route_allowed("GET", "/api/projects?after=proj-050&limit=50"));
        assert!(route_allowed("GET", "/api/projects?after=proj-050"));
        assert!(route_allowed("GET", "/api/projects?limit=100"));
        assert!(route_allowed("GET", "/api/projects/p1/role-bindings?limit=50"));
        assert!(route_allowed("GET", "/api/projects/p1/role-bindings?after=bind-050&limit=50"));
        assert!(!route_allowed("GET", "/api/projects/p1/role-bindings?"));
        assert!(!route_allowed("GET", "/api/projects/p1/role-bindings?limit=101"));
        assert!(!route_allowed("GET", "/api/projects/p1/role-bindings?after=..&limit=10"));
        assert!(route_allowed("PATCH", "/api/projects/p1"));
        assert!(!route_allowed("PATCH", "/api/projects"));
        assert!(!route_allowed("PATCH", "/api/tasks/t1"));
        assert!(route_allowed("POST", "/api/tasks/t1/candidate-previews"));
        assert!(route_allowed("POST", "/api/tasks/t1/development-previews"));
        assert!(route_allowed("GET", "/api/preview-environments/env-1/access-request"));
        assert!(route_allowed("POST", "/api/preview-environments/env-1/stop"));
        assert!(!route_allowed("POST", "/api/preview-environments/env-1/access"));
        assert!(!route_allowed("GET", "/api/projects?"));
        assert!(!route_allowed("GET", "/api/projects?limit=0"));
        assert!(!route_allowed("GET", "/api/projects?limit=101"));
        assert!(!route_allowed("GET", "/api/projects?after=p1&after=p2"));
        assert!(!route_allowed("GET", "/api/projects?after=..&limit=10"));
        assert!(!route_allowed("GET", "/api/projects?foo=bar"));
        assert!(!route_allowed("GET", "/api/tasks/t1?after=x"));
    }

    #[test]
    fn git_credentials_fetches_and_task_dev_env_routes() {
        let task_dev_envs = "/api/projects/p1/tasks/t1/development-environments";
        assert!(route_allowed("GET", task_dev_envs));
        assert!(!route_allowed("POST", task_dev_envs));
        assert!(!route_allowed("GET", "/api/projects/p1/tasks/../development-environments"));
        assert!(!route_allowed("GET", "/api/projects/p1/tasks/t1/development-environments/dev-1"));

        let task_preview_envs = "/api/projects/p1/tasks/t1/preview-environments";
        assert!(route_allowed("GET", task_preview_envs));
        assert!(!route_allowed("POST", task_preview_envs));
        assert!(!route_allowed("GET", "/api/projects/p1/tasks/../preview-environments"));
        assert!(!route_allowed("GET", "/api/projects/p1/tasks/t1/preview-environments/env-1"));

        for valid_mq in [
            "/api/projects/p1/merge-queue",
            "/api/projects/p1/merge-queue?limit=50",
            "/api/projects/p1/merge-queue?source_id=src-1&target_branch=main&state=awaiting_evidence&cursor=0&limit=50",
            "/api/projects/p1/merge-queue?target_branch=release%2Fv1.0&cursor=50&limit=128",
        ] {
            assert!(route_allowed("GET", valid_mq), "expected allowed: {valid_mq}");
        }
        for invalid_mq in [
            "/api/projects/p1/merge-queue?",
            "/api/projects/p1/merge-queue?limit=0",
            "/api/projects/p1/merge-queue?limit=129",
            "/api/projects/p1/merge-queue?state=unknown",
            "/api/projects/p1/merge-queue?target_branch=..%2Fmain",
            "/api/projects/p1/merge-queue?cursor=1&cursor=2",
            "/api/projects/p1/merge-queue?foo=bar",
        ] {
            assert!(!route_allowed("GET", invalid_mq), "expected rejected: {invalid_mq}");
        }

        let repo_fetch = "/api/projects/p1/repositories/repo-1/fetches";
        assert!(route_allowed("POST", repo_fetch));
        assert!(!route_allowed("GET", repo_fetch));
        assert!(!is_readonly_post("POST", repo_fetch));
        assert!(!is_secret_route("POST", repo_fetch));
        assert!(!route_allowed("POST", "/api/projects/p1/git-source-fetches"));

        let creds = "/api/projects/p1/git-credentials";
        let revoke = "/api/projects/p1/git-credentials/cred-1/revoke";
        assert!(route_allowed("GET", creds));
        assert!(!is_secret_route("GET", creds));
        assert!(is_secret_route("POST", creds));
        assert!(is_secret_route("POST", revoke));
        assert!(!route_allowed("POST", creds));
        assert!(!route_allowed("POST", revoke));
        assert!(!route_allowed("GET", revoke));
        assert!(!is_secret_route("POST", "/api/projects/../git-credentials"));
        assert!(!is_secret_route("POST", "/api/projects/p1/git-credentials/../revoke"));
        assert_eq!(secret_route_limits(creds), (65536, Duration::from_secs(20)));
        assert_eq!(secret_route_limits(revoke), (16384, Duration::from_secs(20)));

        let reg_creds = "/api/projects/p1/registry-credentials";
        let reg_item = "/api/projects/p1/registry-credentials/rc-1";
        let reg_revoke = "/api/projects/p1/registry-credentials/rc-1/revoke";
        assert!(route_allowed("GET", reg_creds));
        assert!(!is_secret_route("GET", reg_creds));
        assert!(is_secret_route("POST", reg_creds));
        assert!(is_secret_route("POST", reg_revoke));
        assert!(route_allowed("DELETE", reg_item));
        assert!(!route_allowed("POST", reg_creds));
        assert!(!route_allowed("DELETE", reg_creds));
        assert!(!route_allowed("DELETE", "/api/projects/p1/registry-credentials/.."));
        assert_eq!(secret_route_limits(reg_creds), (65536, Duration::from_secs(20)));

        for (method, route) in [
            ("GET", "/api/projects/p1/deployment-plans/pl1/application"),
            ("GET", "/api/projects/p1/deployment-plans/pl1/application/"),
            ("GET", "/api/projects/p1/deployment-plans/pl1/application/assets/app.wasm?v=123"),
            ("POST", "/api/projects/p1/deployment-plans/pl1/application/api/v1/upload?mode=raw"),
            ("PUT", "/api/projects/p1/deployment-plans/pl1/application/api/items/42"),
            ("PATCH", "/api/projects/p1/deployment-plans/pl1/application/api/items/42"),
            ("DELETE", "/api/projects/p1/deployment-plans/pl1/application/api/items/42"),
            ("HEAD", "/api/projects/p1/deployment-plans/pl1/application/favicon.ico"),
            ("OPTIONS", "/api/projects/p1/deployment-plans/pl1/application/api/cors"),
        ] {
            assert!(deployed_app_route_allowed(method, route), "expected deployed app route allowed: {method} {route}");
        }
        for (method, route) in [
            ("TRACE", "/api/projects/p1/deployment-plans/pl1/application/"),
            ("GET", "/api/projects/../deployment-plans/pl1/application/"),
            ("GET", "/api/projects/p1/deployment-plans/pl1/application/../secrets"),
            ("GET", "/api/projects/p1/deployment-plans/pl1/application/%2e%2e/secrets"),
            ("GET", "/api/projects/p1/deployment-plans/pl1/application/a\\b"),
            ("GET", "/api/projects/p1/deployment-plans/pl1/application/index.html#frag"),
        ] {
            assert!(!deployed_app_route_allowed(method, route), "expected deployed app route denied: {method} {route}");
        }
    }

    #[test]
    fn probes_channels_logs_backups_and_rollbacks_routes() {
        for (method, route) in [
            ("POST", "/api/projects/p1/environments/b1/probes/api-health/delete"),
            ("GET", "/api/projects/p1/environments/b1/notification-channels"),
            ("POST", "/api/projects/p1/environments/b1/notification-channels/ch-1/delete"),
            ("POST", "/api/projects/p1/environments/b1/notification-channels/ch-1/test"),
            ("GET", "/api/projects/p1/environments/b1/backups"),
            ("POST", "/api/projects/p1/environments/b1/backups"),
            ("POST", "/api/projects/p1/environments/b1/backups/bk-1/approve"),
            ("POST", "/api/projects/p1/environments/b1/backups/bk-1/delete"),
            ("POST", "/api/projects/p1/environments/b1/backups/bk-1/restore"),
            ("GET", "/api/projects/p1/environments/b1/restores"),
            ("POST", "/api/projects/p1/environments/b1/restores/rs-1/approve"),
            ("POST", "/api/projects/p1/environments/b1/rollbacks"),
            ("GET", "/api/projects/p1/environments/b1/services/api/logs"),
            ("GET", "/api/projects/p1/environments/b1/services/web-app_1/logs?tail=200&follow=false"),
            ("GET", "/api/projects/p1/environments/b1/services/api/logs?tail=50&level=ERROR&stream=stderr"),
            ("GET", "/api/projects/p1/environments/b1/services/worker/logs?tail=1000&stream=tty&level=WARN&follow=false"),
        ] {
            assert!(route_allowed(method, route), "expected operations route allowed: {method} {route}");
        }

        // Notification channel creation carries optional secret and must go through secret route only.
        let create_ch = "/api/projects/p1/environments/b1/notification-channels";
        assert!(is_secret_route("POST", create_ch));
        assert!(!is_secret_route("GET", create_ch));
        assert!(!route_allowed("POST", create_ch));
        assert_eq!(secret_route_limits(create_ch), (65536, Duration::from_secs(20)));
        assert!(!is_secret_route("POST", "/api/projects/../environments/b1/notification-channels"));

        // Channel test is a readonly POST; delete/backups/rollbacks are mutating commands.
        assert!(is_readonly_post("POST", "/api/projects/p1/environments/b1/notification-channels/ch-1/test"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/environments/b1/notification-channels/ch-1/delete"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/environments/b1/backups"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/environments/b1/rollbacks"));

        for (method, route) in [
            ("DELETE", "/api/projects/p1/environments/b1/probes/api-health"),
            ("DELETE", "/api/projects/p1/environments/b1/notification-channels/ch-1"),
            ("DELETE", "/api/projects/p1/environments/b1/backups/bk-1"),
            ("GET", "/api/projects/p1/environments/b1/rollbacks"),
            ("POST", "/api/projects/p1/environments/b1/restores"),
            ("GET", "/api/projects/p1/environments/b1/services/api/logs?tail=200&follow=true"),
            ("GET", "/api/projects/p1/environments/b1/services/api/logs?tail=0"),
            ("GET", "/api/projects/p1/environments/b1/services/api/logs?tail=1001"),
            ("GET", "/api/projects/p1/environments/b1/services/api/logs?level=TRACE"),
            ("GET", "/api/projects/p1/environments/b1/services/api/logs?stream=stdin"),
            ("GET", "/api/projects/p1/environments/b1/services/api/logs?tail=10&tail=20"),
            ("GET", "/api/projects/p1/environments/b1/services/api/logs?foo=bar"),
            ("GET", "/api/projects/p1/environments/b1/services/Api/logs?tail=100"),
            ("GET", "/api/projects/p1/environments/b1/services/-api/logs?tail=100"),
            ("POST", "/api/projects/p1/environments/b1/services/api/logs"),
            ("POST", "/api/projects/p1/environments/b1/backups/../delete"),
        ] {
            assert!(!route_allowed(method, route), "expected operations route denied: {method} {route}");
        }
    }

    #[test]
    fn project_operations_routes_and_query_filters() {
        let base = "/api/projects/p1/operations";
        assert!(route_allowed("GET", base));
        assert!(route_allowed("GET", &format!("{base}/build-operation-abc123")));
        assert!(route_allowed("GET", &format!("{base}/deployment-deadbeef")));
        assert!(!is_secret_route("GET", base));
        assert!(!is_readonly_post("POST", base));

        for kind in [
            "build", "workspace", "development", "source", "deployment",
            "final_check", "release_check", "merge", "preview", "preview_stop", "storage", "runner_warmup",
            "source_push", "github_actions", "restart", "backup", "restore",
        ] {
            assert!(route_allowed("GET", &format!("{base}?kind={kind}")), "kind allowed: {kind}");
            assert!(route_allowed("GET", &format!("{base}?limit=50&kind={kind}")), "limit+kind allowed: {kind}");
            assert!(route_allowed("GET", &format!("{base}?kind={kind}&limit=100")), "kind+limit allowed: {kind}");
        }
        for valid in [
            "/api/projects/p1/operations?limit=1",
            "/api/projects/p1/operations?limit=50",
            "/api/projects/p1/operations?limit=100",
            "/api/projects/p1/operations?after=cur_Op-01",
            "/api/projects/p1/operations?limit=25&after=eyJpZCI6MX0&kind=build",
        ] {
            assert!(route_allowed("GET", valid), "expected allowed: {valid}");
        }

        for (method, route) in [
            ("GET", "/api/projects/p1/operations?"),
            ("GET", "/api/projects/p1/operations?limit=0"),
            ("GET", "/api/projects/p1/operations?limit=101"),
            ("GET", "/api/projects/p1/operations?limit=-1"),
            ("GET", "/api/projects/p1/operations?limit=abc"),
            ("GET", "/api/projects/p1/operations?limit=10&limit=20"),
            ("GET", "/api/projects/p1/operations?after="),
            ("GET", "/api/projects/p1/operations?after=bad.cursor"),
            ("GET", "/api/projects/p1/operations?after=c1&after=c2"),
            ("GET", "/api/projects/p1/operations?kind=build&kind=source"),
            ("GET", "/api/projects/p1/operations?kind=unknown"),
            ("GET", "/api/projects/p1/operations?kind=BUILD"),
            ("GET", "/api/projects/p1/operations?kind=build%20"),
            ("GET", "/api/projects/p1/operations?foo=bar"),
            ("GET", "/api/projects/p1/operations?limit=10&extra=1"),
            ("GET", "/api/projects/p1/operations?limit"),
            ("GET", "/api/projects/p1/operations?limit=10#frag"),
            ("GET", "/api/projects/p1/operations?limit=10?extra=1"),
            ("GET", "/api/projects/p1/operations?limit=10\\x"),
            ("GET", "/api/projects/p1/operations/op-1?limit=10"),
            ("GET", "/api/projects/p1/operations/.."),
            ("GET", "/api/projects/p1/operations/%2e%2e"),
            ("GET", "/api/projects/p1/operations/op-1/extra"),
            ("POST", "/api/projects/p1/operations"),
            ("POST", "/api/projects/p1/operations/op-1"),
            ("DELETE", "/api/projects/p1/operations/op-1"),
        ] {
            assert!(!route_allowed(method, route), "expected denied: {method} {route}");
        }
    }

    #[test]
    fn overview_and_paged_project_list_routes() {
        assert_eq!(API_SCHEMA, "hub-api-r38");

        // 校验辅助函数边界
        let max_cursor = "a".repeat(180);
        let too_long_cursor = "a".repeat(181);
        assert!(is_safe_cursor("Abc_09-xyZ"));
        assert!(is_safe_cursor(&max_cursor));
        assert!(!is_safe_cursor(""));
        assert!(!is_safe_cursor(&too_long_cursor));
        assert!(!is_safe_cursor("cur.1"));
        assert!(!is_safe_cursor("cur%201"));
        assert!(!is_safe_cursor("cur+1"));

        let max_token = format!("a{}", "1".repeat(31));
        let too_long_token = format!("a{}", "1".repeat(32));
        assert!(is_safe_filter_token("open"));
        assert!(is_safe_filter_token("in_progress_2"));
        assert!(is_safe_filter_token(&max_token));
        assert!(!is_safe_filter_token(""));
        assert!(!is_safe_filter_token(&too_long_token));
        assert!(!is_safe_filter_token("Open"));
        assert!(!is_safe_filter_token("1open"));
        assert!(!is_safe_filter_token("_open"));
        assert!(!is_safe_filter_token("in-progress"));

        let max_search = "a".repeat(80);
        let too_long_search = "a".repeat(81);
        let cn_search = "%E9%83%A8%E7%BD%B2%20v2";
        assert!(is_safe_search_query("hello%20world"));
        assert!(is_safe_search_query(cn_search));
        assert!(is_safe_search_query(&max_search));
        assert!(!is_safe_search_query(""));
        assert!(!is_safe_search_query(&too_long_search));
        assert!(!is_safe_search_query("bad%00query"));
        assert!(!is_safe_search_query("bad%0Aquery"));
        assert!(!is_safe_search_query("bad%1Fquery"));
        assert!(!is_safe_search_query("bad%7Fquery"));
        assert!(!is_safe_search_query("bad\tquery"));
        assert!(!is_safe_search_query("%FF"));

        // 旧 /snapshot 必须拒绝，新 /overview 仅无参放行
        assert!(!route_allowed("GET", "/api/projects/p1/snapshot"));
        assert!(!route_allowed("GET", "/api/projects/p1/snapshot?limit=10"));
        assert!(route_allowed("GET", "/api/projects/p1/overview"));
        assert!(!route_allowed("GET", "/api/projects/p1/overview?limit=10"));
        assert!(!route_allowed("POST", "/api/projects/p1/overview"));

        // 6 类分页与筛选路由合法请求放行
        let max_cn_search = "%E4%BB%BB".repeat(80);
        let tasks_long_cn = format!("/api/projects/p1/tasks?limit=50&after={max_cursor}&state=in_progress&search={max_cn_search}");
        let valid_routes = [
            "/api/projects/p1/tasks",
            "/api/projects/p1/tasks?limit=20",
            "/api/projects/p1/tasks?after=cur_1-A&limit=100&state=waiting_review&search=%E7%99%BB%E5%BD%95%20API",
            tasks_long_cn.as_str(),
            "/api/projects/p1/releases",
            "/api/projects/p1/releases?limit=1",
            "/api/projects/p1/releases?limit=100&after=rel_Cursor-99",
            "/api/projects/p1/deployment-plans",
            "/api/projects/p1/deployment-plans?limit=30&after=dp_1&binding_id=env-prod&status=ready_to_deploy",
            "/api/projects/p1/incidents",
            "/api/projects/p1/incidents?limit=25&after=inc_2&state=investigating&binding_id=env-prod",
            "/api/projects/p1/operations?limit=10&after=op_3&kind=deployment",
            "/api/projects/p1/deliveries",
            "/api/projects/p1/deliveries?limit=40&after=del_4&task_id=t1&release_id=r1&binding_id=b1&incident_id=i1",
        ];
        for route in valid_routes {
            assert!(route_allowed("GET", route), "应放行分页路由: GET {route}");
        }

        // 非法游标、越界 limit、重复键、非法枚举、注入控制字符或未知参数必须拒绝
        let tasks_too_long_after = format!("/api/projects/p1/tasks?after={too_long_cursor}");
        let tasks_too_long_search = format!("/api/projects/p1/tasks?search={too_long_search}");
        let releases_too_long_after = format!("/api/projects/p1/releases?after={too_long_cursor}");
        let denied_routes = [
            "/api/projects/p1/tasks?",
            "/api/projects/p1/tasks?limit=0",
            "/api/projects/p1/tasks?limit=101",
            "/api/projects/p1/tasks?limit=10&limit=20",
            "/api/projects/p1/tasks?after=c1&after=c2",
            "/api/projects/p1/tasks?after=bad/cursor",
            "/api/projects/p1/tasks?after=bad.cursor",
            "/api/projects/p1/tasks?after=bad%20cursor",
            tasks_too_long_after.as_str(),
            "/api/projects/p1/tasks?state=BadState",
            "/api/projects/p1/tasks?state=in-progress",
            "/api/projects/p1/tasks?state=open&state=closed",
            "/api/projects/p1/tasks?search=",
            "/api/projects/p1/tasks?search=abc%0Adef",
            "/api/projects/p1/tasks?search=abc%00def",
            "/api/projects/p1/tasks?search=abc%7Fdef",
            "/api/projects/p1/tasks?search=a&search=b",
            tasks_too_long_search.as_str(),
            "/api/projects/p1/tasks?foo=bar",
            "/api/projects/p1/releases?",
            "/api/projects/p1/releases?limit=0",
            "/api/projects/p1/releases?limit=101",
            "/api/projects/p1/releases?limit=10&limit=10",
            "/api/projects/p1/releases?after=r1&after=r2",
            "/api/projects/p1/releases?after=..",
            releases_too_long_after.as_str(),
            "/api/projects/p1/releases?state=active",
            "/api/projects/p1/deployment-plans?",
            "/api/projects/p1/deployment-plans?limit=101",
            "/api/projects/p1/deployment-plans?after=bad+cur",
            "/api/projects/p1/deployment-plans?binding_id=..",
            "/api/projects/p1/deployment-plans?binding_id=b1&binding_id=b2",
            "/api/projects/p1/deployment-plans?status=INVALID",
            "/api/projects/p1/deployment-plans?status=a&status=b",
            "/api/projects/p1/deployment-plans?state=open",
            "/api/projects/p1/incidents?",
            "/api/projects/p1/incidents?limit=0",
            "/api/projects/p1/incidents?after=bad=cur",
            "/api/projects/p1/incidents?state=Open",
            "/api/projects/p1/incidents?binding_id=..%2Fenv",
            "/api/projects/p1/incidents?binding_id=b1&binding_id=b2",
            "/api/projects/p1/incidents?status=open",
            "/api/projects/p1/deliveries?",
            "/api/projects/p1/deliveries?limit=0",
            "/api/projects/p1/deliveries?limit=101",
            "/api/projects/p1/deliveries?after=a.b",
            "/api/projects/p1/deliveries?task_id=..",
            "/api/projects/p1/deliveries?task_id=t1&task_id=t2",
            "/api/projects/p1/deliveries?release_id=a%2Fb",
            "/api/projects/p1/deliveries?binding_id=b1&binding_id=b2",
            "/api/projects/p1/deliveries?incident_id=i1&incident_id=i2",
            "/api/projects/p1/deliveries?unknown=1",
        ];
        for route in denied_routes {
            assert!(!route_allowed("GET", route), "应拒绝非法分页路由: GET {route}");
        }
    }

    #[test]
    fn interface_proposal_routes_and_query_filters() {
        for (method, route) in [
            ("GET", "/api/tasks/t1/interface-proposals"),
            ("GET", "/api/tasks/t1/interface-proposals?state=all"),
            ("GET", "/api/tasks/t1/interface-proposals?state=open"),
            ("GET", "/api/tasks/t1/interface-proposals?state=decided"),
            ("GET", "/api/tasks/t1/interface-proposals?limit=1"),
            ("GET", "/api/tasks/t1/interface-proposals?limit=64"),
            ("GET", "/api/tasks/t1/interface-proposals?state=open&limit=32"),
            ("GET", "/api/tasks/t1/interface-proposals?limit=16&state=decided"),
            ("POST", "/api/tasks/t1/interface-proposals/prop-1/resolve"),
        ] {
            assert!(route_allowed(method, route), "应放行接口变更提案路由: {method} {route}");
        }

        let resolve = "/api/tasks/t1/interface-proposals/prop-1/resolve";
        assert!(!is_readonly_post("POST", resolve));
        assert!(!is_secret_route("POST", resolve));

        for (method, route) in [
            ("POST", "/api/tasks/t1/interface-proposals"),
            ("GET", "/api/tasks/t1/interface-proposals/prop-1"),
            ("GET", "/api/tasks/t1/interface-proposals/prop-1/resolve"),
            ("POST", "/api/tasks/t1/interface-proposals/prop-1"),
            ("POST", "/api/tasks/t1/interface-proposals/prop-1/approve"),
            ("POST", "/api/tasks/t1/interface-proposals/prop-1/resolve?state=open"),
            ("GET", "/api/tasks/../interface-proposals"),
            ("POST", "/api/tasks/t1/interface-proposals/../resolve"),
            ("POST", "/api/tasks/t1/interface-proposals/a%2Fb/resolve"),
            ("GET", "/api/tasks/t1/interface-proposals?"),
            ("GET", "/api/tasks/t1/interface-proposals?state=pending"),
            ("GET", "/api/tasks/t1/interface-proposals?state=open&state=decided"),
            ("GET", "/api/tasks/t1/interface-proposals?limit=0"),
            ("GET", "/api/tasks/t1/interface-proposals?limit=65"),
            ("GET", "/api/tasks/t1/interface-proposals?limit=abc"),
            ("GET", "/api/tasks/t1/interface-proposals?limit=10&limit=20"),
            ("GET", "/api/tasks/t1/interface-proposals?foo=bar"),
        ] {
            assert!(!route_allowed(method, route), "应拒绝非法接口变更提案路由: {method} {route}");
        }
    }
}
