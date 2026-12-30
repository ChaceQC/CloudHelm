import { existsSync, readFileSync, writeFileSync } from "node:fs";

const SNAPSHOT_URL = new URL("../../../packages/contracts/openapi/hub.json", import.meta.url);
const TS_OUTPUT_URL = new URL("../src/hub-contract.generated.ts", import.meta.url);
const RUST_OUTPUT_URL = new URL("../src-tauri/src/routes_generated.rs", import.meta.url);

const REF_PREFIX = "#/components/schemas/";

// 仅走专用通道（探活、预览、SSE、已部署应用代理）的完整路径或路径前缀。
const EXCLUDED_PATHS = new Set([
  "/health/live",
  "/api/projects/{project_id}/events",
  "/api/tasks/{task_id}/agent-sessions/{session_id}/stream",
  "/api/projects/{project_id}/deployment-plans/{plan_id}/application",
  "/api/projects/{project_id}/deployment-plans/{plan_id}/application/{proxy_path}",
]);

// 按「方法 + 路径」排除的专用通道路由（认证专用命令、预览鉴权入口、以及全部 Secret 路由）。
const EXCLUDED_OPERATIONS = new Set([
  "POST /api/preview-environments/{environment_id}/access",
  "POST /api/auth/login",
  "POST /api/auth/pairing/exchange",
  "POST /api/auth/refresh",
  "POST /api/auth/revoke",
  "POST /api/auth/password",
  "POST /api/auth/logout",
  // 以下与 security::is_secret_route 严格一致，严禁经普通命令账本通道提交。
  "POST /api/model-configs/secrets",
  "POST /api/model-configs/test",
  "POST /api/projects/{project_id}/model-configs/secrets",
  "POST /api/projects/{project_id}/model-configs/test",
  "POST /api/projects/{project_id}/targets/ssh-probe",
  "POST /api/projects/{project_id}/targets/bootstrap-ssh",
  "POST /api/projects/{project_id}/targets/{target_id}/reconcile-executor",
  "POST /api/projects/{project_id}/targets/{target_id}/tunnel/reconnect",
  "POST /api/projects/{project_id}/environments/{binding_id}/secrets",
  "POST /api/projects/{project_id}/environments/{binding_id}/secrets/{secret_version_id}/revoke",
  "POST /api/projects/{project_id}/environments/{binding_id}/config-files",
  "POST /api/projects/{project_id}/environments/{binding_id}/notification-channels",
  "POST /api/projects/{project_id}/git-credentials",
  "POST /api/projects/{project_id}/git-credentials/{credential_id}/revoke",
  "POST /api/projects/{project_id}/registry-credentials",
  "POST /api/projects/{project_id}/registry-credentials/{credential_id}/revoke",
  // 以下走原生流式文件传输与预览命令，不走 64 KiB JSON 命令账本（同时兼容 source_id/repository_id 参数命名）。
  "GET /api/projects/{project_id}/repositories/{source_id}/raw",
  "GET /api/projects/{project_id}/repositories/{source_id}/archive",
  "POST /api/projects/{project_id}/repositories/{source_id}/files/upload",
  "GET /api/projects/{project_id}/repositories/{repository_id}/raw",
  "GET /api/projects/{project_id}/repositories/{repository_id}/archive",
  "POST /api/projects/{project_id}/repositories/{repository_id}/files/upload",
  "POST /api/projects/{project_id}/repositories/import-upload",
  "GET /api/workspaces/{workspace_id}/raw",
  "GET /api/workspaces/{workspace_id}/archive",
  "POST /api/workspaces/{workspace_id}/files/upload",
]);

