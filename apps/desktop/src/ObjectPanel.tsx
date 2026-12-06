import { useEffect, useState } from "react";
import { codeOf, objectPath, sessionChanged } from "./api";
import { IconPackage, IconPlus } from "./components/Icons";
import { ConfigurationDetailView, EnvironmentDetailView, ReleaseDetailView } from "./components/ObjectDetailViews";
import { ActionButton, EmptyState, ErrorNotice, IdChip, JsonDrawer, KeyValueGrid } from "./components/Primitives";
import type { AppNavigation } from "./lib/navigation";
import { buildOperationJump } from "./lib/navigation";
import type { DeliveryObject, Json } from "./types";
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
  const project = hub.snapshot?.project.project_id;

  useEffect(() => {
    let active = true;
    setDetail(null);
    setError("");
    if (!object || !project) return;
    void hub.query<Json>(objectPath(project, routes[object.kind], object.object_id)).then(value => {
      if (active) setDetail(value);
    }).catch(reason => {
      if (active && !sessionChanged(reason)) setError(codeOf(reason));
    });
    return () => { active = false; };
  }, [project, object?.object_id, hub.snapshot?.captured_at]);

  if (!object) {
    return (
      <div className="ch-detail-pane">
        <EmptyState icon={<IconPackage size={20} />} title="选择交付对象" description="在左侧筛选并选择 Release、配置修订或环境查看结构化事实。" />
      </div>
    );
  }

  const findPlanIdForOperation = (opId?: string | null) => {
    if (!opId) return undefined;
    return hub.snapshot?.objects.find(o => o.kind === "plan" && o.operation_id === opId)?.object_id;
  };
  const objectMatchedPlanId = object.kind === "plan"
    ? object.object_id
    : findPlanIdForOperation(object.operation_id);
  const detailActiveOpId = detail?.active_operation_id ? String(detail.active_operation_id) : null;
  const detailMatchedPlanId = findPlanIdForOperation(detailActiveOpId);

  return (
    <article className="ch-detail-pane">
      <div className="ch-detail-header no-tabs">
        <div className="ch-detail-title-bar">
          <div className="ch-detail-heading">
            <h2 className="ch-detail-title">
              <span>{kindNames[object.kind]}</span>
              {object.target_id && <span className="ch-code-tag">{object.target_id}</span>}
              <span className="ch-muted ch-tabular" style={{ fontSize: 13 }}>r{object.revision}</span>
            </h2>
            <div className="ch-detail-subtitle">
              <IdChip value={object.object_id} label="对象" />
              <IdChip value={object.digest} label="摘要" />
            </div>
          </div>
          {object.kind === "environment" && (
            <div className="ch-btn-group">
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
        <KeyValueGrid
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
              label: "原 Operation",
              value: object.operation_id ? (
                <IdChip
                  value={object.operation_id}
                  onClick={objectMatchedPlanId
                    ? () => nav.openOperation(buildOperationJump(object.operation_id!, {
                      planId: objectMatchedPlanId,
                      fallback: "deployment",
                    }))
                    : !object.operation_id.toLowerCase().startsWith("deploy")
                      ? () => nav.openOperation(buildOperationJump(object.operation_id!))
                      : undefined}
                  jumpTitle={objectMatchedPlanId ? `前往原操作查询核对部署计划 ${objectMatchedPlanId}` : "复制原 Operation ID"}
                />
              ) : "—",
            },
          ]}
        />

        {error && <ErrorNotice code={error} prefix="查询交付对象详情失败" />}
        {!error && !detail && <p className="ch-muted">正在查询服务端最新事实…</p>}

        {detail && (
          <section className="ch-section">
            {object.kind === "release" && <ReleaseDetailView detail={detail} nav={nav} />}
            {object.kind === "configuration" && <ConfigurationDetailView detail={detail} />}
            {object.kind === "environment" && (
              <EnvironmentDetailView detail={detail} nav={nav} matchedPlanId={detailMatchedPlanId} />
            )}
          </section>
        )}

        {detail && (
          <section className="ch-section">
            <JsonDrawer value={detail} title="查看服务端完整原始事实 JSON" />
          </section>
        )}
      </div>
    </article>
  );
}
