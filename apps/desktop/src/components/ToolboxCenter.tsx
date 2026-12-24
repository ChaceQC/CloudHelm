import { lazy, Suspense, type ComponentType } from "react";
import type {
  AppNavigation, MergeQueueJumpTarget, OperationJumpTarget, ToolboxTab,
} from "../lib/navigation";
import type { DeliverySummaryItem } from "../types";
import type { Hub } from "../useHub";
import type { DeliveryCreateKind } from "./CreateDeliveryModal";
import {
  IconActivity, IconGitMerge, IconPackage, IconPlan, IconSearch, IconServer,
} from "./Icons";
import { ObjectListPane, PlanListPane, type ObjectFilter, type PlanFilter } from "./ListPanes";
import { EmptyState } from "./Primitives";

const MergeQueuePanel = lazy(() => import("../MergeQueuePanel").then(m => ({ default: m.MergeQueuePanel })));
const ObjectPanel = lazy(() => import("../ObjectPanel").then(m => ({ default: m.ObjectPanel })));
const PlanPanel = lazy(() => import("../PlanPanel").then(m => ({ default: m.PlanPanel })));
const RemoteTargetsPanel = lazy(() => import("../RemoteTargetsPanel").then(m => ({ default: m.RemoteTargetsPanel })));
const OperationPanel = lazy(() => import("../OperationPanel").then(m => ({ default: m.OperationPanel })));
const EventsPanel = lazy(() => import("../EventsPanel").then(m => ({ default: m.EventsPanel })));

interface ToolboxNavItem {
  key: ToolboxTab;
  label: string;
  hint: string;
  icon: ComponentType<{ size?: number }>;
}

const TOOLBOX_ITEMS: ToolboxNavItem[] = [
  { key: "merge_queue", label: "合并队列", hint: "排查候选代码集成、冲突与合入记录", icon: IconGitMerge },
  { key: "delivery", label: "交付对象", hint: "查看 Release、环境配置修订与环境绑定", icon: IconPackage },
  { key: "plans", label: "历史部署计划", hint: "查看历史部署计划、规格对比与执行步骤", icon: IconPlan },
  { key: "targets", label: "远端节点与隧道", hint: "SSH 引导节点、重连隧道与维护交还", icon: IconServer },
  { key: "operations", label: "操作核对", hint: "按操作 ID 核对构建、工作区、开发环境或部署结果", icon: IconSearch },
  { key: "events", label: "业务事件", hint: "全屏查看当前项目实时同步事件流", icon: IconActivity },
];

const FALLBACK = (
  <div className="ch-single-pane">
    <EmptyState title="正在加载排障视图…" />
  </div>
);

