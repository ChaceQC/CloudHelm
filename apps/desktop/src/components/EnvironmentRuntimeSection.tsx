import { shortenId } from "../lib/format";
import type { AppNavigation } from "../lib/navigation";
import { buildOperationJump } from "../lib/navigation";
import { explainCode } from "../lib/status";
import type {
  DeploymentMonitoringObservationView,
  EnvironmentRuntimeState,
  EnvironmentView,
  ObservationStatus,
  ReleaseSummaryItem,
  ServiceRuntimeOrigin,
} from "../types";
import { Callout, IdChip, KeyValueGrid, StatusBadge, TimeText } from "./Primitives";

const OBSERVATION_LABELS: Record<ObservationStatus, string> = {
  current: "状态最新",
  stale: "上报已过期",
  unknown: "待核对",
  missing: "尚未上报",
  executor_takeover_pending: "等待新执行器采集",
};

const VERSION_STATUS_LABELS: Record<EnvironmentRuntimeState["version_status"], string> = {
  uninitialized: "尚未部署",
  confirmed: "已确认生效",
  mixed: "混合版本",
  unknown: "版本待核实",
};

const CONFIRMED_SOURCE_LABELS: Record<NonNullable<EnvironmentRuntimeState["confirmed_state_source"]>, string> = {
  none: "尚未确认",
  deployment: "正常部署确认",
  emergency_handback: "本机应急交还确认",
};

const CONTAINER_STATE_LABELS: Record<ServiceRuntimeOrigin["state"], string> = {
  running: "运行中",
  stopped: "已停止",
  completed: "已完成",
  missing: "未发现容器",
};

const ORIGIN_STATUS_LABELS: Record<ServiceRuntimeOrigin["status"], string> = {
  matched: "与确认版本一致",
  retained: "按计划保留",
  transitioning: "正在切换",
  partial_interrupted: "部分更新后中断",
  drifted: "计划外变动",
  unverified: "来源待核实",
};

const MONITORING_STATUS_LABELS: Record<DeploymentMonitoringObservationView["status"], string> = {
  pending_first_sample: "等待首轮探针样本",
  passed: "上线观察通过",
  failed: "上线观察未通过",
  gap: "存在监测缺口",
};

function formatShortReleaseLabel(
  releaseId: string | null | undefined,
  releaseMap?: Map<string, ReleaseSummaryItem>,
): string | null {
  if (!releaseId) return null;
  const rel = releaseMap?.get(releaseId);
  if (!rel) return shortenId(releaseId, 12, 6);
  const seq = rel.sequence_number != null ? `#${rel.sequence_number}` : "";
  if (rel.task_title) return seq ? `${seq} ${rel.task_title}` : rel.task_title;
  const shortCommit = rel.commit_sha ? rel.commit_sha.slice(0, 8) : "";
  if (shortCommit) return seq ? `${seq} 源码 ${shortCommit}` : `源码 ${shortCommit}`;
  return seq ? `${seq} ${shortenId(releaseId, 10, 4)}` : shortenId(releaseId, 12, 6);
}

export function MonitoringObservationBanner({
  observation,
  nav,
}: {
  observation: DeploymentMonitoringObservationView;
  nav: AppNavigation;
}) {
  const tone = observation.status === "passed"
    ? "success"
    : observation.status === "failed"
      ? "danger"
      : observation.status === "gap"
        ? "warn"
        : "info";
  const reason = observation.reason_code ? explainCode(observation.reason_code) : null;
  const required = observation.required_probe_keys.length;
  const passed = observation.passed_probe_keys.length;

  return (
    <Callout
      tone={tone}
      title={`上线观察 · ${MONITORING_STATUS_LABELS[observation.status]}`}
      action={
        <button
          type="button"
          className="ch-btn ch-btn-sm"
          onClick={() => nav.openPlan(observation.plan_id)}
        >
          查看关联计划
        </button>
      }
    >
      <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
        <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap", fontSize: 12 }}>
          <span>确认时间：<TimeText value={observation.confirmed_at} /></span>
          {observation.passed_at && <span>通过时间：<TimeText value={observation.passed_at} /></span>}
          {required > 0 && <span>探针进度：{passed} / {required} 通过</span>}
          {observation.failed_probe_key && (
            <span>异常探针：<span className="ch-code-inline">{observation.failed_probe_key}</span></span>
          )}
        </div>
        {reason && (
          <div style={{ fontSize: 12 }}>
            <strong>{reason.title}</strong>
            {reason.hint ? `（${reason.hint}）` : ""}
          </div>
        )}
      </div>
    </Callout>
  );
}

