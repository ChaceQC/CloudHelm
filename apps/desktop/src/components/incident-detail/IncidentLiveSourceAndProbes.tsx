import { formatDuration, formatLocalTime } from "../../lib/format";
import type { AppNavigation } from "../../lib/navigation";
import { PROBE_GAP_REASON_LABELS, PROBE_SOURCE_LABELS } from "../../lib/status";
import type {
  IncidentDetailView,
  IncidentLiveSourceView,
  TriggerSampleRefView,
} from "../../types";
import { resultText, settingsText } from "../EnvironmentProbes";
import { Callout, IdChip, KeyValueGrid, StatusBadge, TimeText } from "../Primitives";

const TRIGGER_SAMPLE_KIND_LABELS: Record<TriggerSampleRefView["kind"], string> = {
  probe: "健康探针样本",
  container: "容器状态观测",
  drift: "版本核对记录",
};

const VERSION_STATUS_LABELS: Record<IncidentLiveSourceView["version_status"], string> = {
  confirmed: "已确认单一版本",
  mixed: "混合版本",
  unverified: "来源待核实",
  not_deployed: "尚未部署",
};

const SERVICE_ORIGIN_STATUS_LABELS: Record<string, string> = {
  confirmed: "已确认",
  drifted: "计划外变动",
  unverified: "未核对",
  missing: "未运行",
};

