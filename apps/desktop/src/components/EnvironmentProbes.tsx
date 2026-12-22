import { useEffect, useState, type FormEvent } from "react";
import { codeOf, sessionChanged } from "../api";
import type { ProbeCoverage } from "../types";
import type { Hub } from "../useHub";
import { DriftSummary, type DriftRecord } from "./DriftSummary";
import { IconChevronDown } from "./Icons";
import { NotificationPolicy, type NotificationOverview } from "./NotificationPolicy";
import { ActionButton, ErrorNotice, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

type ProbeSettings = {
  source: "internal_http" | "external_http";
  check: "note_id" | "search_ids" | "health" | "ready" | "site";
  note_id: number | null;
  expected_ids: [number, number] | null;
  interval_seconds: number;
  timeout_seconds: number;
  failure_threshold: number;
  recovery_seconds: number;
};

interface ProbeResult {
  status_code: number | null;
  duration_ms: number;
  passed: boolean;
  reason: "ok" | "http_status" | "assertion_failed" | "timeout" | "unreachable" | "too_large" | "invalid_response";
}

export interface ProbeEntry {
  source: ProbeSettings["source"];
  site: boolean;
  available: boolean;
  coverage: ProbeCoverage;
  policy: { policy_id: string; revision: number; settings: ProbeSettings; created_at: string } | null;
  trial: {
    trial_id: string; settings: ProbeSettings; created_at: string; result: ProbeResult | null; expired: boolean;
  } | null;
  latest: {
    policy_id: string; sequence: number; observed_at: string; received_at: string; result: ProbeResult;
  } | null;
  last_success_at: string | null;
}

interface Probes { can_manage: boolean; entries: ProbeEntry[]; drift: DriftRecord | null }

const checks = {
  site: "按当前计划检查首页、入口脚本和帮助页",
  note_id: "GET /api/notes/{id} · 返回的便签 ID 与请求一致",
  search_ids: "GET /api/notes?q=周报 · 仅返回两条指定便签，按 ID 升序排列",
  health: "GET /health · status 为 ok",
  ready: "GET /ready · status 为 ready",
};
const reasons = {
  ok: "检查通过", http_status: "HTTP 状态异常", assertion_failed: "返回内容与预期不符",
  timeout: "请求超时", unreachable: "连接失败", too_large: "响应过大", invalid_response: "响应格式错误",
};

export function resultText(result: ProbeResult) {
  const status = result.status_code === null ? "" : `HTTP ${result.status_code} · `;
  return `${status}${result.duration_ms} ms · ${reasons[result.reason]}`;
}

export function settingsText(settings: ProbeSettings) {
  if (settings.expected_ids) return `${checks.search_ids}（${settings.expected_ids.join("、")}）`;
  return checks[settings.check].replace("{id}", String(settings.note_id));
}

function ProbeEditor({ hub, route, entry }: { hub: Hub; route: string; entry: ProbeEntry }) {
  const initial = entry.policy?.settings ?? entry.trial?.settings;
  const [check, setCheck] = useState<ProbeSettings["check"]>(entry.site ? "site" : initial?.check ?? "note_id");
  const [minutes, setMinutes] = useState(String((initial?.interval_seconds ?? 60) / 60));
  const [error, setError] = useState("");

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const save = (event.nativeEvent as SubmitEvent).submitter?.getAttribute("value") === "save";
    const form = new FormData(event.currentTarget);
    const settings: ProbeSettings = {
      source: entry.source, check,
      note_id: check === "note_id" ? Number(form.get("note")) : null,
      expected_ids: check === "search_ids" ? [Number(form.get("firstId")), Number(form.get("secondId"))] : null,
      interval_seconds: Number(minutes) * 60,
      timeout_seconds: Number(form.get("timeout")),
      failure_threshold: Number(form.get("threshold")),
      recovery_seconds: Number(form.get("recovery")) * 60,
    };
    if (settings.expected_ids && settings.expected_ids[0] >= settings.expected_ids[1]) {
      setError("第二条便签的 ID 必须大于第一条。");
      return;
    }
    setError("");
    const outcome = await hub.command(save ? route : `${route}/trials`, settings);
    if (!outcome.ok && outcome.error) setError(outcome.error);
  };

  return (
    <details className="ch-disclosure">
      <summary>{entry.policy ? "调整探测策略" : "配置探测策略"}<IconChevronDown size={14} /></summary>
      <form className="ch-disclosure-body ch-form-stack" onSubmit={submit}>
        <label className="ch-field">
          <span className="ch-field-label">请求路径和通过条件（均需 HTTP 200）</span>
          <select className="ch-select" value={check} onChange={e => setCheck(e.target.value as ProbeSettings["check"])}>
            {Object.entries(checks).map(([key, label]) => (
              (key === "site") === entry.site && (key !== "search_ids" || entry.source === "internal_http")
                && <option key={key} value={key}>{label}</option>
            ))}
          </select>
        </label>
        <div className="ch-kv-grid">
          {check === "note_id" && (
            <label className="ch-field">
              <span className="ch-field-label">测试便签 ID</span>
              <input className="ch-input" name="note" type="number" required min={1} max={Number.MAX_SAFE_INTEGER}
                defaultValue={initial?.note_id ?? ""} />
            </label>
          )}
          {check === "search_ids" && ["firstId", "secondId"].map((name, index) => (
            <label className="ch-field" key={name}>
              <span className="ch-field-label">预期第 {index + 1} 条便签 ID</span>
              <input className="ch-input" name={name} type="number" required min={1} max={Number.MAX_SAFE_INTEGER}
                defaultValue={initial?.expected_ids?.[index] ?? ""} />
            </label>
          ))}
          <label className="ch-field">
            <span className="ch-field-label">探测间隔（分钟）</span>
            <input className="ch-input" type="number" required min={1} max={60} value={minutes}
              onChange={e => setMinutes(e.target.value)} />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">超时（秒）</span>
            <input className="ch-input" name="timeout" type="number" required min={1} max={5} defaultValue={initial?.timeout_seconds ?? 3} />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">连续失败阈值（次）</span>
            <input className="ch-input" name="threshold" type="number" required min={1} max={10} defaultValue={initial?.failure_threshold ?? 2} />
          </label>
          <label className="ch-field">
            <span className="ch-field-label">恢复观察窗口（分钟）</span>
            <input className="ch-input" name="recovery" type="number" required min={minutes} max={60} defaultValue={(initial?.recovery_seconds ?? 120) / 60} />
          </label>
        </div>
        <p className="ch-field-hint">试跑只检查一次。保存策略后开始定期探测，恢复观察窗口至少为一个探测间隔。</p>
        {error && <ErrorNotice code={error} prefix="提交探测请求失败" />}
        <div className="ch-btn-group">
          <ActionButton size="sm" type="submit" value="trial" disabled={!hub.writable} disabledReason={hub.whyCannot()}>试跑一次</ActionButton>
          <ActionButton size="sm" type="submit" value="save" variant="primary" disabled={!hub.writable} disabledReason={hub.whyCannot()}>保存策略</ActionButton>
        </div>
      </form>
    </details>
  );
}

