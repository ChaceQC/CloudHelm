import { useEffect, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "./api";
import { EnvironmentProbes } from "./components/EnvironmentProbes";
import { IconPackage, IconPlus, IconRefresh } from "./components/Icons";
import { ConfigurationDetailView, EnvironmentDetailView, ReleaseDetailView } from "./components/ObjectDetailViews";
import { ActionButton, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid } from "./components/Primitives";
import type { AppNavigation } from "./lib/navigation";
import { buildOperationJump } from "./lib/navigation";
import type { DeliveryObject, EnvironmentView, Json } from "./types";
import type { Hub } from "./useHub";

const routes = {
  release: "releases",
  configuration: "environment-configurations",
  environment: "environments",
  plan: "deployment-plans",
};

export const kindNames = {
  release: "Release",
  configuration: "配置修订",
  environment: "环境",
  plan: "部署计划",
};

export function ObjectPanel({
  hub,
  object,
  nav,
  onCreateConfigForEnv,
  onCreatePlanForEnv,
}: {
  hub: Hub;
  object?: DeliveryObject;
  nav: AppNavigation;
  onCreateConfigForEnv?: (bindingId: string) => void;
  onCreatePlanForEnv?: (bindingId: string) => void;
}) {
  const [detail, setDetail] = useState<Json | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const [reload, setReload] = useState(0);
  const project = hub.snapshot?.project.project_id;
  const route = object && project ? objectPath(project, routes[object.kind], object.object_id) : "";

  useEffect(() => {
    if (!route) return;
    let active = true;
    // ObjectPanel 按项目和对象重新挂载。刷新同一环境时保留正在编辑的探测参数。
    setLoading(true);
    setError("");
    void hub.query<Json>(route, () => active)
      .then(setDetail)
      .catch(reason => {
        if (!sessionChanged(reason)) { setDetail(null); setError(codeOf(reason)); }
      })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [route, hub.snapshot?.captured_at, reload]);

  if (!object) {
    return (
      <div className="ch-detail-pane">
        <EmptyState
          icon={<IconPackage size={20} />}
          title="选择交付对象"
          description="交付对象用于组织发布所需的三要素：Release（制品版本）、配置修订（运行参数与密钥引用）和环境（目标节点绑定）。选择环境后可直接创建配置修订或部署计划。"
        />
      </div>
    );
  }

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header no-tabs">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <span>{kindNames[object.kind]}</span>
              {object.target_id && <span className="ch-code-tag">{object.target_id}</span>}
              {object.kind !== "environment" && <span className="ch-muted ch-tabular" style={{ fontSize: 13 }}>r{object.revision}</span>}
            </h2>
            <div className="ch-detail-subtitle">
              <IdChip value={object.object_id} label="对象" />
              <IdChip value={object.digest} label="摘要" />
            </div>
          </div>
          {object.kind === "environment" && (
            <div className="ch-btn-group">
              <ActionButton size="sm" disabled={loading} onClick={() => setReload(count => count + 1)}>
                <IconRefresh size={12} />{loading ? "正在刷新…" : "刷新环境状态"}
              </ActionButton>
              {onCreateConfigForEnv && (
                <ActionButton
                  size="sm"
                  disabled={!hub.can("project.manage")}
                  disabledReason={hub.whyCannot("project.manage")}
                  onClick={() => onCreateConfigForEnv(object.object_id)}
                >
                  <IconPlus size={12} />
                  <span>新建配置修订</span>
                </ActionButton>
              )}
              {onCreatePlanForEnv && (
                <ActionButton
                  size="sm"
                  variant="primary"
                  disabled={!hub.can("project.manage")}
                  disabledReason={hub.whyCannot("project.manage")}
                  onClick={() => onCreatePlanForEnv(object.object_id)}
                >
                  <IconPlus size={12} />
                  <span>创建部署计划</span>
                </ActionButton>
              )}
            </div>
          )}
        </div>
      </div>

      <div className="ch-detail-scroll">
        {object.kind !== "environment" && <KeyValueGrid
          items={[
            { label: "对象类型", value: kindNames[object.kind] },
            { label: "修订", value: `r${object.revision}` },
            { label: "目标标识", value: object.target_id ?? "—" },
            {
              label: "关联 Release",
              value: object.release_id ? <IdChip value={object.release_id} onClick={() => nav.openObject(object.release_id!)} /> : "—",
            },
            {
              label: "关联配置修订",
              value: object.config_revision_id ? <IdChip value={object.config_revision_id} onClick={() => nav.openObject(object.config_revision_id!)} /> : "—",
            },
            {
              label: "关联操作",
              value: object.operation_id ? (
                <IdChip
                  value={object.operation_id}
                  onClick={() => nav.openOperation(buildOperationJump(object.operation_id!))}
                  jumpTitle="按原操作 ID 核对执行状态"
                />
              ) : "—",
            },
          ]}
        />}

        {error && <ErrorNotice code={error} prefix="查询交付对象详情失败" />}
        {!error && !detail && <p className="ch-muted">正在加载最新详情…</p>}

        {detail && (
          <section className="ch-section">
            {object.kind === "release" && <ReleaseDetailView detail={detail} nav={nav} />}
            {object.kind === "configuration" && <ConfigurationDetailView detail={detail} />}
            {object.kind === "environment" && (
              <EnvironmentDetailView detail={detail as EnvironmentView} object={object} nav={nav}>
                <EnvironmentProbes hub={hub} route={`${route}/probes`} reload={reload} />
              </EnvironmentDetailView>
            )}
          </section>
        )}

        {detail && (
          <section className="ch-section">
            <JsonDrawer value={detail} title="查看完整原始数据 JSON" />
          </section>
        )}
      </div>
    </article>
  );
}