export function IncidentProbeTimeline({ data }: { data: IncidentDetailView }) {
  return (
    <section className="ch-card">
      <h3 className="ch-section-title">
        探测时间线
        {data.policy && (
          <>
            {" · "}
            <span className="ch-mono">{data.policy.probe_key}</span>
            {" · "}
            {PROBE_SOURCE_LABELS[data.policy.settings.source] ?? data.policy.settings.source}
            {" · 策略 r"}
            {data.policy.revision}
          </>
        )}
      </h3>
      {data.policy ? (
        <div className="ch-stack-xs">
          <strong>{settingsText(data.policy.settings)}</strong>
          <div className="ch-muted">
            每 {formatDuration(data.policy.settings.interval_seconds)}一次 · 连续失败 {data.policy.settings.failure_threshold} 次告警 ·
            恢复观察 {formatDuration(data.policy.settings.recovery_seconds)} · 最多显示最近 40 次
          </div>
        </div>
      ) : (
        <p className="ch-muted">本次故障由容器状态或版本漂移触发，未绑定单个探测策略。</p>
      )}
      {!data.samples.length ? (
        <span className="ch-muted">暂无探测记录</span>
      ) : (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead>
              <tr>
                <th>序号</th>
                <th>观测时间</th>
                <th>探测结果</th>
                <th>漏采 / 采样说明</th>
              </tr>
            </thead>
            <tbody>
              {data.samples.map(sample => {
                const timeTooltip = [
                  `观测时间：${formatLocalTime(sample.observed_at)}`,
                  sample.scheduled_at ? `计划采样时间：${formatLocalTime(sample.scheduled_at)}` : null,
                  `Hub 收到时间：${formatLocalTime(sample.received_at)}`,
                  `原始时间：${sample.observed_at}`,
                ].filter(Boolean).join("\n");
                return (
                  <tr key={`${sample.policy_id}:${sample.sequence}`}>
                    <td>#{sample.sequence}</td>
                    <td title={timeTooltip}>{formatLocalTime(sample.observed_at)}</td>
                    <td>
                      <StatusBadge value={sample.result.passed ? "passed" : "failed"} />{" "}
                      {resultText(sample.result)}
                    </td>
                    <td>
                      {sample.gap_reason
                        ? (PROBE_GAP_REASON_LABELS[sample.gap_reason] ?? sample.gap_reason)
                        : sample.gap_before
                          ? "此前存在采样缺口"
                          : "—"}
                      {sample.sampler_error && (
                        <div className="ch-field-hint ch-mono">{sample.sampler_error}</div>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

export function IncidentLiveSourceCard({
  title,
  source,
  triggerSample,
  emptyText,
  nav,
}: {
  title: string;
  source: IncidentLiveSourceView | null | undefined;
  triggerSample?: TriggerSampleRefView | null;
  emptyText: string;
  nav: AppNavigation;
}) {
  return (
    <section className="ch-card ch-form-stack">
      <div className="ch-events-toolbar">
        <h3 className="ch-section-title">{title}</h3>
        {source && (
          <StatusBadge
            value={source.version_status}
            label={VERSION_STATUS_LABELS[source.version_status] ?? source.version_status}
          />
        )}
      </div>

      {triggerSample && (
        <div className="ch-card-subtle ch-stack-xs">
          <strong>触发建单样本</strong>
          <KeyValueGrid items={[
            { label: "样本类型", value: TRIGGER_SAMPLE_KIND_LABELS[triggerSample.kind] ?? triggerSample.kind },
            { label: "样本观测时间", value: <TimeText value={triggerSample.observed_at} /> },
            ...(triggerSample.scheduled_at ? [{ label: "计划采样时间", value: <TimeText value={triggerSample.scheduled_at} /> }] : []),
            ...(triggerSample.probe_key ? [{
              label: "触发探针",
              value: (
                <span className="ch-mono">
                  {triggerSample.probe_key}
                  {triggerSample.sequence != null ? ` #${triggerSample.sequence}` : ""}
                </span>
              ),
            }] : []),
            ...(triggerSample.observation_id ? [{ label: "观测编号", value: <IdChip value={triggerSample.observation_id} /> }] : []),
            ...(triggerSample.drift_id ? [{ label: "核对编号", value: <IdChip value={triggerSample.drift_id} /> }] : []),
          ]} />
        </div>
      )}

      {!source ? (
        <span className="ch-field-hint">{emptyText}</span>
      ) : (
        <>
          {(source.unverified_services?.length ?? 0) > 0 && (
            <Callout tone="warn" title="存在来源未核对的服务">
              以下服务当前无法确认所属发布版本或配置修订：<span className="ch-mono">{(source.unverified_services ?? []).join("、")}</span>
            </Callout>
          )}
          <KeyValueGrid items={[
            ...(source.environment_revision != null ? [{ label: "环境修订", value: `r${source.environment_revision}` }] : []),
            ...(source.observed_at ? [{ label: "观测时间", value: <TimeText value={source.observed_at} /> }] : []),
            ...(source.observation_id ? [{ label: "观测编号", value: <IdChip value={source.observation_id} /> }] : []),
            ...(source.confirmed_release_id ? [{
              label: "确认发布版本",
              value: <IdChip value={source.confirmed_release_id} onClick={() => nav.openRelease(source.confirmed_release_id!)} />,
            }] : []),
            ...(source.confirmed_config_revision_id ? [{
              label: "确认配置修订",
              value: <IdChip value={source.confirmed_config_revision_id} onClick={() => nav.openObject(source.confirmed_config_revision_id!)} />,
            }] : []),
            ...(source.confirmed_plan_id ? [{
              label: "确认部署计划",
              value: <IdChip value={source.confirmed_plan_id} onClick={() => nav.openPlan(source.confirmed_plan_id!)} />,
            }] : []),
            ...(source.confirmed_operation_id ? [{
              label: "确认部署操作",
              value: (
                <IdChip
                  value={source.confirmed_operation_id}
                  onClick={() => nav.openOperation({ kind: "deployment", operationId: source.confirmed_operation_id!, autoQuery: true })}
                />
              ),
            }] : []),
            ...(source.active_operation_id ? [{
              label: "进行中操作",
              value: (
                <IdChip
                  value={source.active_operation_id}
                  onClick={() => nav.openOperation({ kind: "deployment", operationId: source.active_operation_id!, autoQuery: true })}
                />
              ),
            }] : []),
          ]} />
          {(source.services?.length ?? 0) > 0 && (
            <div className="ch-table-wrap">
              <table className="ch-table">
                <thead>
                  <tr>
                    <th>服务</th>
                    <th>来源状态</th>
                    <th>运行态</th>
                    <th>发布版本</th>
                    <th>配置修订</th>
                    <th>来源部署</th>
                  </tr>
                </thead>
                <tbody>
                  {(source.services ?? []).map(svc => (
                    <tr key={svc.service}>
                      <td className="ch-mono">{svc.service}</td>
                      <td>
                        <StatusBadge value={svc.status} label={SERVICE_ORIGIN_STATUS_LABELS[svc.status] ?? svc.status} />
                      </td>
                      <td>{svc.running_state ?? "—"}</td>
                      <td>
                        {svc.origin_release_id
                          ? <IdChip value={svc.origin_release_id} onClick={() => nav.openRelease(svc.origin_release_id!)} />
                          : "—"}
                      </td>
                      <td>
                        {svc.origin_config_revision_id
                          ? <IdChip value={svc.origin_config_revision_id} onClick={() => nav.openObject(svc.origin_config_revision_id!)} />
                          : "—"}
                      </td>
                      <td>
                        {svc.origin_operation_id
                          ? (
                            <IdChip
                              value={svc.origin_operation_id}
                              onClick={() => nav.openOperation({ kind: "deployment", operationId: svc.origin_operation_id!, autoQuery: true })}
                            />
                          )
                          : "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </>
      )}
    </section>
  );
}
