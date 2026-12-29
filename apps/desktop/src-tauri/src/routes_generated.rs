//! 由 apps/desktop/scripts/generate-hub-contract.mjs 根据 packages/contracts/openapi/hub.json 自动生成，请勿手工修改。

use crate::security::{
    decode_route_parts, is_safe_branch_name, is_safe_config_id, is_safe_cursor,
    is_safe_filter_token, is_safe_relative_path, is_safe_search_query, is_safe_segment,
    is_safe_service_key,
};

pub const API_SCHEMA: &str = "hub-api-r43";

#[derive(Clone, Copy)]
enum SegmentRule {
    Literal(&'static str),
    SafeSegment { excluded: &'static [&'static str] },
    ServiceKey { excluded: &'static [&'static str] },
    ConfigId { excluded: &'static [&'static str] },
    IntRange { min: u64, max: u64 },
}

#[derive(Clone, Copy)]
enum QueryKind {
    Const(&'static str),
    Bool,
    Enum(&'static [&'static str]),
    IntRange { min: u64, max: u64 },
    Cursor,
    Search { max_chars: usize },
    BranchName { max_len: usize },
    RelativePath { max_chars: usize, allow_empty: bool },
    FilterToken { max_len: usize },
    SafeSegment { max_chars: usize },
    ServiceKey,
}

#[derive(Clone, Copy)]
struct QueryParamRule {
    name: &'static str,
    required: bool,
    multi: bool,
    kind: QueryKind,
}

#[derive(Clone, Copy)]
struct RouteRule {
    method: &'static str,
    segments: &'static [SegmentRule],
    query: &'static [QueryParamRule],
    max_query_len: usize,
    requires_idempotency: bool,
    allows_empty_body: bool,
}

