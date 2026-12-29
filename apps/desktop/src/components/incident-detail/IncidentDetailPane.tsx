import type { AppNavigation } from "../../lib/navigation";
import { useUxMode } from "../../lib/uxMode";
import { preferredScrollBehavior } from "../../lib/windowTheme";
import "../../styles/ops-settings.css";
import type { PendingCommand } from "../../types";
import type { Hub } from "../../useHub";
import { DriftSummary } from "../DriftSummary";
import { IconChevronDown } from "../Icons";
import { IncidentEvidenceWindow } from "../IncidentEvidenceWindow";
import { ActionButton, EmptyState, ErrorNotice } from "../Primitives";
import { IncidentCloseModal } from "./IncidentCloseModal";
import { IncidentDiagnosisTab } from "./IncidentDiagnosisTab";
import { IncidentHeaderAndStatus } from "./IncidentHeaderAndStatus";
import { deriveIncidentActionRules, pickDefaultServices } from "./incidentHelpers";
import { IncidentProbeTimeline } from "./IncidentLiveSourceAndProbes";
import { IncidentNotificationAudit } from "./IncidentNotificationAudit";
import { IncidentRepairModal, IncidentRestartModal } from "./IncidentQuickActionModals";
import { IncidentResourcesTab } from "./IncidentResourcesTab";
import { useIncidentDetail, type IncidentListData } from "./useIncidentDetail";

export type { IncidentListData };