// 历史前端组件直接按端点角色使用的便捷别名（若已在 components.schemas 中定义则跳过）。
const ENDPOINT_RESPONSE_ALIASES = {
  AgentSummary: "/api/tasks/{task_id}/agent-summary",
  AgentRunDetail: "/api/tasks/{task_id}/agent-runs/{run_id}",
  ProjectActions: "/api/projects/{project_id}/github-actions",
  ProjectInbox: "/api/projects/{project_id}/inbox",
  ProjectOverview: "/api/projects/{project_id}/overview",
  TaskPage: "/api/projects/{project_id}/tasks",
  ReleasePage: "/api/projects/{project_id}/releases",
  DeploymentPlanPage: "/api/projects/{project_id}/deployment-plans",
  IncidentPage: "/api/projects/{project_id}/incidents",
  ProjectOperationListView: "/api/projects/{project_id}/operations",
  DeliveryPage: "/api/projects/{project_id}/deliveries",
  DeliveryProgress: "/api/projects/{project_id}/deliveries/{delivery_id}",
};

function uniqueStrings(items) {
  const seen = new Set();
  const out = [];
  for (const item of items) {
    if (!seen.has(item)) {
      seen.add(item);
      out.push(item);
    }
  }
  return out;
}

function renderTs(schema, indent = 0, allPropertiesPresent = false) {
  if (!schema || typeof schema !== "object") {
    return "unknown";
  }
  if (typeof schema.$ref === "string" && schema.$ref.startsWith(REF_PREFIX)) {
    return schema.$ref.slice(REF_PREFIX.length);
  }
  if (Array.isArray(schema.anyOf) && schema.anyOf.length > 0) {
    return uniqueStrings(schema.anyOf.map((branch) => renderTs(branch, indent, allPropertiesPresent))).join(" | ");
  }
  if (Array.isArray(schema.oneOf) && schema.oneOf.length > 0) {
    return uniqueStrings(schema.oneOf.map((branch) => renderTs(branch, indent, allPropertiesPresent))).join(" | ");
  }
  if (Array.isArray(schema.allOf) && schema.allOf.length > 0) {
    return uniqueStrings(schema.allOf.map((branch) => renderTs(branch, indent, allPropertiesPresent))).join(" & ");
  }
  if (Array.isArray(schema.enum) && schema.enum.length > 0) {
    return uniqueStrings(schema.enum.map((value) => JSON.stringify(value))).join(" | ");
  }
  if ("const" in schema) {
    return JSON.stringify(schema.const);
  }
  if (Array.isArray(schema.type)) {
    return uniqueStrings(schema.type.map((t) => renderTs({ ...schema, type: t }, indent, allPropertiesPresent))).join(" | ");
  }

  switch (schema.type) {
    case "object": {
      const hasProps = schema.properties && Object.keys(schema.properties).length > 0;
      const hasPatternProps = schema.patternProperties && Object.keys(schema.patternProperties).length > 0;
      if (!hasProps) {
        if (hasPatternProps) {
          const values = uniqueStrings(
            Object.values(schema.patternProperties).map((sub) => renderTs(sub, indent, allPropertiesPresent)),
          ).join(" | ");
          return `Record<string, ${values}>`;
        }
        if (schema.additionalProperties && typeof schema.additionalProperties === "object") {
          return `Record<string, ${renderTs(schema.additionalProperties, indent, allPropertiesPresent)}>`;
        }
        if (schema.additionalProperties === false) {
          return "Record<string, never>";
        }
        return "Record<string, unknown>";
      }

      const required = new Set(schema.required ?? []);
      const pad = "  ".repeat(indent + 1);
      const closingPad = "  ".repeat(indent);
      const fields = Object.entries(schema.properties).map(([name, fieldSchema]) => {
        const rendered = renderTs(fieldSchema, indent + 1, allPropertiesPresent);
        const optional = !allPropertiesPresent && !required.has(name) ? "?" : "";
        return `${pad}${JSON.stringify(name)}${optional}: ${rendered};`;
      });
      const objectLiteral = ["{", ...fields, `${closingPad}}`].join("\n");
      if (schema.additionalProperties && typeof schema.additionalProperties === "object") {
        return `(${objectLiteral} & Record<string, ${renderTs(schema.additionalProperties, indent, allPropertiesPresent)}>)`;
      }
      if (schema.additionalProperties === true) {
        return `(${objectLiteral} & Record<string, unknown>)`;
      }
      return objectLiteral;
    }
    case "array": {
      if (Array.isArray(schema.prefixItems) && schema.prefixItems.length > 0) {
        return `[${schema.prefixItems.map((item) => renderTs(item, indent, allPropertiesPresent)).join(", ")}]`;
      }
      return `Array<${renderTs(schema.items, indent, allPropertiesPresent)}>`;
    }
    case "integer":
    case "number":
      return "number";
    case "string":
    case "boolean":
    case "null":
      return schema.type;
    case undefined:
      return "unknown";
    default:
      throw new Error(`Unsupported Hub OpenAPI schema type: ${String(schema.type)}`);
  }
}

