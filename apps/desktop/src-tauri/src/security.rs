use reqwest::Url;
use std::time::Duration;
use tauri::WebviewWindow;

pub use crate::routes_generated::{
    route_allowed, route_allows_empty_body, route_requires_idempotency, API_SCHEMA,
};

pub const MAX_BYTES: usize = 2 * 1024 * 1024;
pub const MAX_FILE_EDIT_BYTES: usize = 2 * 1024 * 1024;
pub const MAX_FILE_READ_BYTES: usize = 4 * 1024 * 1024;

pub fn trusted(window: &WebviewWindow) -> Result<(), String> {
    let url = window.url().map_err(|_| "window_not_trusted")?;
    let packaged = url.scheme() == "tauri"
        || (matches!(url.scheme(), "http" | "https")
            && url.host_str() == Some("tauri.localhost")
            && url.port().is_none());
    let development = cfg!(debug_assertions)
        && url.scheme() == "http"
        && url.host_str() == Some("127.0.0.1")
        && url.port() == Some(14200);
    if window.label() != "main" || !(packaged || development) {
        return Err("window_not_trusted".into());
    }
    Ok(())
}

pub fn endpoint(value: &str, dev_loopback: bool) -> Result<String, String> {
    let url = Url::parse(value.trim()).map_err(|_| "hub_url_invalid")?;
    let local = matches!(url.host_str(), Some("127.0.0.1" | "[::1]" | "::1"));
    if url.host_str().is_none()
        || !url.username().is_empty()
        || url.password().is_some()
        || url.query().is_some()
        || url.fragment().is_some()
        || url.path() != "/"
        || !(url.scheme() == "https" || (url.scheme() == "http" && local && dev_loopback))
    {
        return Err("hub_https_or_explicit_loopback_required".into());
    }
    Ok(url.as_str().trim_end_matches('/').to_owned())
}

pub fn client() -> Result<reqwest::Client, String> {
    reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .connect_timeout(Duration::from_secs(5))
        .timeout(Duration::from_secs(35))
        .build()
        .map_err(|_| "hub_client_unavailable".into())
}

pub fn entry(base: &str) -> Result<keyring::Entry, String> {
    keyring::Entry::new("com.cloudhelm.desktop", base).map_err(|_| "credential_store_unavailable".into())
}

pub fn credential(base: &str) -> Result<String, String> {
    entry(base)?.get_password().map_err(|_| "credential_not_available".into())
}

pub fn import_credential() -> Result<String, String> {
    let file = rfd::FileDialog::new()
        .set_title("导入受保护的 Hub 会话凭据")
        .pick_file()
        .ok_or("credential_import_cancelled")?;
    let metadata = std::fs::metadata(&file).map_err(|_| "credential_file_unavailable")?;
    if !metadata.is_file() || metadata.len() > 128 {
        return Err("credential_file_invalid".into());
    }
    let content = std::fs::read_to_string(file).map_err(|_| "credential_file_invalid")?;
    let token = content.trim();
    if token.len() < 32 || token.len() > 100 || !token.bytes().all(|b| b.is_ascii_graphic()) {
        return Err("credential_file_invalid".into());
    }
    Ok(token.to_owned())
}

pub(crate) fn is_safe_segment(part: &str) -> bool {
    !part.is_empty()
        && part.chars().count() <= 160
        && !matches!(part, "." | "..")
        && !part.chars().any(|c| c.is_control() || "/\\?#%".contains(c))
}

pub(crate) fn is_safe_service_key(service: &str) -> bool {
    !service.is_empty()
        && service.len() <= 63
        && !service.starts_with(['_', '-'])
        && service
            .bytes()
            .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-'))
}

pub(crate) fn is_safe_config_id(value: &str) -> bool {
    let mut bytes = value.bytes();
    let Some(first) = bytes.next() else { return false; };
    value.len() <= 80
        && (first.is_ascii_lowercase() || first.is_ascii_digit())
        && bytes.all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'.' | b'_' | b'-'))
}