function ProbeCard({ hub, route, entry, canManage }: {
  hub: Hub; route: string; entry: ProbeEntry; canManage: boolean;
}) {
  const { source, policy, trial, latest, coverage, available } = entry;
  const settings = policy?.settings;
  return (
    <div className="ch-card">
      <div className="ch-section-head">
        <h4 className="ch-section-title">{source === "internal_http" ? "机内 HTTP · Remote Agent" : "机外 HTTP · Hub Worker"}</h4>
        {!available ? <StatusBadge value="missing" label="入口未配置" />
          : coverage === "stale" ? <StatusBadge value="stale" label="结果已过期" />
          : latest ? <StatusBadge value={latest.result.passed ? "passed" : "failed"} />
          : <StatusBadge value="missing" label={policy ? "等待首次探测" : "未保存策略"} />}
      </div>
      {policy && settings && (
        <div>
          <strong>策略 r{policy.revision} · {settingsText(settings)}</strong>
          <p className="ch-muted">
            每 {settings.interval_seconds / 60} 分钟一次 · 超时 {settings.timeout_seconds} 秒 ·
            连续失败 {settings.failure_threshold} 次 · 恢复观察 {settings.recovery_seconds / 60} 分钟
          </p>
        </div>
      )}
      {latest && (
        <KeyValueGrid items={[
          { label: `最近探测 #${latest.sequence}`, value: resultText(latest.result) },
          { label: "探测时间", value: <TimeText value={latest.observed_at} /> },
          { label: "Hub 收到时间", value: <TimeText value={latest.received_at} /> },
          { label: "最后成功时间", value: <TimeText value={entry.last_success_at} fallback="暂无数据" /> },
        ]} />
      )}
      {trial && (
        <div className="ch-card-subtle">
          <div className="ch-btn-group"><strong>上次试跑</strong><TimeText value={trial.created_at} /></div>
          <p className="ch-muted">{settingsText(trial.settings)} · 超时 {trial.settings.timeout_seconds} 秒</p>
          {trial.result ? resultText(trial.result) : trial.expired ? "试跑已过期" : "已提交试跑，完成后会自动更新结果。"}
        </div>
      )}
      {available && canManage && <ProbeEditor key={policy?.revision} hub={hub} route={route} entry={entry} />}
    </div>
  );
}

function useEnvironmentQuery<T>(hub: Hub, route: string, reload: number) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setError("");
    void hub.query<T>(route, () => active).then(setData).catch(reason => {
      if (!sessionChanged(reason)) { setData(null); setError(codeOf(reason)); }
    });
    return () => { active = false; };
  }, [route, hub.snapshot?.captured_at, reload]);

  return { data, error };
}

export function EnvironmentProbes({ hub, route, reload }: { hub: Hub; route: string; reload: number }) {
  const notificationRoute = route.replace(/\/probes$/, "/notification-policy");
  const { data, error } = useEnvironmentQuery<Probes>(hub, route, reload);
  const notifications = useEnvironmentQuery<NotificationOverview>(hub, notificationRoute, reload);

  return (
    <>
      {error ? <ErrorNotice code={error} prefix="查询探测和版本核对结果失败" />
        : !data ? <p className="ch-muted">正在查询探测和版本核对结果…</p> : (
          <>
            {data.entries.map(entry => (
              <ProbeCard key={entry.source} hub={hub} route={route} entry={entry} canManage={data.can_manage} />
            ))}
            <DriftSummary drift={data.drift} />
          </>
        )}
      {notifications.error ? <ErrorNotice code={notifications.error} prefix="查询通知策略失败" />
        : !notifications.data ? <p className="ch-muted">正在查询通知策略…</p>
        : <NotificationPolicy hub={hub} route={notificationRoute} data={notifications.data} />}
    </>
  );
}