function collectReachableResponseSchemas(spec) {
  const schemas = spec.components?.schemas ?? {};
  const reachable = new Set();

  function visit(node) {
    if (!node || typeof node !== "object") return;
    if (typeof node.$ref === "string" && node.$ref.startsWith(REF_PREFIX)) {
      const name = node.$ref.slice(REF_PREFIX.length);
      if (!reachable.has(name)) {
        reachable.add(name);
        visit(schemas[name]);
      }
      return;
    }
    for (const value of Object.values(node)) {
      if (Array.isArray(value)) {
        for (const item of value) visit(item);
      } else if (value && typeof value === "object") {
        visit(value);
      }
    }
  }

  for (const ops of Object.values(spec.paths ?? {})) {
    for (const op of Object.values(ops ?? {})) {
      for (const [status, resp] of Object.entries(op?.responses ?? {})) {
        // 仅收集正常业务响应模型（ApiErrorResponse 使用 exclude_defaults=True，字段按可选处理）。
        if (status.startsWith("2")) {
          visit(resp?.content?.["application/json"]?.schema);
        }
      }
    }
  }
  // 显式保留 ApiErrorResponse 按 OpenAPI required 可选处理。
  reachable.delete("ApiErrorResponse");
  return reachable;
}

function generateTypeScriptContract(spec) {
  const revision = spec["x-cloudhelm-schema-revision"];
  if (typeof revision !== "string" || !revision) {
    throw new Error("Missing x-cloudhelm-schema-revision in packages/contracts/openapi/hub.json");
  }
  const schemas = spec.components?.schemas ?? {};
  const schemaNames = Object.keys(schemas).sort((a, b) => a.localeCompare(b));
  const responseSchemas = collectReachableResponseSchemas(spec);

  const definitions = [
    "// 由 apps/desktop/scripts/generate-hub-contract.mjs 根据 packages/contracts/openapi/hub.json 自动生成，请勿手工修改。",
    `export const HUB_API_SCHEMA_REVISION = ${JSON.stringify(revision)} as const;`,
  ];

  for (const name of schemaNames) {
    // Pydantic 响应模型默认输出所有声明字段（含带默认值的字段，可空用 `| null` 表示）；
    // 仅纯请求体模型与 ApiErrorResponse 允许省略非 required 字段。
    const allPropertiesPresent = responseSchemas.has(name);
    definitions.push(`export type ${name} = ${renderTs(schemas[name], 0, allPropertiesPresent)};`);
  }

  const schemaNameSet = new Set(schemaNames);
  const aliasLines = [];
  for (const [alias, path] of Object.entries(ENDPOINT_RESPONSE_ALIASES)) {
    if (schemaNameSet.has(alias)) continue;
    const responseSchema = spec.paths?.[path]?.get?.responses?.["200"]?.content?.["application/json"]?.schema;
    if (!responseSchema) {
      throw new Error(`Endpoint response schema not found for alias ${alias}: GET ${path}`);
    }
    aliasLines.push(`export type ${alias} = ${renderTs(responseSchema, 0, true)};`);
  }
  if (aliasLines.length > 0) {
    definitions.push("// 常用端点响应别名");
    definitions.push(...aliasLines);
  }

  return {
    content: definitions.join("\n\n") + "\n",
    schemaCount: schemaNames.length,
    aliasCount: aliasLines.length,
  };
}

function unwrapNullableSchema(schema) {
  if (!schema || typeof schema !== "object") return {};
  if (Array.isArray(schema.anyOf)) {
    const nonNull = schema.anyOf.filter((branch) => branch && branch.type !== "null");
    if (nonNull.length === 1) return unwrapNullableSchema(nonNull[0]);
  }
  if (Array.isArray(schema.oneOf)) {
    const nonNull = schema.oneOf.filter((branch) => branch && branch.type !== "null");
    if (nonNull.length === 1) return unwrapNullableSchema(nonNull[0]);
  }
  return schema;
}

