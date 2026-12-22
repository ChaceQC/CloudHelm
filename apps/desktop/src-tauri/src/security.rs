use reqwest::Url;
use std::time::Duration;
use tauri::WebviewWindow;

pub const API_SCHEMA: &str = "p1-hub-api-r27";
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

fn decode_route_parts(route: &str) -> Option<Vec<String>> {
    if route.len() > 4096 || route.contains(['?', '#', '\\']) { return None; }
    let decoded: Result<Vec<_>, _> = route.split('/').map(|part|
        percent_encoding::percent_decode_str(part).decode_utf8().map(|v| v.into_owned())).collect();
    let decoded = decoded.ok()?;
    if decoded.iter().skip(1).any(|p| !is_safe_segment(p)) { return None; }
    Some(decoded)
}

fn projects_page_route_allowed(route: &str) -> bool {
    let Some(query) = route.strip_prefix("/api/projects?") else { return false; };
    if route.len() > 512 || query.is_empty() || query.contains(['?', '#', '\\']) { return false; }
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
        _ => (16384, Duration::from_secs(20)),
    }
}

pub fn is_readonly_post(method: &str, route: &str) -> bool {
    let Some(decoded) = decode_route_parts(route) else { return false; };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    matches!(
        (method, parts.as_slice()),
        ("POST", ["", "api", "projects", _, "deployment-plans", _, "preflight"])
            | ("POST", ["", "api", "projects", _, "source-imports", _, "deployment-requirements"])
            | ("POST", ["", "api", "workspaces", _, "editor"])
    )
}