const ROUTES: &[RouteRule] = &[
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("auth"), SegmentRule::Literal("me")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("auth"), SegmentRule::Literal("pairing-codes")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("development-environments"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("development-environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("dispose")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("development-environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("operations"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("development-environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("reset-data")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("development-environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("resume")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("development-environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("suspend")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("health"), SegmentRule::Literal("stack")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("human-tests"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("human-tests"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("activity")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("human-tests"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("cancel")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("human-tests"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("conclusion")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("human-tests"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("ready")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("human-tests"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("renew")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("human-tests"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("yield")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("merge-queue"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("merge-queue"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("advance")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("merge-queue"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("review")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("model-configs")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("model-configs")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("model-configs"), SegmentRule::ConfigId { excluded: &["default", "secrets", "test"] }, SegmentRule::Literal("delete")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("model-configs"), SegmentRule::Literal("default")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("operations"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("resource-reservations")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("operations"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("resource-reservations")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("preview-authorizations"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("preview-authorizations"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("revoke")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("preview-environments"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[QueryParamRule { name: "for_open", required: false, multi: false, kind: QueryKind::Bool }],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("preview-environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("access-request")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("preview-environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("stop")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects")],
        query: &[QueryParamRule { name: "after", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 100 } }],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "PATCH",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("automation-settings")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("automation-settings")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("builds")],
        query: &[QueryParamRule { name: "source_revision_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "task_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 100 } }],
        max_query_len: 640,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("builds")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("builds"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deliveries")],
        query: &[QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 100 } }, QueryParamRule { name: "after", required: false, multi: false, kind: QueryKind::Cursor }, QueryParamRule { name: "task_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "release_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "binding_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "incident_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }],
        max_query_len: 1024,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deliveries")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deliveries"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-analyses")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-analyses")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-analyses"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-analyses"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("adoptions")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-analyses"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("cancel")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-operations"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-operations"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("cancel")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-plans")],
        query: &[QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 100 } }, QueryParamRule { name: "after", required: false, multi: false, kind: QueryKind::Cursor }, QueryParamRule { name: "binding_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "status", required: false, multi: false, kind: QueryKind::FilterToken { max_len: 40 } }],
        max_query_len: 640,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-plans"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-plans"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("approvals")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-plans"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("closeout")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-plans"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("preflight")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-plans"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("readiness")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-plans"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("rework")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("emergency-maintenance")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("emergency-maintenance"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("emergency-maintenance"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("approvals")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environment-configurations"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("backups")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("backups")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("backups"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("approve")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("backups"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("delete")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("backups"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("restore")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("config-files")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("config-preview")],
        query: &[QueryParamRule { name: "release_id", required: true, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "delivery_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "config_revision_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }],
        max_query_len: 640,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("configurations")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-plans")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("evidence"), SegmentRule::ServiceKey { excluded: &[] }, SegmentRule::IntRange { min: 1, max: 120 }, SegmentRule::IntRange { min: 0, max: 253402300799 }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("notification-channels")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("notification-channels"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("delete")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("notification-channels"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("test")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("notification-policy")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("notification-policy")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("preauthorization")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("preauthorization")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("prepare-deployment")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("probes")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("probes")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("probes"), SegmentRule::SafeSegment { excluded: &["trials"] }, SegmentRule::Literal("delete")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("probes"), SegmentRule::Literal("trials")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("restarts")],
        query: &[QueryParamRule { name: "incident_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("restarts")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("restarts"), SegmentRule::SafeSegment { excluded: &["quick-approve"] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("restarts"), SegmentRule::SafeSegment { excluded: &["quick-approve"] }, SegmentRule::Literal("approve")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("restarts"), SegmentRule::Literal("quick-approve")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("restores")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("restores"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("approve")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("rollbacks")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("secrets")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("environments"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("services"), SegmentRule::ServiceKey { excluded: &[] }, SegmentRule::Literal("logs")],
        query: &[QueryParamRule { name: "tail", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 1000 } }, QueryParamRule { name: "follow", required: false, multi: false, kind: QueryKind::Const("false") }, QueryParamRule { name: "level", required: false, multi: false, kind: QueryKind::Enum(&["DEBUG", "INFO", "WARN", "ERROR", "FATAL", "OTHER"]) }, QueryParamRule { name: "stream", required: false, multi: false, kind: QueryKind::Enum(&["stdout", "stderr", "tty"]) }],
        max_query_len: 640,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("git-credentials")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("github-actions")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("github-actions"), SegmentRule::SafeSegment { excluded: &["dispatch", "link"] }, SegmentRule::Literal("refresh")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("github-actions"), SegmentRule::Literal("dispatch")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("github-actions"), SegmentRule::Literal("link")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("inbox")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents")],
        query: &[QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 100 } }, QueryParamRule { name: "after", required: false, multi: false, kind: QueryKind::Cursor }, QueryParamRule { name: "state", required: false, multi: false, kind: QueryKind::FilterToken { max_len: 32 } }, QueryParamRule { name: "binding_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }],
        max_query_len: 640,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("actions")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("budgets")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("budgets")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("budgets"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("decision")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("investigation")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("investigation")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("priority")],
        query: &[QueryParamRule { name: "task_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("priority")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repair")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repair")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repair-progress")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repair-source")],
        query: &[QueryParamRule { name: "services", required: false, multi: true, kind: QueryKind::ServiceKey }],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repair"), SegmentRule::Literal("quick-start")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repairs")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("incidents"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("responses")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("merge-queue")],
        query: &[QueryParamRule { name: "source_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "target_branch", required: false, multi: false, kind: QueryKind::BranchName { max_len: 200 } }, QueryParamRule { name: "state", required: false, multi: false, kind: QueryKind::Enum(&["queued", "preparing", "awaiting_evidence", "applying", "merged", "conflict", "withdrawn", "all"]) }, QueryParamRule { name: "cursor", required: false, multi: false, kind: QueryKind::IntRange { min: 0, max: 1000000 } }, QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 128 } }],
        max_query_len: 1024,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("model-configs")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("model-configs")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("model-configs"), SegmentRule::ConfigId { excluded: &["default", "secrets", "test"] }, SegmentRule::Literal("delete")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("model-configs"), SegmentRule::Literal("default")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("operations")],
        query: &[QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 100 } }, QueryParamRule { name: "after", required: false, multi: false, kind: QueryKind::Cursor }, QueryParamRule { name: "kind", required: false, multi: false, kind: QueryKind::Enum(&["build", "workspace", "development", "source", "deployment", "source_push", "github_actions", "restart", "backup", "restore", "final_check", "release_check", "merge", "preview", "preview_stop", "storage", "runner_warmup"]) }],
        max_query_len: 640,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("operations"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("overview")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("project-tasks")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("registry-credentials")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("release-validations")],
        query: &[QueryParamRule { name: "build_operation_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "source_revision_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 128 } }],
        max_query_len: 640,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("release-validations")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("release-validations"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("release-validations"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("revoke")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("releases")],
        query: &[QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 100 } }, QueryParamRule { name: "after", required: false, multi: false, kind: QueryKind::Cursor }],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("releases")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("releases"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("releases"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("revoke")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("releases"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("validity")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repositories")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repositories")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repositories"), SegmentRule::SafeSegment { excluded: &["import-upload"] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repositories"), SegmentRule::SafeSegment { excluded: &["import-upload"] }, SegmentRule::Literal("fetches")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repositories"), SegmentRule::SafeSegment { excluded: &["import-upload"] }, SegmentRule::Literal("operations"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repositories"), SegmentRule::SafeSegment { excluded: &["import-upload"] }, SegmentRule::Literal("push-config")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repositories"), SegmentRule::SafeSegment { excluded: &["import-upload"] }, SegmentRule::Literal("push-config")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repositories"), SegmentRule::SafeSegment { excluded: &["import-upload"] }, SegmentRule::Literal("pushes")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repositories"), SegmentRule::SafeSegment { excluded: &["import-upload"] }, SegmentRule::Literal("pushes")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repositories"), SegmentRule::SafeSegment { excluded: &["import-upload"] }, SegmentRule::Literal("changes")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repositories"), SegmentRule::SafeSegment { excluded: &["import-upload"] }, SegmentRule::Literal("file")],
        query: &[QueryParamRule { name: "path", required: true, multi: false, kind: QueryKind::RelativePath { max_chars: 1024, allow_empty: false } }, QueryParamRule { name: "ref", required: false, multi: false, kind: QueryKind::BranchName { max_len: 256 } }, QueryParamRule { name: "max_bytes", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 1048576 } }],
        max_query_len: 2048,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("repositories"), SegmentRule::SafeSegment { excluded: &["import-upload"] }, SegmentRule::Literal("tree")],
        query: &[QueryParamRule { name: "ref", required: false, multi: false, kind: QueryKind::BranchName { max_len: 256 } }, QueryParamRule { name: "path", required: false, multi: false, kind: QueryKind::RelativePath { max_chars: 1024, allow_empty: true } }],
        max_query_len: 2048,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("role-bindings")],
        query: &[QueryParamRule { name: "after", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 100 } }],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("role-bindings")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("role-bindings"), SegmentRule::Literal("revoke")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("source-acceptances")],
        query: &[QueryParamRule { name: "source_revision_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "build_operation_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 128 } }],
        max_query_len: 640,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("source-acceptances")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("source-acceptances"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("source-acceptances"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("revoke")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("source-revisions")],
        query: &[QueryParamRule { name: "repository_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("source-revisions"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("source-revisions"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("deployment-requirements")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("source-verifications")],
        query: &[QueryParamRule { name: "source_revision_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "delivery_id", required: false, multi: false, kind: QueryKind::SafeSegment { max_chars: 160 } }, QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 128 } }],
        max_query_len: 640,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("source-verifications")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("source-verifications"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("targets")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("targets"), SegmentRule::SafeSegment { excluded: &["bootstrap-ssh", "ssh-probe"] }, SegmentRule::Literal("tunnel")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("tasks")],
        query: &[QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 100 } }, QueryParamRule { name: "after", required: false, multi: false, kind: QueryKind::Cursor }, QueryParamRule { name: "state", required: false, multi: false, kind: QueryKind::FilterToken { max_len: 32 } }, QueryParamRule { name: "search", required: false, multi: false, kind: QueryKind::Search { max_chars: 80 } }],
        max_query_len: 1280,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("tasks")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("development-environments")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("preview-environments")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("verification-environments")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("verification-environments")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("projects"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("verification-impacts")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "PATCH",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("agent-diff"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("agent-runs"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("agent-sessions"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("delete")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("agent-sessions"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("messages")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "PATCH",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("agent-sessions"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("messages"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "DELETE",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("agent-sessions"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("messages"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("agent-sessions"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("stop")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("agent-sessions"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("timeline")],
        query: &[QueryParamRule { name: "after", required: false, multi: false, kind: QueryKind::IntRange { min: 0, max: 9007199254740991 } }, QueryParamRule { name: "before", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 9007199254740991 } }, QueryParamRule { name: "tail", required: false, multi: false, kind: QueryKind::Bool }, QueryParamRule { name: "limit", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 256 } }],
        max_query_len: 640,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("agent-sessions"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("tools"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("agent-summary")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("cancel")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("candidate-previews")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("candidates")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("candidates"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("checks"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("complete")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("completion-report")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("delete")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("development-previews")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("final-verifications")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("human-test-options")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("human-tests")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("human-tests")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("merge-queue")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("merge-queue")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("pause")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("reconcile")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("resource-reservations")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("resume")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("review-runs")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("rework")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("rework"), SegmentRule::Literal("receive")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("rework"), SegmentRule::Literal("resolve")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("start")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("verification-runs")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("verification-selection")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("verifications")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("verifications"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("verifications"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("markdown")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("work-items"), SegmentRule::Literal("accept")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("tasks"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("workspaces")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("candidates")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("candidates"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("development-environments")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("editor")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("file")],
        query: &[QueryParamRule { name: "path", required: true, multi: false, kind: QueryKind::RelativePath { max_chars: 1024, allow_empty: false } }, QueryParamRule { name: "max_bytes", required: false, multi: false, kind: QueryKind::IntRange { min: 1, max: 1048576 } }],
        max_query_len: 2048,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("files")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("handoffs")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("handoffs"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("handoffs"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("confirm-input")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("handoffs"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("diff")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("materialize")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: true,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("operations"), SegmentRule::SafeSegment { excluded: &[] }],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: true,
    },
    RouteRule {
        method: "POST",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("quick-edit")],
        query: &[],
        max_query_len: 384,
        requires_idempotency: false,
        allows_empty_body: false,
    },
    RouteRule {
        method: "GET",
        segments: &[SegmentRule::Literal(""), SegmentRule::Literal("api"), SegmentRule::Literal("workspaces"), SegmentRule::SafeSegment { excluded: &[] }, SegmentRule::Literal("tree")],
        query: &[QueryParamRule { name: "path", required: false, multi: false, kind: QueryKind::RelativePath { max_chars: 1024, allow_empty: true } }],
        max_query_len: 2048,
        requires_idempotency: false,
        allows_empty_body: true,
    },
];

fn match_segment(rule: SegmentRule, part: &str) -> bool {
    match rule {
        SegmentRule::Literal(expected) => part == expected,
        SegmentRule::SafeSegment { excluded } => {
            !excluded.contains(&part) && is_safe_segment(part)
        }
        SegmentRule::ServiceKey { excluded } => {
            !excluded.contains(&part) && is_safe_service_key(part)
        }
        SegmentRule::ConfigId { excluded } => {
            !excluded.contains(&part) && is_safe_config_id(part)
        }
        SegmentRule::IntRange { min, max } => {
            !part.is_empty()
                && part.bytes().all(|b| b.is_ascii_digit())
                && part.parse::<u64>().is_ok_and(|v| (min..=max).contains(&v))
        }
    }
}

fn match_query_value(kind: QueryKind, raw_value: &str) -> Result<Option<String>, ()> {
    match kind {
        QueryKind::Const(expected) => {
            if raw_value == expected { Ok(None) } else { Err(()) }
        }
        QueryKind::Bool => {
            if matches!(raw_value, "true" | "false") { Ok(None) } else { Err(()) }
        }
        QueryKind::Enum(allowed) => {
            if allowed.contains(&raw_value) { Ok(None) } else { Err(()) }
        }
        QueryKind::IntRange { min, max } => {
            if !raw_value.is_empty()
                && raw_value.bytes().all(|b| b.is_ascii_digit())
                && raw_value.parse::<u64>().is_ok_and(|v| (min..=max).contains(&v))
            {
                Ok(None)
            } else {
                Err(())
            }
        }
        QueryKind::Cursor => {
            if is_safe_cursor(raw_value) { Ok(None) } else { Err(()) }
        }
        QueryKind::Search { max_chars } => {
            if is_safe_search_query(raw_value, max_chars) { Ok(None) } else { Err(()) }
        }
        QueryKind::BranchName { max_len } => {
            let decoded = percent_encoding::percent_decode_str(raw_value).decode_utf8().map_err(|_| ())?;
            if is_safe_branch_name(&decoded, max_len) { Ok(None) } else { Err(()) }
        }
        QueryKind::RelativePath { max_chars, allow_empty } => {
            let decoded = percent_encoding::percent_decode_str(raw_value).decode_utf8().map_err(|_| ())?;
            if decoded.chars().count() <= max_chars && is_safe_relative_path(&decoded, allow_empty) {
                Ok(None)
            } else {
                Err(())
            }
        }
        QueryKind::FilterToken { max_len } => {
            if is_safe_filter_token(raw_value, max_len) { Ok(None) } else { Err(()) }
        }
        QueryKind::SafeSegment { max_chars } => {
            let decoded = percent_encoding::percent_decode_str(raw_value).decode_utf8().map_err(|_| ())?;
            if decoded.chars().count() <= max_chars && is_safe_segment(&decoded) {
                Ok(None)
            } else {
                Err(())
            }
        }
        QueryKind::ServiceKey => {
            let decoded = percent_encoding::percent_decode_str(raw_value).decode_utf8().map_err(|_| ())?;
            if is_safe_service_key(&decoded) {
                Ok(Some(decoded.into_owned()))
            } else {
                Err(())
            }
        }
    }
}

fn match_query(rule: &RouteRule, query: &str) -> bool {
    if rule.query.is_empty()
        || query.is_empty()
        || query.len() > rule.max_query_len
        || query.contains(['?', '#', '\\'])
    {
        return false;
    }
    let mut seen = vec![0usize; rule.query.len()];
    let mut multi_values: Vec<(usize, String)> = Vec::new();
    for pair in query.split('&') {
        let Some((key, raw_value)) = pair.split_once('=') else { return false; };
        let Some(index) = rule.query.iter().position(|item| item.name == key) else {
            return false;
        };
        let param = &rule.query[index];
        if !param.multi && seen[index] > 0 {
            return false;
        }
        if param.multi && seen[index] >= 16 {
            return false;
        }
        let Ok(normalized) = match_query_value(param.kind, raw_value) else {
            return false;
        };
        if param.multi {
            let dedup_val = normalized.unwrap_or_else(|| raw_value.to_owned());
            if multi_values.iter().any(|(idx, val)| *idx == index && val == &dedup_val) {
                return false;
            }
            multi_values.push((index, dedup_val));
        }
        seen[index] += 1;
    }
    for (index, param) in rule.query.iter().enumerate() {
        if param.required && seen[index] == 0 {
            return false;
        }
    }
    true
}

fn find_route(method: &str, path: &str) -> Option<&'static RouteRule> {
    let decoded = decode_route_parts(path)?;
    let parts: Vec<_> = decoded.iter().map(String::as_str).collect();
    ROUTES.iter().find(|rule| {
        rule.method == method
            && rule.segments.len() == parts.len()
            && rule.segments.iter().zip(parts.iter()).all(|(seg, part)| match_segment(*seg, part))
    })
}

pub fn route_allowed(method: &str, route: &str) -> bool {
    if route.len() > 1536 && route.contains('?') {
        return false;
    }
    match route.split_once('?') {
        Some((path, query)) => {
            let Some(rule) = find_route(method, path) else { return false; };
            match_query(rule, query)
        }
        None => find_route(method, route).is_some_and(|rule| rule.query.iter().all(|q| !q.required)),
    }
}

#[allow(dead_code)]
pub fn route_requires_idempotency(method: &str, route: &str) -> bool {
    let path = route.split('?').next().unwrap_or(route);
    find_route(method, path).is_some_and(|rule| rule.requires_idempotency)
}

#[allow(dead_code)]
pub fn route_allows_empty_body(method: &str, route: &str) -> bool {
    let path = route.split('?').next().unwrap_or(route);
    find_route(method, path).is_some_and(|rule| rule.allows_empty_body)
}

#[cfg(test)]
pub(crate) const GENERATED_ROUTE_COUNT: usize = ROUTES.len();