function isExcludedRoute(method, path) {
  if (EXCLUDED_PATHS.has(path)) return true;
  if (path.startsWith("/preview/start/")) return true;
  if (EXCLUDED_OPERATIONS.has(`${method} ${path}`)) return true;
  return false;
}

function normalizePathPattern(path) {
  return path.split("/").map((seg) => (seg.startsWith("{") && seg.endsWith("}") ? "{}" : seg));
}

function collectStaticSiblings(allPaths) {
  // 对同一规范前缀，记录所有在其下一段位置出现过的静态字面量，防止动态段吞噬静态保留动作段（例如 restarts/quick-approve）。
  const map = new Map();
  for (const path of allPaths) {
    const norm = normalizePathPattern(path);
    const raw = path.split("/");
    for (let i = 1; i < raw.length; i += 1) {
      const seg = raw[i];
      if (seg.startsWith("{") && seg.endsWith("}")) continue;
      const prefixKey = norm.slice(0, i).join("/");
      if (!map.has(prefixKey)) map.set(prefixKey, new Set());
      map.get(prefixKey).add(seg);
    }
  }
  return map;
}

function rustStringLiteral(value) {
  return JSON.stringify(value);
}

function buildPathSegmentRule(rawSegment, prefixKey, pathParamMap, staticSiblingsMap) {
  if (!(rawSegment.startsWith("{") && rawSegment.endsWith("}"))) {
    return `SegmentRule::Literal(${rustStringLiteral(rawSegment)})`;
  }
  const paramName = rawSegment.slice(1, -1);
  const param = pathParamMap.get(paramName);
  const schema = unwrapNullableSchema(param?.schema);
  const excluded = Array.from(staticSiblingsMap.get(prefixKey) ?? []).sort((a, b) => a.localeCompare(b));
  const excludedSlice = excluded.length > 0
    ? `&[${excluded.map(rustStringLiteral).join(", ")}]`
    : "&[]";

  if (schema.type === "integer") {
    const min = typeof schema.minimum === "number"
      ? Math.max(0, schema.minimum)
      : typeof schema.exclusiveMinimum === "number"
        ? Math.max(0, schema.exclusiveMinimum + 1)
        : 0;
    const max = typeof schema.maximum === "number"
      ? schema.maximum
      : typeof schema.exclusiveMaximum === "number"
        ? schema.exclusiveMaximum - 1
        : 9007199254740991;
    return `SegmentRule::IntRange { min: ${min}, max: ${max} }`;
  }
  if (schema.pattern === "^[a-z0-9][a-z0-9_-]{0,62}$") {
    return `SegmentRule::ServiceKey { excluded: ${excludedSlice} }`;
  }
  if (schema.pattern === "^[a-z0-9][a-z0-9._-]{0,79}$") {
    return `SegmentRule::ConfigId { excluded: ${excludedSlice} }`;
  }
  return `SegmentRule::SafeSegment { excluded: ${excludedSlice} }`;
}