pub fn route_allowed(method: &str, route: &str) -> bool {
    if method == "GET" && route.starts_with("/api/projects?") {
        return projects_page_route_allowed(route);
    }
    let Some(decoded) = decode_route_parts(route) else { return false; };
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    match (method, parts.as_slice()) {
        ("GET", ["", "api", "auth", "me"] | ["", "api", "health", "stack"]
            | ["", "api", "projects"] | ["", "api", "model-configs"]) => true,
        ("GET", ["", "api", "projects", _]) => true,
        ("GET", ["", "api", "projects", _, kind]) => matches!(*kind,
            "snapshot" | "inbox" | "automation-settings" | "merge-queue" | "github-actions" | "model-configs"
            | "role-bindings" | "source-imports" | "targets" | "releases" | "environments"
            | "deployment-plans" | "deployment-analyses" | "verification-environments" | "emergency-maintenance" | "incidents"),
        ("GET", ["", "api", "tasks", _]) => true,
        ("GET", ["", "api", "tasks", _, kind]) => matches!(*kind,
            "agent-summary" | "rework" | "human-tests" | "human-test-options"
            | "completion-report" | "verifications" | "merge-queue" | "resource-reservations"),
        ("GET", ["", "api", "tasks", _, kind, _]) => matches!(*kind,
            "agent-runs" | "agent-diff" | "builds" | "verifications" | "candidates" | "checks"),
        ("GET", ["", "api", "tasks", _, "verifications", _, "markdown"]) => true,
        ("GET", ["", "api", kind, _]) => matches!(*kind,
            "human-tests" | "preview-environments" | "merge-queue" | "workspaces" | "development-environments"),
        ("GET", ["", "api", "projects", _, kind, _]) => matches!(*kind,
            "deployment-plans" | "deployment-operations" | "releases" | "environments" | "environment-configurations" | "source-imports"
            | "incidents" | "deployment-analyses"),
        ("GET", ["", "api", "projects", _, "deployment-plans", _, "readiness"]
            | ["", "api", "projects", _, "environments", _, "probes" | "notification-policy"]
            | ["", "api", "projects", _, "targets", _, "tunnel"]) => true,
        ("GET", ["", "api", "projects", _, "environments", _, "evidence", service, minutes, end]) =>
            service.len() <= 63 && !service.starts_with(['_', '-'])
            && service.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-'))
            && matches!(minutes.parse::<u8>(), Ok(1..=120))
            && matches!(end.parse::<u64>(), Ok(0..=253_402_300_799)),
        ("GET", ["", "api", "projects", _, "incidents", _, kind]) => matches!(*kind,
            "investigation" | "restarts" | "repair-source" | "repair" | "repair-progress" | "priority" | "budgets"),
        ("GET", ["", "api", "projects", _, "incidents", _, "restarts", op]) => *op != "quick-approve",
        ("GET", ["", "api", "workspaces", _, "operations" | "handoffs" | "candidates", _]) => true,
        ("GET", ["", "api", "workspaces", _, "handoffs", _, "diff"]) => true,
        ("GET", ["", "api", "development-environments", _, "operations", _]) => true,
        ("POST", ["", "api", "projects"] | ["", "api", "model-configs"] | ["", "api", "model-configs", "default"]) => true,
        ("POST", ["", "api", "model-configs", _, "delete"]) => true,
        ("POST", ["", "api", "projects", _, kind]) => matches!(*kind,
            "tasks" | "reference-tasks" | "project-tasks" | "deployment-analyses" | "automation-settings" | "releases" | "environments"
            | "model-configs" | "role-bindings" | "source-imports" | "git-source-imports"
            | "verification-environments"),
        ("POST", ["", "api", "projects", _, "role-bindings", "revoke"]) => true,
        ("POST", ["", "api", "projects", _, "deployment-analyses", _, "adoptions"]) => true,
        ("POST", ["", "api", "projects", _, "source-imports", _, "deployment-requirements"]) => true,
        ("POST", ["", "api", "projects", _, "github-actions", "link" | "dispatch"]
            | ["", "api", "projects", _, "github-actions", _, "refresh"]) => true,
        ("POST", ["", "api", "projects", _, "model-configs", "default"]) => true,
        ("POST", ["", "api", "projects", _, "model-configs", _, "delete"]) => true,
        ("POST", ["", "api", "tasks", _, action]) => matches!(*action,
            "start" | "pause" | "resume" | "cancel" | "reconcile" | "complete" | "delete"
            | "work-plan" | "agent-runs" | "review-runs" | "verification-runs"
            | "human-tests" | "merge-queue" | "verification-selection"
            | "candidates" | "builds" | "final-verifications" | "release-validations"),
        ("POST", ["", "api", "tasks", _, "agent-runs", _, "cancel"]) => true,
        ("POST", ["", "api", "tasks", _, "agent-sessions", _, "delete"]) => true,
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
        ("POST", ["", "api", "human-tests", _, action]) => matches!(*action,
            "ready" | "conclusion" | "activity" | "renew" | "yield" | "cancel"),
        ("POST", ["", "api", "projects", _, "deployment-plans", _, action]) =>
            matches!(*action, "approvals" | "preflight" | "closeout"),
        ("POST", ["", "api", "projects", _, "deployment-operations", _, "cancel"]) => true,
        ("POST", ["", "api", "projects", _, "incidents", _, action]) => matches!(*action,
            "actions" | "investigation" | "restarts" | "repair" | "priority" | "budgets"),
        ("POST", ["", "api", "projects", _, "incidents", _, "restarts", _, "approve"]
            | ["", "api", "projects", _, "incidents", _, "restarts", "quick-approve"]
            | ["", "api", "projects", _, "incidents", _, "repair", "quick-start"]
            | ["", "api", "projects", _, "incidents", _, "budgets", _, "decision"]) => true,
        ("POST", ["", "api", "projects", _, "emergency-maintenance", _, "approvals"]) => true,
        ("POST", ["", "api", "projects", _, "environments", _, action]) =>
            matches!(*action, "configurations" | "deployment-plans" | "prepare-deployment" | "probes" | "notification-policy"),
        ("POST", ["", "api", "projects", _, "environments", _, "probes", "trials"]) => true,
        _ => false,
    }
}