pub(crate) fn is_safe_cursor(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= 180
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

pub(crate) fn is_safe_filter_token(value: &str, max_len: usize) -> bool {
    let mut bytes = value.bytes();
    let Some(first) = bytes.next() else { return false; };
    value.len() <= max_len
        && first.is_ascii_lowercase()
        && bytes.all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

pub(crate) fn is_safe_search_query(value: &str, max_chars: usize) -> bool {
    let Ok(decoded) = percent_encoding::percent_decode_str(value).decode_utf8() else {
        return false;
    };
    let count = decoded.chars().count();
    (1..=max_chars).contains(&count) && !decoded.bytes().any(|b| b < 0x20 || b == 0x7f)
}

pub(crate) fn is_safe_branch_name(value: &str, max_len: usize) -> bool {
    !value.is_empty()
        && value.len() <= max_len
        && !value.starts_with(['/', '-'])
        && !value.ends_with('/')
        && !value.contains("..")
        && !value.contains("//")
        && !value
            .chars()
            .any(|c| c.is_control() || c.is_whitespace() || "\\?#%".contains(c))
}

pub(crate) fn decode_route_parts(route: &str) -> Option<Vec<String>> {
    if route.len() > 4096 || route.contains(['?', '#', '\\']) {
        return None;
    }
    let decoded: Result<Vec<_>, _> = route
        .split('/')
        .map(|part| percent_encoding::percent_decode_str(part).decode_utf8().map(|v| v.into_owned()))
        .collect();
    let decoded = decoded.ok()?;
    if decoded.iter().skip(1).any(|p| !is_safe_segment(p)) {
        return None;
    }
    Some(decoded)
}

pub fn is_markdown_route(method: &str, route: &str) -> bool {
    let Some(decoded) = decode_route_parts(route) else { return false; };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    matches!((method, parts.as_slice()), ("GET", ["", "api", "tasks", _, "verifications", _, "markdown"]))
}

pub(crate) fn is_safe_relative_path(path: &str, allow_empty: bool) -> bool {
    if path.is_empty() {
        return allow_empty;
    }
    if path.len() > 1024
        || path.starts_with('/')
        || path.ends_with('/')
        || path.contains('\\')
        || path.chars().any(|c| c.is_control())
    {
        return false;
    }
    for segment in path.split('/') {
        if segment.is_empty() || matches!(segment, "." | "..") {
            return false;
        }
        let bytes = segment.as_bytes();
        if bytes.len() >= 2 && bytes[0].is_ascii_alphabetic() && bytes[1] == b':' {
            return false;
        }
    }
    true
}

fn validate_file_route_query(query: &str, allow_format: bool, allow_empty_path: bool, allow_read_opts: bool) -> bool {
    if query.is_empty()
        || query.len() > 2048
        || query.contains(['?', '#', '\\'])
        || query.chars().any(|c| c.is_control())
    {
        return false;
    }
    let mut seen: Vec<&str> = Vec::new();
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else {
            return false;
        };
        if seen.contains(&key) {
            return false;
        }
        seen.push(key);
        let Ok(decoded) = percent_encoding::percent_decode_str(raw_value).decode_utf8() else {
            return false;
        };
        let valid = match key {
            "path" => is_safe_relative_path(&decoded, allow_empty_path),
            "ref" | "branch" | "commit" => is_safe_branch_name(&decoded, 200),
            "download" if !allow_read_opts => matches!(raw_value, "0" | "1" | "true" | "false"),
            "format" if allow_format => matches!(raw_value, "zip" | "tar" | "tar.gz" | "tgz"),
            "revision" if allow_read_opts => is_safe_segment(&decoded),
            "max_bytes" if allow_read_opts => {
                !raw_value.is_empty()
                    && raw_value.bytes().all(|b| b.is_ascii_digit())
                    && raw_value
                        .parse::<u64>()
                        .is_ok_and(|v| (1..=10_485_760).contains(&v))
            }
            "include_content" if allow_read_opts => matches!(raw_value, "true" | "false"),
            _ => false,
        };
        if !valid {
            return false;
        }
    }
    true
}

fn split_route_for_file_query(route: &str) -> Option<(&str, Option<&str>)> {
    if route.len() > 4096 || route.contains(['#', '\\']) || route.chars().any(|c| c.is_control()) {
        return None;
    }
    Some(match route.split_once('?') {
        Some((path, query)) => (path, Some(query)),
        None => (route, None),
    })
}

pub fn is_file_upload_route(method: &str, route: &str) -> bool {
    let Some(decoded) = decode_route_parts(route) else {
        return false;
    };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    match (method, parts.as_slice()) {
        ("POST", ["", "api", "projects", _, "repositories", repo_id, "files", "upload"]) => {
            *repo_id != "import-upload"
        }
        ("POST", ["", "api", "projects", _, "repositories", "import-upload"]) => true,
        ("POST", ["", "api", "workspaces", _, "files", "upload"]) => true,
        _ => false,
    }
}

pub fn is_file_raw_route(method: &str, route: &str) -> bool {
    if method != "GET" {
        return false;
    }
    let Some((path, query)) = split_route_for_file_query(route) else {
        return false;
    };
    let Some(decoded) = decode_route_parts(path) else {
        return false;
    };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    let matched = match parts.as_slice() {
        ["", "api", "projects", _, "repositories", repo_id, "raw"] => *repo_id != "import-upload",
        ["", "api", "workspaces", _, "raw"] => true,
        _ => false,
    };
    if !matched {
        return false;
    }
    query.is_none_or(|q| validate_file_route_query(q, false, false, false))
}

fn is_file_archive_route(method: &str, route: &str) -> bool {
    if method != "GET" {
        return false;
    }
    let Some((path, query)) = split_route_for_file_query(route) else {
        return false;
    };
    let Some(decoded) = decode_route_parts(path) else {
        return false;
    };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    let matched = match parts.as_slice() {
        ["", "api", "projects", _, "repositories", repo_id, "archive"] => *repo_id != "import-upload",
        ["", "api", "workspaces", _, "archive"] => true,
        _ => false,
    };
    if !matched {
        return false;
    }
    query.is_none_or(|q| validate_file_route_query(q, true, true, false))
}

pub fn is_file_download_route(method: &str, route: &str) -> bool {
    is_file_raw_route(method, route) || is_file_archive_route(method, route)
}

pub fn is_file_edit_route(method: &str, route: &str) -> bool {
    let Some(decoded) = decode_route_parts(route) else {
        return false;
    };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    match (method, parts.as_slice()) {
        ("POST", ["", "api", "projects", _, "repositories", repo_id, "changes"]) => {
            *repo_id != "import-upload"
        }
        ("POST", ["", "api", "workspaces", _, "quick-edit"]) => true,
        ("POST", ["", "api", "workspaces", _, "files"]) => true,
        _ => false,
    }
}

pub fn is_file_read_route(method: &str, route: &str) -> bool {
    if method != "GET" {
        return false;
    }
    let Some((path, query)) = split_route_for_file_query(route) else {
        return false;
    };
    let Some(decoded) = decode_route_parts(path) else {
        return false;
    };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    let matched = match parts.as_slice() {
        ["", "api", "projects", _, "repositories", repo_id, "file"] => *repo_id != "import-upload",
        ["", "api", "workspaces", _, "file"] => true,
        _ => false,
    };
    if !matched {
        return false;
    }
    query.is_none_or(|q| validate_file_route_query(q, false, false, true))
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
        ("POST", ["", "api", "auth", "pairing-codes"])
            | ("POST", ["", "api", "projects", _, "deployment-plans", _, "preflight"])
            | ("POST", ["", "api", "projects", _, "source-revisions", _, "deployment-requirements"])
            | ("POST", ["", "api", "workspaces", _, "editor"])
            | ("POST", ["", "api", "projects", _, "environments", _, "notification-channels", _, "test"])
    )
}