function buildQueryParamRule(path, param) {
  const name = param.name;
  const required = Boolean(param.required);
  const schema = unwrapNullableSchema(param.schema);

  // service_logs 普通 GET 接口仅允许 follow=false；follow=true 必须走 hub_subscribe_service_logs 专用通道。
  if (
    path === "/api/projects/{project_id}/environments/{binding_id}/services/{service}/logs"
    && name === "follow"
  ) {
    return {
      name,
      required,
      multi: false,
      kind: `QueryKind::Const("false")`,
    };
  }

  if (schema.type === "array") {
    const itemKind = name === "services" ? "QueryKind::ServiceKey" : "QueryKind::SafeSegment { max_chars: 160 }";
    return {
      name,
      required,
      multi: true,
      kind: itemKind,
    };
  }

  if ("const" in schema) {
    return {
      name,
      required,
      multi: false,
      kind: `QueryKind::Const(${rustStringLiteral(String(schema.const))})`,
    };
  }

  if (Array.isArray(schema.enum) && schema.enum.length > 0) {
    const values = schema.enum.map((v) => rustStringLiteral(String(v))).join(", ");
    return {
      name,
      required,
      multi: false,
      kind: `QueryKind::Enum(&[${values}])`,
    };
  }

  if (schema.type === "boolean") {
    return {
      name,
      required,
      multi: false,
      kind: "QueryKind::Bool",
    };
  }

  if (schema.type === "integer") {
    const min = typeof schema.minimum === "number"
      ? Math.max(0, schema.minimum)
      : typeof schema.exclusiveMinimum === "number"
        ? Math.max(0, schema.exclusiveMinimum + 1)
        : 0;
    const max = typeof schema.maximum === "number"
      ? schema.maximum
      : typeof schema.exclusiveMaximum === "number"
        ? schema.exclusiveMaximum - 1
        : 1_000_000;
    return {
      name,
      required,
      multi: false,
      kind: `QueryKind::IntRange { min: ${min}, max: ${max} }`,
    };
  }

  if (schema.type === "string") {
    if (schema.pattern === "^[A-Za-z0-9_-]{1,180}$") {
      return {
        name,
        required,
        multi: false,
        kind: "QueryKind::Cursor",
      };
    }
    if (name === "search") {
      const maxChars = typeof schema.maxLength === "number" ? schema.maxLength : 80;
      return {
        name,
        required,
        multi: false,
        kind: `QueryKind::Search { max_chars: ${maxChars} }`,
      };
    }
    if (name === "target_branch" || name === "ref") {
      const maxLen = typeof schema.maxLength === "number" ? schema.maxLength : 200;
      return {
        name,
        required,
        multi: false,
        kind: `QueryKind::BranchName { max_len: ${maxLen} }`,
      };
    }
    if (name === "path") {
      const maxChars = typeof schema.maxLength === "number" ? schema.maxLength : 1024;
      return {
        name,
        required,
        multi: false,
        kind: `QueryKind::RelativePath { max_chars: ${maxChars}, allow_empty: ${!required} }`,
      };
    }
    if (name === "state" || name === "status") {
      const maxLen = typeof schema.maxLength === "number" ? schema.maxLength : 32;
      return {
        name,
        required,
        multi: false,
        kind: `QueryKind::FilterToken { max_len: ${maxLen} }`,
      };
    }
    const maxChars = typeof schema.maxLength === "number" ? schema.maxLength : 160;
    return {
      name,
      required,
      multi: false,
      kind: `QueryKind::SafeSegment { max_chars: ${maxChars} }`,
    };
  }

  throw new Error(`Unsupported query parameter schema on ${path} (${name}): ${JSON.stringify(param.schema)}`);
}