#[cfg(test)]
mod tests {
    use super::{is_markdown_route, is_readonly_post, is_secret_route, route_allowed, secret_route_limits};
    use std::time::Duration;

    #[test]
    fn deployment_requirements_only_allow_readonly_post() {
        let route = "/api/projects/p1/source-imports/s1/deployment-requirements";
        assert!(route_allowed("POST", route));
        assert!(is_readonly_post("POST", route));
        assert!(!route_allowed("GET", route));
        assert!(!route_allowed("POST", &format!("{route}/apply")));
        assert!(!is_readonly_post("POST", "/api/projects/p1/source-imports"));
    }

    #[test]
    fn deployment_analysis_commands_and_queries() {
        let analyses = "/api/projects/p1/deployment-analyses";
        let detail = "/api/projects/p1/deployment-analyses/a1";
        let adopt = "/api/projects/p1/deployment-analyses/a1/adoptions";
        assert!(route_allowed("GET", analyses) && route_allowed("GET", detail));
        for route in [analyses, adopt, "/api/projects/p1/project-tasks"] {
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
        for suffix in ["investigation", "restarts", "repair", "priority", "budgets"] {
            let route = format!("/api/projects/p1/incidents/i1/{suffix}");
            assert!(route_allowed("GET", &route));
            assert!(route_allowed("POST", &route));
            assert!(!is_readonly_post("POST", &route));
        }
        for suffix in ["repair-source", "repair-progress", "restarts/r1"] {
            let route = format!("/api/projects/p1/incidents/i1/{suffix}");
            assert!(route_allowed("GET", &route));
            assert!(!route_allowed("POST", &route));
        }
        for suffix in ["restarts/r1/approve", "restarts/quick-approve", "repair/quick-start", "budgets/b1/decision"] {
            let route = format!("/api/projects/p1/incidents/i1/{suffix}");
            assert!(route_allowed("POST", &route));
            assert!(!is_readonly_post("POST", &route));
            assert!(!route_allowed("GET", &route));
        }
        assert!(!route_allowed("POST", "/api/projects/p1/incidents/i1/restarts/r1/execute"));
        assert!(!route_allowed("POST", "/api/projects/p1/incidents/i1/budgets/b1/approve"));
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
    fn allows_p3_routes_and_rejects_traversal_or_unknown() {
        for (method, route) in [
            ("GET", "/api/health/stack"),
            ("POST", "/api/projects"),
            ("GET", "/api/projects/p1/automation-settings"),
            ("POST", "/api/projects/p1/automation-settings"),
            ("GET", "/api/projects/p1/inbox"),
            ("GET", "/api/projects/p1/role-bindings"),
            ("POST", "/api/projects/p1/role-bindings"),
            ("POST", "/api/projects/p1/role-bindings/revoke"),
            ("GET", "/api/projects/p1/source-imports"),
            ("POST", "/api/projects/p1/source-imports"),
            ("POST", "/api/projects/p1/git-source-imports"),
            ("GET", "/api/projects/p1/targets"),
            ("GET", "/api/projects/p1/releases"),
            ("GET", "/api/projects/p1/environments"),
            ("GET", "/api/projects/p1/environments/b1"),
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
            ("POST", "/api/tasks/t1/release-validations"),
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
        assert!(!route_allowed("GET", "/api/projects?"));
        assert!(!route_allowed("GET", "/api/projects?limit=0"));
        assert!(!route_allowed("GET", "/api/projects?limit=101"));
        assert!(!route_allowed("GET", "/api/projects?after=p1&after=p2"));
        assert!(!route_allowed("GET", "/api/projects?after=..&limit=10"));
        assert!(!route_allowed("GET", "/api/projects?foo=bar"));
        assert!(!route_allowed("GET", "/api/tasks/t1?after=x"));
    }
}
