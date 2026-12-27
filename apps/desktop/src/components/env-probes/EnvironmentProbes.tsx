import "../../styles/deploy.css";
import type { Hub } from "../../useHub";
import { DriftSummary } from "../DriftSummary";
import { IconPlus } from "../Icons";
import { NotificationPolicy } from "../NotificationPolicy";
import { ActionButton, ErrorNotice } from "../Primitives";
import { ProbeEditorForm } from "./ProbeEditorForm";
import { ProbeListView } from "./ProbeListView";
import { useEnvironmentProbes } from "./useEnvironmentProbes";

const CREATE_SLOT = "__new_probe__";

export function EnvironmentProbes({
  hub,
  route,
  bindingId,
  reload,
  services = [],
}: {
  hub: Hub;
  route: string;
  bindingId?: string;
  reload: number;
  services?: string[];
}) {
  const state = useEnvironmentProbes({ hub, route, bindingId, reload, services });
  const {
    effectiveBindingId,
    notificationRoute,
    probesQuery,
    notificationsQuery,
    data,
    notificationsData,
    serviceOptions,
    createOpen,
    setCreateOpen,
    editingKey,
    setEditingKey,
    trialBySlot,
    busySlots,
    cardErrors,
    clearTrialFeedback,
    runProbeTrial,
    saveProbePolicy,
    toggleProbeEnabled,
    deleteProbe,
    reloadAll,
  } = state;

  return (
    <div className="ch-form-stack">
      {probesQuery.error && !data ? (
        <ErrorNotice
          code={probesQuery.error}
          prefix="查询健康探针与版本核对结果失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={probesQuery.reload}>重试</button>}
        />
      ) : !data ? (
        <p className="ch-muted">正在查询健康探针和版本核对结果…</p>
      ) : (
        <>
          {probesQuery.refreshError && (
            <ErrorNotice
              tone="warn"
              code={probesQuery.refreshError}
              prefix="后台刷新健康探针失败（仍显示上次结果）"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={probesQuery.reload}>重试</button>}
            />
          )}

          <div className="ch-section-head">
            <strong>已配置健康探针（{data.entries.length}）</strong>
            {data.can_manage && (
              <ActionButton
                size="sm"
                variant="primary"
                disabled={!hub.writable}
                disabledReason={hub.whyCannot()}
                onClick={() => {
                  setCreateOpen(prev => {
                    if (prev) clearTrialFeedback(CREATE_SLOT);
                    return !prev;
                  });
                }}
              >
                <IconPlus size={12} />
                <span>{createOpen ? "收起表单" : "新增探针"}</span>
              </ActionButton>
            )}
          </div>

          {createOpen && data.can_manage && (
            <section className="ch-card">
              <h4 className="ch-section-title">新增健康探针</h4>
              <ProbeEditorForm
                hub={hub}
                hasSavedPolicy={false}
                serviceOptions={serviceOptions}
                busyKind={busySlots[CREATE_SLOT]}
                trialFeedback={trialBySlot[CREATE_SLOT]}
                onSave={async payload => {
                  const res = await saveProbePolicy(CREATE_SLOT, payload);
                  if (res.ok) {
                    clearTrialFeedback(CREATE_SLOT);
                    setCreateOpen(false);
                  }
                  return res;
                }}
                onTrial={payload => runProbeTrial(CREATE_SLOT, payload)}
                onRefreshTrial={probesQuery.reload}
                onCancel={() => {
                  clearTrialFeedback(CREATE_SLOT);
                  setCreateOpen(false);
                }}
              />
            </section>
          )}

          <ProbeListView
            hub={hub}
            entries={data.entries}
            canManage={data.can_manage}
            serviceOptions={serviceOptions}
            editingKey={editingKey}
            trialBySlot={trialBySlot}
            busySlots={busySlots}
            cardErrors={cardErrors}
            onSetEditingKey={setEditingKey}
            onSaveProbe={saveProbePolicy}
            onTrialProbe={runProbeTrial}
            onToggleEnabled={toggleProbeEnabled}
            onDeleteProbe={deleteProbe}
            onRefresh={probesQuery.reload}
          />

          <DriftSummary drift={data.drift} />
        </>
      )}

      {notificationsQuery.error && !notificationsData ? (
        <ErrorNotice
          code={notificationsQuery.error}
          prefix="查询通知策略失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={notificationsQuery.reload}>重试</button>}
        />
      ) : !notificationsData ? (
        <p className="ch-muted">正在查询通知策略与告警渠道…</p>
      ) : (
        <>
          {notificationsQuery.refreshError && (
            <ErrorNotice
              tone="warn"
              code={notificationsQuery.refreshError}
              prefix="后台刷新通知策略失败（仍显示上次结果）"
              action={<button type="button" className="ch-btn ch-btn-sm" onClick={notificationsQuery.reload}>重试</button>}
            />
          )}
          <NotificationPolicy
            hub={hub}
            route={notificationRoute}
            bindingId={effectiveBindingId}
            data={notificationsData}
            onChanged={reloadAll}
          />
        </>
      )}
    </div>
  );
}