export function EnvironmentRuntimeSection({
  detail,
  nav,
  releaseMap,
}: {
  detail: EnvironmentView;
  nav: AppNavigation;
  releaseMap?: Map<string, ReleaseSummaryItem>;
}) {
  const runtime = detail.runtime ?? null;
  if (!runtime) return null;

  const services = Object.values(runtime.services ?? {});
  const hasActiveTarget = Boolean(
    runtime.active_operation_id || runtime.target_plan_id || runtime.target_release_id,
  );
  const needsObservationAttention = runtime.observation_status !== "current"
    || (runtime.observation_issues?.length ?? 0) > 0;
  const prevExec = runtime.previous_executor_observation ?? null;
  const confirmedDeliveryId = runtime.confirmed_delivery_id ?? detail.confirmed_delivery_id ?? null;
  const activeDeliveryId = runtime.active_delivery_id ?? detail.active_delivery_id ?? null;

  const renderReleaseLink = (releaseId: string | null | undefined, emptyText: string) => {
    if (!releaseId) return <span className="ch-muted">{emptyText}</span>;
    const label = formatShortReleaseLabel(releaseId, releaseMap);
    return (
      <span style={{ display: "inline-flex", alignItems: "center", gap: 6, flexWrap: "wrap", minWidth: 0, maxWidth: "100%" }}>
        {label && label !== shortenId(releaseId, 12, 6) && (
          <button
            type="button"
            className="ch-release-btn"
            title={label}
            onClick={() => nav.openRelease(releaseId)}
          >
            <span className="ch-release-main">{label}</span>
          </button>
        )}
        <IdChip value={releaseId} onClick={() => nav.openRelease(releaseId)} />
      </span>
    );
  };

  return (
    <section className="ch-section" style={{ gap: 12 }}>
      <div className="ch-section-head" style={{ flexWrap: "wrap" }}>
        <div style={{ display: "flex", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
          <h3 className="ch-section-title">线上运行态与逐服务来源</h3>
          <StatusBadge
            value={runtime.version_status}
            label={VERSION_STATUS_LABELS[runtime.version_status]}
            domain="deployment"
          />
          <StatusBadge
            value={runtime.observation_status}
            label={OBSERVATION_LABELS[runtime.observation_status] ?? runtime.observation_status}
            domain="deployment"
          />
        </div>
        {runtime.observation_id && (
          <span className="ch-muted" style={{ fontSize: 12 }}>
            观测编号 <IdChip value={runtime.observation_id} />
          </span>
        )}
      </div>

      {runtime.version_status === "mixed" && (
        <Callout tone="warn" title="当前环境运行混合版本（不按单一整套版本展示）">
          不同服务正在运行不同 Release 或配置修订（常见于升级中断或按计划保留旧容器）。整套环境版本留空，请直接核对下方各服务实际来源。
        </Callout>
      )}

      {needsObservationAttention && (
        <Callout
          tone={runtime.observation_status === "executor_takeover_pending" ? "warn" : "warn"}
          title={
            runtime.observation_status === "executor_takeover_pending"
              ? "新执行器已接管，等待首次现场采集"
              : runtime.observation_status === "stale"
                ? "节点现场观测已过期，请等待重新采集"
                : runtime.observation_status === "missing"
                  ? "尚未收到节点现场观测记录"
                  : "现场观测存在未核清项，请等待节点重新采集"
          }
        >
          {runtime.observation_issues && runtime.observation_issues.length > 0 ? (
            <ul style={{ margin: "4px 0 0", paddingLeft: 18 }}>
              {runtime.observation_issues.map(code => {
                const exp = explainCode(code);
                return (
                  <li key={code}>
                    <strong>{exp.title}</strong>
                    {exp.hint ? `：${exp.hint}` : ""}
                    {" "}
                    <span className="ch-code-tag">{code}</span>
                  </li>
                );
              })}
            </ul>
          ) : (
            <span>缺少最新现场记录，无法确认各服务当前版本。请确认目标机在线并等待新一轮采集上报。</span>
          )}
          {runtime.can_mutate_from_live_source === false && (
            <div style={{ marginTop: 6 }}>
              在重新采集并核清服务来源前，依赖线上现场的重启、回滚和修复操作会暂停。
            </div>
          )}
        </Callout>
      )}

      {prevExec && (
        <Callout tone="info" title="旧执行器历史追溯（仅作排查参考）">
          <KeyValueGrid items={[
            { label: "旧执行器实例", value: <IdChip value={prevExec.executor_instance} /> },
            { label: "旧执行器版本", value: `v${prevExec.generation}` },
            { label: "旧观测编号", value: <IdChip value={prevExec.observation_id} /> },
            { label: "旧观测时间", value: <TimeText value={prevExec.observed_at} /> },
            { label: "旧观测 Release", value: prevExec.release_id ? <IdChip value={prevExec.release_id} onClick={() => nav.openRelease(prevExec.release_id!)} /> : "—" },
            { label: "旧观测配置修订", value: prevExec.config_revision_id ? <IdChip value={prevExec.config_revision_id} onClick={() => nav.openObject(prevExec.config_revision_id!)} /> : "—" },
          ]} />
        </Callout>
      )}

      {detail.monitoring_observation && (
        <MonitoringObservationBanner observation={detail.monitoring_observation} nav={nav} />
      )}

      <KeyValueGrid items={[
        {
          label: "上次确认生效版本",
          value: renderReleaseLink(
            runtime.confirmed_release_id,
            runtime.version_status === "mixed" ? "无单一整套版本（见下方逐服务来源）" : "尚未确认生效版本",
          ),
        },
        {
          label: "上次确认时间",
          value: (
            <span>
              <TimeText value={runtime.confirmed_at} fallback="尚未确认" />
              {runtime.confirmed_state_source && runtime.confirmed_state_source !== "none" && (
                <span className="ch-muted" style={{ marginLeft: 6, fontSize: 12 }}>
                  （{CONFIRMED_SOURCE_LABELS[runtime.confirmed_state_source]}）
                </span>
              )}
            </span>
          ),
        },
        ...(runtime.confirmed_plan_id ? [{
          label: "上次确认计划",
          value: <IdChip value={runtime.confirmed_plan_id} onClick={() => nav.openPlan(runtime.confirmed_plan_id!)} />,
        }] : []),
        ...(runtime.confirmed_operation_id ? [{
          label: "上次确认操作",
          value: (
            <IdChip
              value={runtime.confirmed_operation_id}
              onClick={() => nav.openOperation(buildOperationJump(runtime.confirmed_operation_id!, { fallback: "deployment" }))}
            />
          ),
        }] : []),
        ...(confirmedDeliveryId ? [{
          label: "上次确认交付",
          value: <IdChip value={confirmedDeliveryId} onClick={() => nav.openDelivery(confirmedDeliveryId)} />,
        }] : []),
        {
          label: "已保存采用配置",
          value: runtime.adopted_config_revision_id
            ? (
              <span>
                <IdChip value={runtime.adopted_config_revision_id} onClick={() => nav.openObject(runtime.adopted_config_revision_id!)} />
                {runtime.adopted_config_revision != null && runtime.adopted_config_revision > 0 && (
                  <span className="ch-muted" style={{ marginLeft: 6 }}>r{runtime.adopted_config_revision}</span>
                )}
              </span>
            )
            : <span className="ch-muted">尚未采用配置</span>,
        },
        ...(hasActiveTarget ? [
          {
            label: "进行中目标版本",
            value: renderReleaseLink(runtime.target_release_id, "—"),
          },
          ...(runtime.target_plan_id ? [{
            label: "进行中目标计划",
            value: <IdChip value={runtime.target_plan_id} onClick={() => nav.openPlan(runtime.target_plan_id!)} />,
          }] : []),
          ...(runtime.active_operation_id ? [{
            label: "进行中变更操作",
            value: (
              <IdChip
                value={runtime.active_operation_id}
                onClick={() => nav.openOperation(buildOperationJump(runtime.active_operation_id!, { fallback: "deployment" }))}
              />
            ),
          }] : []),
          ...(activeDeliveryId ? [{
            label: "进行中交付",
            value: <IdChip value={activeDeliveryId} onClick={() => nav.openDelivery(activeDeliveryId)} />,
          }] : []),
        ] : []),
        {
          label: "最新采集时间",
          value: <TimeText value={runtime.observed_at} fallback="暂无采集" />,
        },
        {
          label: "数据库修订",
          value: runtime.database_revision ? <span className="ch-code-inline">{runtime.database_revision}</span> : <span className="ch-muted">无数据库 / 未上报</span>,
        },
      ]} />

      {services.length > 0 && (
        <div className="ch-table-wrap">
          <table className="ch-table">
            <thead>
              <tr>
                <th>服务</th>
                <th>容器状态</th>
                <th>核对结论</th>
                <th>实际来源 Release</th>
                <th>实际配置修订</th>
                <th>来源操作</th>
                <th>异常或说明</th>
              </tr>
            </thead>
            <tbody>
              {services.map(svc => {
                const relLabel = formatShortReleaseLabel(svc.origin_release_id, releaseMap);
                return (
                  <tr key={svc.service}>
                    <td className="ch-mono" style={{ fontWeight: 600 }}>{svc.service}</td>
                    <td>
                      <StatusBadge
                        value={svc.state}
                        label={CONTAINER_STATE_LABELS[svc.state] ?? svc.state}
                      />
                    </td>
                    <td>
                      <StatusBadge
                        value={svc.status}
                        label={ORIGIN_STATUS_LABELS[svc.status] ?? svc.status}
                        domain="deployment"
                      />
                    </td>
                    <td>
                      {svc.origin_release_id ? (
                        <div style={{ display: "flex", flexDirection: "column", gap: 2 }}>
                          {relLabel && (
                            <button
                              type="button"
                              className="ch-release-btn"
                              onClick={() => nav.openRelease(svc.origin_release_id!)}
                            >
                              <span className="ch-release-main">{relLabel}</span>
                            </button>
                          )}
                          <IdChip value={svc.origin_release_id} onClick={() => nav.openRelease(svc.origin_release_id!)} />
                        </div>
                      ) : (
                        <span className="ch-muted">来源待核实</span>
                      )}
                    </td>
                    <td>
                      {svc.origin_config_revision_id
                        ? <IdChip value={svc.origin_config_revision_id} onClick={() => nav.openObject(svc.origin_config_revision_id!)} />
                        : <span className="ch-muted">待核实</span>}
                    </td>
                    <td>
                      {svc.origin_operation_id
                        ? (
                          <IdChip
                            value={svc.origin_operation_id}
                            onClick={() => nav.openOperation(buildOperationJump(svc.origin_operation_id!, { fallback: "deployment" }))}
                          />
                        )
                        : <span className="ch-muted">—</span>}
                    </td>
                    <td>
                      {svc.issue_codes.length > 0 ? (
                        <div style={{ display: "flex", flexDirection: "column", gap: 2, fontSize: 12 }}>
                          {svc.issue_codes.map(code => (
                            <span key={code}>{explainCode(code).title}</span>
                          ))}
                        </div>
                      ) : (
                        <span className="ch-muted">—</span>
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