export function ToolboxCenter({
  hub,
  scopeKey,
  tab,
  onSelectTab,
  nav,
  mergeJump,
  plans,
  filteredPlans,
  pendingPlanCount,
  selectedPlanId,
  planSearch,
  planFilter,
  onPlanSearch,
  onPlanFilter,
  onSelectPlan,
  objects,
  filteredObjects,
  selectedObject,
  objSearch,
  objFilter,
  onObjSearch,
  onObjFilter,
  onSelectObject,
  selectedTaskId,
  opJump,
  onOpenDeliveryModal,
  onOpenPlanModal,
}: {
  hub: Hub;
  scopeKey: string;
  tab: ToolboxTab;
  onSelectTab: (tab: ToolboxTab) => void;
  nav: AppNavigation;
  mergeJump: MergeQueueJumpTarget | null;
  plans: DeliverySummaryItem[];
  filteredPlans: DeliverySummaryItem[];
  pendingPlanCount: number;
  selectedPlanId: string;
  planSearch: string;
  planFilter: PlanFilter;
  onPlanSearch: (v: string) => void;
  onPlanFilter: (v: PlanFilter) => void;
  onSelectPlan: (id: string) => void;
  objects: DeliverySummaryItem[];
  filteredObjects: DeliverySummaryItem[];
  selectedObject: DeliverySummaryItem | undefined;
  objSearch: string;
  objFilter: ObjectFilter;
  onObjSearch: (v: string) => void;
  onObjFilter: (v: ObjectFilter) => void;
  onSelectObject: (id: string) => void;
  selectedTaskId: string;
  opJump: OperationJumpTarget | null;
  onOpenDeliveryModal: (modal: {
    kind: DeliveryCreateKind;
    bindingId?: string;
    target?: { targetId: string; installationId: string };
  }) => void;
  onOpenPlanModal: (modal: { bindingId?: string }) => void;
}) {
  const activeItem = TOOLBOX_ITEMS.find(item => item.key === tab) ?? TOOLBOX_ITEMS[0];

  return (
    <div className="ch-toolbox-layout">
      <div className="ch-toolbox-header">
        <div className="ch-toolbox-tabs" role="tablist" aria-label="排障工具箱子页">
          {TOOLBOX_ITEMS.map(item => {
            const Icon = item.icon;
            const active = tab === item.key;
            return (
              <button
                key={item.key}
                type="button"
                role="tab"
                aria-selected={active}
                className={`ch-toolbox-tab ${active ? "active" : ""}`}
                title={item.hint}
                onClick={() => onSelectTab(item.key)}
              >
                <Icon size={13} />
                <span>{item.label}</span>
              </button>
            );
          })}
        </div>
        <span className="ch-muted ch-toolbox-hint">{activeItem.hint}</span>
      </div>

      <div className="ch-center-content">
        <Suspense fallback={FALLBACK}>
          {tab === "merge_queue" ? (
            <MergeQueuePanel key={scopeKey} hub={hub} jumpTarget={mergeJump} nav={nav} />
          ) : tab === "delivery" ? (
            <div className="ch-split">
              <ObjectListPane
                hub={hub}
                allCount={objects.length}
                objects={filteredObjects}
                selectedId={selectedObject?.object_id}
                search={objSearch}
                filter={objFilter}
                onSearch={onObjSearch}
                onFilter={onObjFilter}
                onSelect={onSelectObject}
                onCreate={() => onOpenDeliveryModal({
                  kind: objFilter === "environment"
                    ? "environment"
                    : objFilter === "configuration"
                      ? "configuration"
                      : "release",
                })}
              />
              <ObjectPanel
                key={JSON.stringify([scopeKey, selectedObject?.object_id])}
                hub={hub}
                object={selectedObject}
                nav={nav}
                onCreateConfigForEnv={bindingId => onOpenDeliveryModal({ kind: "configuration", bindingId })}
                onCreatePlanForEnv={bindingId => onOpenPlanModal({ bindingId })}
              />
            </div>
          ) : tab === "plans" ? (
            <div className="ch-split">
              <PlanListPane
                hub={hub}
                allCount={plans.length}
                pendingCount={pendingPlanCount}
                plans={filteredPlans}
                selectedId={selectedPlanId}
                search={planSearch}
                filter={planFilter}
                onSearch={onPlanSearch}
                onFilter={onPlanFilter}
                onSelect={onSelectPlan}
                onCreate={() => onOpenPlanModal({})}
              />
              <PlanPanel key={`${scopeKey}/${selectedPlanId}`} hub={hub} planId={selectedPlanId} nav={nav} />
            </div>
          ) : tab === "targets" ? (
            <RemoteTargetsPanel
              key={scopeKey}
              hub={hub}
              nav={nav}
              onCreateEnvForTarget={target => onOpenDeliveryModal({
                kind: "environment",
                target: { targetId: target.target_id, installationId: target.installation_id },
              })}
            />
          ) : tab === "operations" ? (
            <OperationPanel key={scopeKey} hub={hub} taskId={selectedTaskId} jumpTarget={opJump} nav={nav} />
          ) : (
            <EventsPanel key={scopeKey} hub={hub} nav={nav} />
          )}
        </Suspense>
      </div>
    </div>
  );
}