#[cfg(test)]
mod tests {
    use super::{
        deployed_app_route_allowed, is_file_download_route, is_file_edit_route, is_file_raw_route,
        is_file_read_route, is_file_upload_route, is_markdown_route, is_readonly_post,
        is_safe_cursor, is_safe_filter_token, is_safe_search_query, is_secret_route,
        route_allowed, route_allows_empty_body, route_requires_idempotency, secret_route_limits,
        API_SCHEMA,
    };
    use crate::routes_generated::GENERATED_ROUTE_COUNT;
    use std::time::Duration;

    #[test]
    fn generated_whitelist_matches_schema_revision_and_excludes_dedicated_channels() {
        assert_eq!(API_SCHEMA, "hub-api-r43");
        assert_eq!(GENERATED_ROUTE_COUNT, 229);

        // 专用认证、SSE、预览鉴权、探活与已部署应用代理通道均被普通白名单严格拦截
        for (method, route) in [
            ("GET", "/health/live"),
            ("GET", "/preview/start/env-1"),
            ("POST", "/api/preview-environments/env-1/access"),
            ("GET", "/api/projects/p1/events?stream_id=s1&after=0&permission_revision=1"),
            ("GET", "/api/tasks/t1/agent-sessions/s1/stream"),
            ("GET", "/api/tasks/t1/agent-sessions/s1/stream?after=0"),
            ("GET", "/api/tasks/t1/agent-runs/r1/stream?after=0"),
            ("GET", "/api/projects/p1/deployment-plans/pl1/application"),
            ("POST", "/api/projects/p1/deployment-plans/pl1/application/api/x"),
            ("POST", "/api/auth/login"),
            ("POST", "/api/auth/pairing/exchange"),
            ("POST", "/api/auth/password"),
            ("POST", "/api/auth/logout"),
        ] {
            assert!(!route_allowed(method, route), "专用通道不应进入普通白名单: {method} {route}");
        }

        // 配对码签发接口放行且不写入本地命令账本
        assert!(route_allowed("POST", "/api/auth/pairing-codes"));
        assert!(is_readonly_post("POST", "/api/auth/pairing-codes"));
    }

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
        for suffix in [
            "refresh", "rerun", "actions-1/dispatch", "actions-1/cancel",
            "%2e%2e/refresh", "a%2Fb/refresh", "dispatch?ref=main",
            "link/refresh", "dispatch/refresh",
        ] {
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
        // 新环境重启路由放行（含可选 incident_id 过滤），且静态段 quick-approve 不被动态段吞噬。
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
        for scope in [
            "Site/1/0", "-site/1/0", "site.js/1/0", "backend/0/0", "backend/121/0",
            "backend/15/-1", "backend/15/253402300800",
        ] {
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

        // 所有 secret 路由均由 secret 通道处理，不得进入普通白名单
        for route in [
            "/api/model-configs/secrets",
            "/api/model-configs/test",
            "/api/projects/p1/model-configs/secrets",
            "/api/projects/p1/model-configs/test",
            "/api/projects/p1/targets/ssh-probe",
            "/api/projects/p1/targets/bootstrap-ssh",
            "/api/projects/p1/targets/tgt-1/reconcile-executor",
            "/api/projects/p1/targets/t1/tunnel/reconnect",
            "/api/projects/p1/environments/b1/secrets",
            "/api/projects/p1/environments/b1/secrets/sv-1/revoke",
            "/api/projects/p1/environments/b1/config-files",
            "/api/projects/p1/environments/b1/notification-channels",
            "/api/projects/p1/git-credentials",
            "/api/projects/p1/git-credentials/cred-1/revoke",
            "/api/projects/p1/registry-credentials",
            "/api/projects/p1/registry-credentials/rc-1/revoke",
        ] {
            assert!(is_secret_route("POST", route), "应识别为 secret 路由: {route}");
            assert!(!route_allowed("POST", route), "secret 路由不应进入普通白名单: {route}");
        }

        assert_eq!(secret_route_limits("/api/projects/p1/targets/bootstrap-ssh"), (65536, Duration::from_secs(300)));
        assert_eq!(secret_route_limits("/api/projects/p1/targets/tgt-1/reconcile-executor"), (65536, Duration::from_secs(300)));
        assert_eq!(secret_route_limits("/api/projects/p1/targets/ssh-probe"), (65536, Duration::from_secs(60)));
        assert_eq!(secret_route_limits("/api/model-configs/secrets"), (16384, Duration::from_secs(20)));
        assert!(is_readonly_post("POST", "/api/projects/p1/deployment-plans/pl1/preflight"));
        assert!(is_readonly_post("POST", "/api/workspaces/ws-1/editor"));
        assert!(!is_readonly_post("POST", "/api/workspaces/ws-1/files"));
        assert!(!route_allowed("GET", "/api/projects/p1/environments/b1/prepare-deployment"));
        assert!(!route_allowed("POST", "/api/projects/p1/inbox"));
        assert!(!route_allowed("GET", "/api/projects/p1/environments/b1/config-preview?delivery_id=d1"));
        assert!(!route_allowed("GET", "/api/projects/p1/environments/b1/config-preview?release_id=.."));
        assert!(!route_allowed("GET", "/api/projects/p1/builds?limit=0"));
        assert!(!route_allowed("GET", "/api/projects/p1/builds?limit=101"));
        assert!(!route_allowed("GET", "/api/projects/p1/source-revisions?foo=bar"));
        assert!(is_markdown_route("GET", "/api/tasks/t1/verifications/rep-1/markdown"));
        assert!(!is_markdown_route("POST", "/api/tasks/t1/verifications/rep-1/markdown"));
        assert!(!route_allowed("GET", "/api/tasks/t1/verifications/../other/markdown"));
        assert!(!route_allowed("DELETE", "/api/tasks/t1"));
        assert!(!route_allowed("DELETE", "/api/projects/p1/registry-credentials/rc-1"));
        assert!(route_allowed("GET", "/api/projects?after=proj-050&limit=50"));
        assert!(route_allowed("GET", "/api/projects/p1/role-bindings?after=bind-050&limit=50"));
        assert!(route_allowed("PATCH", "/api/projects/p1"));
        assert!(!route_allowed("PATCH", "/api/projects"));
        assert!(route_allowed("PATCH", "/api/tasks/task-1"));
        assert!(route_requires_idempotency("PATCH", "/api/tasks/task-1"));
        assert!(!route_allows_empty_body("PATCH", "/api/tasks/task-1"));
        assert!(!is_readonly_post("PATCH", "/api/tasks/task-1"));
        assert!(!is_secret_route("PATCH", "/api/tasks/task-1"));
        assert!(!route_allowed("PATCH", "/api/tasks"));
        assert!(!route_allowed("PATCH", "/api/tasks/.."));
        assert!(!route_allowed("PATCH", "/api/tasks/task-1?title=x"));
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
    fn git_credentials_merge_queue_and_deployed_app_routes() {
        assert!(route_allowed("GET", "/api/projects/p1/tasks/t1/development-environments"));
        assert!(route_allowed("GET", "/api/projects/p1/tasks/t1/preview-environments"));

        for valid_mq in [
            "/api/projects/p1/merge-queue",
            "/api/projects/p1/merge-queue?limit=50",
            "/api/projects/p1/merge-queue?source_id=src-1&target_branch=main&state=awaiting_evidence&cursor=0&limit=50",
            "/api/projects/p1/merge-queue?state=all",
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

        assert!(is_readonly_post("POST", "/api/projects/p1/environments/b1/notification-channels/ch-1/test"));
        assert!(!is_readonly_post("POST", "/api/projects/p1/environments/b1/notification-channels/ch-1/delete"));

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

        for kind in [
            "build", "workspace", "development", "source", "deployment",
            "final_check", "release_check", "merge", "preview", "preview_stop", "storage", "runner_warmup",
            "source_push", "github_actions", "restart", "backup", "restore",
        ] {
            assert!(route_allowed("GET", &format!("{base}?kind={kind}")), "kind allowed: {kind}");
            assert!(route_allowed("GET", &format!("{base}?limit=50&kind={kind}")), "limit+kind allowed: {kind}");
        }
        for valid in [
            "/api/projects/p1/operations?limit=1",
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
            ("GET", "/api/projects/p1/operations?limit=10&limit=20"),
            ("GET", "/api/projects/p1/operations?after=bad.cursor"),
            ("GET", "/api/projects/p1/operations?kind=unknown"),
            ("GET", "/api/projects/p1/operations?foo=bar"),
            ("GET", "/api/projects/p1/operations/op-1?limit=10"),
            ("POST", "/api/projects/p1/operations"),
        ] {
            assert!(!route_allowed(method, route), "expected denied: {method} {route}");
        }
    }

    #[test]
    fn overview_paged_lists_and_retired_interface_proposals() {
        let max_cursor = "a".repeat(180);
        let too_long_cursor = "a".repeat(181);
        assert!(is_safe_cursor("Abc_09-xyZ"));
        assert!(is_safe_cursor(&max_cursor));
        assert!(!is_safe_cursor(""));
        assert!(!is_safe_cursor(&too_long_cursor));
        assert!(!is_safe_cursor("cur.1"));

        assert!(is_safe_filter_token("open", 32));
        assert!(is_safe_filter_token("in_progress_2", 32));
        assert!(!is_safe_filter_token("Open", 32));
        assert!(!is_safe_filter_token("in-progress", 32));

        let max_search = "a".repeat(80);
        let too_long_search = "a".repeat(81);
        assert!(is_safe_search_query("hello%20world", 80));
        assert!(is_safe_search_query("%E9%83%A8%E7%BD%B2%20v2", 80));
        assert!(is_safe_search_query(&max_search, 80));
        assert!(!is_safe_search_query("", 80));
        assert!(!is_safe_search_query(&too_long_search, 80));
        assert!(!is_safe_search_query("bad%0Aquery", 80));

        assert!(!route_allowed("GET", "/api/projects/p1/snapshot"));
        assert!(route_allowed("GET", "/api/projects/p1/overview"));
        assert!(!route_allowed("GET", "/api/projects/p1/overview?limit=10"));

        for route in [
            "/api/projects/p1/tasks",
            "/api/projects/p1/tasks?after=cur_1-A&limit=100&state=waiting_review&search=%E7%99%BB%E5%BD%95%20API",
            "/api/projects/p1/releases?limit=100&after=rel_Cursor-99",
            "/api/projects/p1/deployment-plans?limit=30&after=dp_1&binding_id=env-prod&status=ready_to_deploy",
            "/api/projects/p1/incidents?limit=25&after=inc_2&state=investigating&binding_id=env-prod",
            "/api/projects/p1/deliveries?limit=40&after=del_4&task_id=t1&release_id=r1&binding_id=b1&incident_id=i1",
        ] {
            assert!(route_allowed("GET", route), "应放行分页路由: GET {route}");
        }

        let tasks_too_long_after = format!("/api/projects/p1/tasks?after={too_long_cursor}");
        let tasks_too_long_search = format!("/api/projects/p1/tasks?search={too_long_search}");
        for route in [
            "/api/projects/p1/tasks?",
            "/api/projects/p1/tasks?limit=0",
            "/api/projects/p1/tasks?limit=101",
            "/api/projects/p1/tasks?limit=10&limit=20",
            "/api/projects/p1/tasks?state=BadState",
            "/api/projects/p1/tasks?search=abc%0Adef",
            tasks_too_long_after.as_str(),
            tasks_too_long_search.as_str(),
            "/api/projects/p1/deployment-plans?status=INVALID",
            "/api/projects/p1/incidents?state=Open",
            "/api/projects/p1/deliveries?task_id=..",
            "/api/tasks/t1/interface-proposals",
            "/api/tasks/t1/interface-proposals?state=open&limit=32",
            "/api/tasks/t1/interface-proposals?state=pending",
            "/api/tasks/t1/interface-proposals?limit=65",
        ] {
            assert!(!route_allowed("GET", route), "应拒绝非法或已下线分页路由: GET {route}");
        }
        assert!(!route_allowed("POST", "/api/tasks/t1/interface-proposals/prop-1/resolve"));
    }

    #[test]
    fn agent_session_routes_and_retired_task_routes() {
        // 会话时间线与工具完整 IO 读取接口走通用 HTTP 白名单
        for route in [
            "/api/tasks/t1/agent-sessions/s1/timeline",
            "/api/tasks/t1/agent-sessions/s1/timeline?after=0&limit=100",
            "/api/tasks/t1/agent-sessions/s1/timeline?after=9007199254740991&limit=256",
            "/api/tasks/task-1/agent-sessions/sess-1/timeline?tail=true&limit=50",
            "/api/tasks/task-1/agent-sessions/sess-1/timeline?tail=false&limit=50",
            "/api/tasks/task-1/agent-sessions/sess-1/timeline?before=50&limit=50",
            "/api/tasks/t1/agent-sessions/s1/tools/tc1",
        ] {
            assert!(route_allowed("GET", route), "应放行会话只读路由: GET {route}");
            assert!(!route_requires_idempotency("GET", route));
            assert!(route_allows_empty_body("GET", route));
        }

        // 会话消息与停止命令走通用白名单，且必须带非空 JSON 请求体和幂等键
        for (method, route) in [
            ("POST", "/api/tasks/t1/agent-sessions/s1/messages"),
            ("PATCH", "/api/tasks/t1/agent-sessions/s1/messages/m1"),
            ("DELETE", "/api/tasks/t1/agent-sessions/s1/messages/m1"),
            ("POST", "/api/tasks/t1/agent-sessions/s1/stop"),
            ("POST", "/api/tasks/t1/agent-sessions/s1/delete"),
        ] {
            assert!(route_allowed(method, route), "应放行会话写路由: {method} {route}");
            assert!(route_requires_idempotency(method, route), "会话写路由需带幂等键: {method} {route}");
            assert!(!route_allows_empty_body(method, route), "会话写路由必须拒绝空体: {method} {route}");
            assert!(!is_readonly_post(method, route));
            assert!(!is_secret_route(method, route));
        }

        // SSE 流走专用通道，非法查询、缺少消息 ID 与已下线旧接口均被通用白名单拒绝
        for (method, route) in [
            ("GET", "/api/tasks/t1/agent-sessions/s1/stream"),
            ("GET", "/api/tasks/t1/agent-sessions/s1/stream?after=0"),
            ("GET", "/api/tasks/t1/agent-runs/r1/stream?after=0"),
            ("GET", "/api/tasks/t1/agent-sessions/s1/timeline?limit=0"),
            ("GET", "/api/tasks/t1/agent-sessions/s1/timeline?limit=257"),
            ("GET", "/api/tasks/t1/agent-sessions/s1/timeline?"),
            ("GET", "/api/tasks/t1/agent-sessions/s1/timeline?after=-1"),
            ("GET", "/api/tasks/t1/agent-sessions/s1/timeline?after=9007199254740992"),
            ("GET", "/api/tasks/task-1/agent-sessions/sess-1/timeline?before=0"),
            ("GET", "/api/tasks/task-1/agent-sessions/sess-1/timeline?before=0&limit=50"),
            ("GET", "/api/tasks/task-1/agent-sessions/sess-1/timeline?before=-1"),
            ("GET", "/api/tasks/task-1/agent-sessions/sess-1/timeline?tail=maybe"),
            ("GET", "/api/tasks/task-1/agent-sessions/sess-1/timeline?tail=1"),
            ("GET", "/api/tasks/task-1/agent-sessions/sess-1/timeline?before=10&before=20"),
            ("GET", "/api/tasks/t1/agent-sessions/s1/timeline?foo=bar"),
            ("PATCH", "/api/tasks/t1/agent-sessions/s1/messages"),
            ("DELETE", "/api/tasks/t1/agent-sessions/s1/messages"),
            ("POST", "/api/tasks/t1/agent-sessions"),
            ("POST", "/api/tasks/t1/agent-sessions/s1/reply"),
            ("POST", "/api/tasks/t1/agent-sessions/s1/runs"),
            ("POST", "/api/tasks/t1/agent-runs"),
            ("POST", "/api/tasks/t1/agent-runs/r1/cancel"),
            ("GET", "/api/tasks/t1/work-plan"),
            ("POST", "/api/tasks/t1/work-plan"),
            ("POST", "/api/tasks/t1/work-plan/transfer"),
            ("POST", "/api/tasks/t1/work-plan/revise"),
            ("POST", "/api/tasks/t1/work-plan/expand"),
            ("POST", "/api/tasks/t1/work-plan/consolidate"),
            ("POST", "/api/tasks/t1/work-plan/compose"),
            ("GET", "/api/tasks/t1/interface-proposals"),
            ("GET", "/api/tasks/t1/interface-proposals?state=open&limit=32"),
            ("POST", "/api/tasks/t1/interface-proposals/prop-1/resolve"),
        ] {
            assert!(!route_allowed(method, route), "应拒绝专用通道、非法或已下线路由: {method} {route}");
        }
    }

    #[test]
    fn file_transfer_edit_and_read_routes_enforce_strict_matching_and_query_safety() {
        // 1. 流式上传路由
        for route in [
            "/api/projects/p1/repositories/repo-1/files/upload",
            "/api/projects/p1/repositories/import-upload",
            "/api/workspaces/ws-1/files/upload",
        ] {
            assert!(is_file_upload_route("POST", route), "应识别上传路由: {route}");
            assert!(!is_file_upload_route("GET", route), "上传路由仅允许 POST: {route}");
        }
        for denied in [
            "/api/projects/p1/repositories/import-upload/files/upload",
            "/api/projects/../repositories/r1/files/upload",
            "/api/projects/p1/repositories/%2e%2e/files/upload",
            "/api/projects/p1/repositories/r1/files/upload?foo=bar",
            "/api/workspaces/ws-1/files/upload#frag",
            "/api/workspaces/ws-1/files",
        ] {
            assert!(!is_file_upload_route("POST", denied), "应拦截非法上传路由: {denied}");
        }

        // 2. 流式下载与 raw 二进制预览路由
        for raw_route in [
            "/api/projects/p1/repositories/r1/raw?path=assets/logo.png",
            "/api/projects/p1/repositories/r1/raw?ref=main&path=docs%2F%E8%AF%B4%E6%98%8E.png&download=1",
            "/api/projects/p1/repositories/r1/raw?ref=release%2Fv1.0&path=src/icon%201.svg&download=true",
            "/api/workspaces/ws-1/raw?path=assets/banner.webp",
            "/api/workspaces/ws-1/raw?path=assets/banner.webp&download=0",
        ] {
            assert!(is_file_raw_route("GET", raw_route), "应放行 raw 路由: {raw_route}");
            assert!(is_file_download_route("GET", raw_route), "download 应包含 raw 路由: {raw_route}");
            assert!(!is_file_raw_route("POST", raw_route));
        }
        for archive_route in [
            "/api/projects/p1/repositories/r1/archive",
            "/api/projects/p1/repositories/r1/archive?ref=main&format=zip",
            "/api/projects/p1/repositories/r1/archive?ref=main&path=src/app&format=tar.gz&download=1",
            "/api/workspaces/ws-1/archive",
            "/api/workspaces/ws-1/archive?path=&format=zip",
        ] {
            assert!(is_file_download_route("GET", archive_route), "应放行 archive 下载路由: {archive_route}");
            assert!(!is_file_raw_route("GET", archive_route), "二进制预览严禁放行 archive 路由: {archive_route}");
        }
        for denied in [
            "/api/projects/p1/repositories/r1/raw?",
            "/api/projects/p1/repositories/r1/raw?path=",
            "/api/projects/p1/repositories/r1/raw?path=../etc/passwd",
            "/api/projects/p1/repositories/r1/raw?path=a/%2e%2e/b",
            "/api/projects/p1/repositories/r1/raw?path=/etc/passwd",
            "/api/projects/p1/repositories/r1/raw?path=C:/Windows/win.ini",
            "/api/projects/p1/repositories/r1/raw?path=a\\b",
            "/api/projects/p1/repositories/r1/raw?path=a%00b",
            "/api/projects/p1/repositories/r1/raw?ref=..",
            "/api/projects/p1/repositories/r1/raw?format=zip",
            "/api/projects/p1/repositories/r1/raw?foo=bar",
            "/api/projects/p1/repositories/r1/raw?path=a&path=b",
            "/api/projects/p1/repositories/r1/archive?format=exe",
            "/api/projects/p1/repositories/r1/archive?path=..",
            "/api/projects/p1/repositories/import-upload/raw?path=a.png",
            "/api/workspaces/%2e%2e/raw?path=a.png",
        ] {
            assert!(!is_file_download_route("GET", denied), "应拒绝非法下载路由: {denied}");
            assert!(!is_file_raw_route("GET", denied), "应拒绝非法 raw 路由: {denied}");
        }

        // 3. 大文本编辑路由
        for edit_route in [
            "/api/projects/p1/repositories/r1/changes",
            "/api/workspaces/ws-1/quick-edit",
            "/api/workspaces/ws-1/files",
        ] {
            assert!(is_file_edit_route("POST", edit_route), "应识别文件编辑路由: {edit_route}");
            assert!(!is_file_edit_route("GET", edit_route));
        }
        for denied in [
            "/api/projects/p1/repositories/import-upload/changes",
            "/api/projects/p1/repositories/r1/changes?branch=main",
            "/api/workspaces/../quick-edit",
            "/api/workspaces/ws-1/files/upload",
        ] {
            assert!(!is_file_edit_route("POST", denied), "应拒绝非法编辑路由: {denied}");
        }

        // 4. 大文本读取路由
        for read_route in [
            "/api/projects/p1/repositories/r1/file",
            "/api/projects/p1/repositories/r1/file?path=src/main.rs",
            "/api/projects/p1/repositories/r1/file?ref=main&path=src%2FApp.tsx&max_bytes=1048576",
            "/api/workspaces/ws-1/file?path=README.md",
        ] {
            assert!(is_file_read_route("GET", read_route), "应识别文件读取路由: {read_route}");
            assert!(!is_file_read_route("POST", read_route));
        }
        for denied in [
            "/api/projects/p1/repositories/r1/file?",
            "/api/projects/p1/repositories/r1/file?path=../secret.txt",
            "/api/projects/p1/repositories/r1/file?path=a/%2e%2e/b",
            "/api/projects/p1/repositories/r1/file?foo=bar",
            "/api/workspaces/ws-1/file?path=a&path=b",
            "/api/workspaces/ws-1/raw?path=a.png",
        ] {
            assert!(!is_file_read_route("GET", denied), "应拒绝非法读取路由: {denied}");
        }

        // 5. 生成白名单 route_allowed 必须支持多级相对路径与含斜杠分支名，同时拒绝路径穿越
        for allowed in [
            "/api/projects/p1/repositories/r1/tree",
            "/api/projects/p1/repositories/r1/tree?path=src%2Fcomponents&ref=feature%2Ffiles-ui",
            "/api/projects/p1/repositories/r1/file?path=src%2Fcomponents%2FApp.tsx&ref=refs%2Fheads%2Fmain&max_bytes=1048576",
            "/api/workspaces/ws-1/tree?path=src%2Flib",
            "/api/workspaces/ws-1/file?path=src%2Flib%2Fapp.ts",
        ] {
            assert!(route_allowed("GET", allowed), "生成白名单应放行多级路径读取路由: {allowed}");
        }
        for denied in [
            "/api/projects/p1/repositories/r1/file?path=..%2Fsecret.txt",
            "/api/workspaces/ws-1/tree?path=src%2F..%2F.env",
            "/api/workspaces/ws-1/file?path=%2Fetc%2Fpasswd",
        ] {
            assert!(!route_allowed("GET", denied), "生成白名单应拒绝非法相对路径: {denied}");
        }
    }
}