export function IncidentDetailPane({
  hub,
  nav,
  list,
  onSelect,
  onRefresh,
  onFilterRelatedGroup,
  route,
  reload,
}: {
  hub: Hub;
  nav: AppNavigation;
  list: IncidentListData;
  onSelect: (id: string) => void;
  onRefresh: () => void;
  onFilterRelatedGroup?: (envName: string, clusterIds: string[]) => void;
  route: string;
  reload: number;
}) {
  const { isExpert } = useUxMode();
  const state = useIncidentDetail({ hub, nav, list, onRefresh, route, reload });
  const {
    detail, progress, setProgressReload, investigation, repairs, envDetailQuery, restarts,
    channelNameMap, repairTaskIds, relatedIncidents, environmentRevision, restartServices,
    canQuickApproveRestart, canRequestOnlyRestart, hasPendingRestart, isMixedRuntime,
    tab, setTab, probesOpen, setProbesOpen, restartOpen, setRestartOpen,
    selectedServices, setSelectedServices, repairOpen, setRepairOpen,
    repairTargetServices, setRepairTargetServices, criteria, setCriteria,
    closeOpen, setCloseOpen, reconcileNotes, setReconcileNotes,
    respondAction, restartAction, repairAction, locks, pendingCommands,
    respond, submitRestartModal, quickStartRepair, retryPending, refreshAllIncidentData,
  } = state;

  const { data, error, refreshError, reload: reloadDetail } = detail;
  if (error && !data) {
    return (
      <div className="ch-detail-pane">
        <div className="ch-detail-scroll">
          <ErrorNotice
            code={error}
            prefix="读取故障详情失败"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadDetail}>重试</button>}
          />
        </div>
      </div>
    );
  }
  if (!data) {
    return (
      <div className="ch-detail-pane">
        <EmptyState title="正在读取故障与诊断信息…" />
      </div>
    );
  }

  const { incident, services } = data;
  const inv = investigation.data;
  const scope = { incident, hub, nav, route, reload };
  const currentRuntime = data.current_runtime ?? null;

  const rules = deriveIncidentActionRules({
    data,
    inv,
    hub,
    list,
    envDetail: envDetailQuery.data,
    restartServices,
    canQuickApproveRestart,
    canRequestOnlyRestart,
    hasPendingRestart,
    isMixedRuntime,
    locks,
  });

  const renderPendingButton = (
    target: PendingCommand | null,
    actionHook: typeof respondAction,
    onOk?: () => void,
  ) => {
    if (!target) return undefined;
    const busy = hub.isBusy(`retry:${target.idempotency_key}`);
    return (
      <ActionButton type="button" size="sm" disabled={busy} onClick={() => { void retryPending(target, actionHook, onOk); }}>
        {busy ? "核对中…" : "核对结果"}
      </ActionButton>
    );
  };

  const scrollToSection = (sectionId: "incident-restarts" | "incident-repair" | "incident-investigation") => {
    setTab("diagnosis");
    requestAnimationFrame(() => {
      document.getElementById(sectionId)?.scrollIntoView({ behavior: preferredScrollBehavior(), block: "start" });
    });
  };

  const handleInvestigationJump = (target: "restarts" | "rollback" | "repair" | "evidence" | "probes") => {
    if (target === "evidence") { setTab("evidence"); return; }
    if (target === "probes") { setTab("probes"); return; }
    if (target === "rollback") { nav.openDeploy(incident.binding_id, "environments"); return; }
    scrollToSection(target === "restarts" ? "incident-restarts" : "incident-repair");
  };

  const defaultRestartServices = pickDefaultServices(services, incident.affected_services);
  const restartDirty = restartOpen && (
    selectedServices.length !== defaultRestartServices.length
    || selectedServices.some(s => !defaultRestartServices.includes(s))
  );
  const repairDirty = repairOpen && (criteria.trim() !== "" || repairTargetServices.length > 0);
  const nextIncident = list.items.find(item => item.previous_id === incident.incident_id);

  return (
    <article className="ch-detail-pane" aria-label="故障详情与处置">
      <IncidentHeaderAndStatus
        data={data}
        nav={nav}
        tab={tab}
        onTabChange={setTab}
        probesOpen={probesOpen}
        onToggleProbes={() => setProbesOpen(v => !v)}
        relatedIncidents={relatedIncidents}
        onSelectIncident={onSelect}
        onFilterRelatedGroup={
          onFilterRelatedGroup && relatedIncidents.length > 0
            ? () => onFilterRelatedGroup(
              incident.environment_id,
              [incident.incident_id, ...relatedIncidents.map(item => item.incident_id)],
            )
            : undefined
        }
        releaseId={rules.releaseId}
        repairTaskIds={repairTaskIds}
        suggested={rules.suggested}
        diagnosisSummary={rules.diagnosisSummary}
        investigationRunning={inv?.run_state === "running" || inv?.run_state === "queued"}
        pendingNotificationsCount={rules.pendingNotificationsCount}
        isOpen={rules.isOpen}
        canAnyRestart={rules.canAnyRestart}
        canQuickApproveRestart={canQuickApproveRestart}
        restartDisabledReason={rules.restartDisabledReason}
        restarting={restartAction.isRunning(locks.quickRestartLockKey)}
        onOpenRestart={() => { restartAction.clearError(); setRestartOpen(true); }}
        canAnyRepair={rules.canAnyRepair}
        canQuickStartRepair={rules.canQuickStartRepair}
        repairDisabledReason={rules.repairDisabledReason}
        startingRepair={repairAction.isRunning(locks.quickRepairLockKey)}
        onTriggerRepair={() => {
          if (rules.canQuickStartRepair) { repairAction.clearError(); setRepairOpen(true); }
          else scrollToSection("incident-repair");
        }}
        canClaim={rules.isOpen && !incident.owner_id}
        claimDisabledReason={rules.claimDisabledReason}
        claiming={respondAction.isRunning(locks.claimLockKey)}
        onClaim={() => { void respond({ action: "claim" }); }}
        closeDisabledReason={rules.closeDisabledReason}
        closing={respondAction.isRunning(locks.closeLockKey)}
        onOpenClose={() => { respondAction.clearError(); setCloseOpen(true); }}
      />

      <div className="ch-detail-scroll">
        {refreshError && (
          <ErrorNotice
            tone="warn"
            code={refreshError}
            prefix="刷新故障详情失败"
            action={<button type="button" className="ch-btn ch-btn-sm" onClick={reloadDetail}>重试</button>}
          />
        )}
        {!closeOpen && respondAction.error && (
          <ErrorNotice
            code={respondAction.error}
            prefix="故障操作失败"
            action={renderPendingButton(pendingCommands.respond, respondAction)}
          />
        )}

        {tab === "diagnosis" && (
          <IncidentDiagnosisTab
            hub={hub}
            nav={nav}
            route={route}
            reload={reload}
            data={data}
            canRequest={list.can_request}
            canQuickStartRepair={rules.canQuickStartRepair}
            releaseMissing={rules.releaseMissing}
            environmentRevision={environmentRevision}
            envDetail={envDetailQuery.data ?? null}
            restartServices={restartServices}
            progress={progress}
            investigation={investigation}
            restarts={restarts}
            repairs={repairs}
            onRetryProgress={() => setProgressReload(n => n + 1)}
            onRefreshAll={refreshAllIncidentData}
            onInvestigationStarted={() => { reloadDetail(); onRefresh(); }}
            onJumpSection={scrollToSection}
            onJumpInvestigationTarget={handleInvestigationJump}
          />
        )}

        {tab === "evidence" && <IncidentEvidenceWindow {...scope} services={services} />}

        {tab === "probes" && (
          <div className="ch-form-stack">
            <IncidentNotificationAudit
              data={data}
              hub={hub}
              nav={nav}
              canRespond={list.can_respond}
              channelNameMap={channelNameMap}
              respondAction={respondAction}
              ackIncidentLockKey={locks.ackIncidentLockKey}
              reconcileNotes={reconcileNotes}
              onNoteChange={(nid, val) => setReconcileNotes(prev => ({ ...prev, [nid]: val }))}
              onAcknowledgeIncident={() => { void respond({ action: "acknowledge" }); }}
              onAcknowledgeNotification={nid => { void respond({ action: "acknowledge", notification_id: nid }); }}
              onReconcileNotification={(nid, resolution, note) => {
                void respond({
                  action: "reconcile_notification",
                  notification_id: nid,
                  resolution,
                  ...(note.trim() ? { note: note.trim() } : {}),
                });
              }}
            />
            {data.drift && (
              <DriftSummary drift={data.drift} title={incident.source === "drift" ? "发现故障时的版本核对" : undefined} />
            )}
            <details className="ch-expert-section" open={isExpert}>
              <summary>
                <span className="ch-row">
                  <span>历史探测采样明细（{data.samples.length} 条）</span>
                  {!isExpert && <span className="ch-code-tag">专家明细</span>}
                </span>
                <IconChevronDown size={14} />
              </summary>
              <div className="ch-expert-section-body">
                <IncidentProbeTimeline data={data} />
              </div>
            </details>
          </div>
        )}

        {tab === "resources" && (
          <IncidentResourcesTab
            hub={hub}
            nav={nav}
            route={route}
            reload={reload}
            data={data}
            nextIncident={nextIncident}
            repairTaskIds={repairTaskIds}
            canApprove={list.can_approve}
            progress={progress}
            onRetryProgress={() => setProgressReload(n => n + 1)}
            onSelectIncident={onSelect}
          />
        )}
      </div>

      <IncidentRestartModal
        open={restartOpen}
        incident={incident}
        restartServices={restartServices}
        selectedServices={selectedServices}
        canQuickApproveRestart={canQuickApproveRestart}
        restarting={restartAction.isRunning(locks.quickRestartLockKey)}
        dirty={restartDirty}
        error={restartAction.error}
        pendingButton={renderPendingButton(pendingCommands.restart, restartAction, () => setRestartOpen(false))}
        onToggleService={name => setSelectedServices(prev => prev.includes(name) ? prev.filter(s => s !== name) : [...prev, name])}
        onSubmit={() => { void submitRestartModal(); }}
        onClose={() => { restartAction.clearError(); setRestartOpen(false); }}
      />

      <IncidentRepairModal
        open={repairOpen}
        incident={incident}
        existingRepairCount={repairTaskIds.length}
        isMixedRuntime={isMixedRuntime}
        currentRuntime={currentRuntime}
        repairTargetServices={repairTargetServices}
        criteria={criteria}
        startingRepair={repairAction.isRunning(locks.quickRepairLockKey)}
        dirty={repairDirty}
        error={repairAction.error}
        pendingButton={renderPendingButton(pendingCommands.repair, repairAction, () => {
          setRepairOpen(false);
          setCriteria("");
          setRepairTargetServices([]);
        })}
        onToggleService={name => setRepairTargetServices(prev => prev.includes(name) ? prev.filter(s => s !== name) : [...prev, name])}
        onCriteriaChange={setCriteria}
        onSubmit={() => { void quickStartRepair(); }}
        onClose={() => {
          repairAction.clearError();
          setRepairOpen(false);
          setCriteria("");
          setRepairTargetServices([]);
        }}
      />

      <IncidentCloseModal
        open={closeOpen}
        data={data}
        closing={respondAction.isRunning(locks.closeLockKey)}
        error={respondAction.error}
        pendingButton={renderPendingButton(pendingCommands.respond, respondAction, () => setCloseOpen(false))}
        onConfirm={note => {
          void respond({ action: "close", ...(note ? { note } : {}) });
        }}
        onClose={() => {
          respondAction.clearError();
          setCloseOpen(false);
        }}
      />
    </article>
  );
}