function generateRustRoutes(spec) {
  const revision = spec["x-cloudhelm-schema-revision"];
  const allPaths = Object.keys(spec.paths ?? {}).sort((a, b) => a.localeCompare(b));
  const staticSiblingsMap = collectStaticSiblings(allPaths);

  const methodOrder = ["GET", "POST", "PATCH", "DELETE", "PUT", "HEAD", "OPTIONS"];
  const routeEntries = [];

  for (const path of allPaths) {
    const ops = spec.paths[path] ?? {};
    const methods = Object.keys(ops)
      .map((m) => m.toUpperCase())
      .sort((a, b) => methodOrder.indexOf(a) - methodOrder.indexOf(b));

    for (const method of methods) {
      if (isExcludedRoute(method, path)) continue;
      if (!["GET", "POST", "PATCH", "DELETE"].includes(method)) continue;

      const op = ops[method.toLowerCase()];
      const params = Array.isArray(op?.parameters) ? op.parameters : [];
      const pathParamMap = new Map(
        params.filter((p) => p.in === "path").map((p) => [p.name, p]),
      );
      const queryParams = params.filter((p) => p.in === "query");
      const requiresIdempotency = params.some(
        (p) => p.in === "header" && String(p.name).toLowerCase() === "idempotency-key" && Boolean(p.required),
      );
      const requiresRequestBody = Boolean(op?.requestBody?.required);

      const rawSegments = path.split("/");
      const normSegments = normalizePathPattern(path);
      const segmentRules = rawSegments.map((seg, idx) => {
        if (idx === 0) return 'SegmentRule::Literal("")';
        const prefixKey = normSegments.slice(0, idx).join("/");
        return buildPathSegmentRule(seg, prefixKey, pathParamMap, staticSiblingsMap);
      });

      const queryRules = queryParams.map((qp) => buildQueryParamRule(path, qp));

      const maxQueryLen = queryRules.some((r) => r.kind.startsWith("QueryKind::RelativePath"))
        ? 2048
        : queryRules.some((r) => r.kind.startsWith("QueryKind::Search"))
          ? 1280
          : queryRules.length >= 5
            ? 1024
            : queryRules.length >= 3
              ? 640
              : 384;

      routeEntries.push({
        method,
        path,
        segmentRules,
        queryRules,
        maxQueryLen,
        requiresIdempotency,
        requiresRequestBody,
      });
    }
  }

  const routeRustItems = routeEntries.map((entry) => {
    const segs = entry.segmentRules.join(", ");
    const queries = entry.queryRules.length === 0
      ? "&[]"
      : `&[${entry.queryRules
          .map(
            (q) =>
              `QueryParamRule { name: ${rustStringLiteral(q.name)}, required: ${q.required}, multi: ${q.multi}, kind: ${q.kind} }`,
          )
          .join(", ")}]`;
    return [
      "    RouteRule {",
      `        method: ${rustStringLiteral(entry.method)},`,
      `        segments: &[${segs}],`,
      `        query: ${queries},`,
      `        max_query_len: ${entry.maxQueryLen},`,
      `        requires_idempotency: ${entry.requiresIdempotency},`,
      `        allows_empty_body: ${!entry.requiresRequestBody},`,
      "    },",
    ].join("\n");
  });

  const rustSource = `//! 由 apps/desktop/scripts/generate-hub-contract.mjs 根据 packages/contracts/openapi/hub.json 自动生成，请勿手工修改。

use crate::security::{
    decode_route_parts, is_safe_branch_name, is_safe_config_id, is_safe_cursor,
    is_safe_filter_token, is_safe_relative_path, is_safe_search_query, is_safe_segment,
    is_safe_service_key,
};

pub const API_SCHEMA: &str = ${rustStringLiteral(revision)};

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
${routeRustItems.join("\n")}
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
        || query.contains(['?', '#', '\\\\'])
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
`;

  return {
    content: rustSource,
    routeCount: routeEntries.length,
  };
}

function checkOrWrite(url, expected, label, checkMode) {
  if (checkMode) {
    if (!existsSync(url)) {
      throw new Error(`Missing generated contract file: ${label}`);
    }
    const actual = readFileSync(url, "utf8").replaceAll("\r\n", "\n");
    if (actual !== expected) {
      throw new Error(`Generated contract file is out of date: ${label}`);
    }
  } else {
    writeFileSync(url, expected, "utf8");
  }
}

const spec = JSON.parse(readFileSync(SNAPSHOT_URL, "utf8"));
const checkMode = process.argv.includes("--check");

const ts = generateTypeScriptContract(spec);
const rust = generateRustRoutes(spec);

checkOrWrite(TS_OUTPUT_URL, ts.content, "apps/desktop/src/hub-contract.generated.ts", checkMode);
checkOrWrite(RUST_OUTPUT_URL, rust.content, "apps/desktop/src-tauri/src/routes_generated.rs", checkMode);

if (checkMode) {
  console.log(
    `OK: hub contract in sync (${spec["x-cloudhelm-schema-revision"]}, ${ts.schemaCount} TS schemas + ${ts.aliasCount} aliases, ${rust.routeCount} Rust routes)`,
  );
} else {
  console.log(
    `Generated hub contract (${spec["x-cloudhelm-schema-revision"]}, ${ts.schemaCount} TS schemas + ${ts.aliasCount} aliases, ${rust.routeCount} Rust routes)`,
  );
}
