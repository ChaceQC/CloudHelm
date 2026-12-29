import { lazy, Suspense, useRef, type ComponentType } from "react";
import type { AppNavigation, DrawerRequest } from "../lib/navigation";
import type { Hub } from "../useHub";
import {
  DeliveryDrawerBody, DiffDrawerBody, EventsDrawerBody, ObjectDrawerBody, PermissionsDrawerBody,
  ReleaseDrawerBody, ReleasesDrawerBody,
} from "./DrawerContents";
import { OperationDrawerBody } from "./OperationDrawerBody";
import {
  IconActivity, IconArrowUpRight, IconCheck, IconClose, IconCode, IconPackage, IconPlan, IconRocket, IconSearch,
} from "./Icons";
import { useBackdropGuard, useFocusTrap, useOverlayLayer } from "./ModalShell";
import { EmptyState } from "./Primitives";
import { useResizableWidth } from "./ResizablePane";

const PlanPanel = lazy(() => import("../PlanPanel").then(m => ({ default: m.PlanPanel })));

const DRAWER_META: Record<DrawerRequest["kind"], { title: string; icon: ComponentType<{ size?: number }>; wide?: boolean }> = {
  operation: { title: "操作状态核对", icon: IconSearch },
  events: { title: "业务事件流", icon: IconActivity },
  diff: { title: "代码差异", icon: IconCode, wide: true },
  releases: { title: "已打包版本", icon: IconPackage },
  release: { title: "版本详情", icon: IconPackage, wide: true },
  plan: { title: "部署计划详情", icon: IconPlan, wide: true },
  delivery: { title: "全流程交付进度", icon: IconRocket, wide: true },
  object: { title: "对象详情", icon: IconPackage },
  permissions: { title: "当前项目权限明细", icon: IconCheck },
};

export function DrawerHost({
  drawer,
  hub,
  nav,
  onClose,
}: {
  drawer: DrawerRequest | null;
  hub: Hub;
  nav: AppNavigation;
  onClose: () => void;
}) {
  const drawerRef = useRef<HTMLDivElement | null>(null);
  const meta = drawer ? DRAWER_META[drawer.kind] : null;
  const isOpen = Boolean(drawer && meta);
  const layerId = useOverlayLayer(isOpen, onClose);
  useFocusTrap(isOpen, drawerRef, layerId);
  const backdrop = useBackdropGuard(onClose, isOpen);
  const isWide = Boolean(meta?.wide);
  const { width, handleProps } = useResizableWidth(
    isWide
      ? {
          storageKey: "cloudhelm-width-drawer-wide",
          defaultWidth: 860,
          minWidth: 520,
          maxWidth: 1280,
          side: "left",
        }
      : {
          storageKey: "cloudhelm-width-drawer",
          defaultWidth: 480,
          minWidth: 360,
          maxWidth: 900,
          side: "left",
        },
  );

  if (!drawer || !meta) return null;

  const Icon = meta.icon;
  const title = drawer.kind === "diff" && drawer.title ? drawer.title : meta.title;

  return (
    <div
      className="ch-drawer-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onMouseDown={backdrop.onMouseDown}
      onMouseUp={backdrop.onMouseUp}
    >
      <div
        ref={drawerRef}
        tabIndex={-1}
        className={`ch-drawer ch-resizable-pane ${meta.wide ? "ch-drawer-wide" : ""}`}
        style={{ width: `min(${width}px, 94vw)` }}
      >
        <div className="ch-modal-head">
          <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
            <Icon size={16} />
            <h2 className="ch-modal-title" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {title}
            </h2>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
            {(drawer.kind === "releases" || drawer.kind === "release") && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => {
                  nav.openDeploy(undefined, "releases");
                  onClose();
                }}
              >
                <IconArrowUpRight size={12} />
                <span>打开版本库</span>
              </button>
            )}
            {drawer.kind === "permissions" && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => {
                  nav.openSettings("members");
                  onClose();
                }}
              >
                <IconArrowUpRight size={12} />
                <span>成员与权限</span>
              </button>
            )}
            <button
              type="button"
              className="ch-btn ch-btn-ghost ch-btn-icon"
              data-modal-close="1"
              onClick={onClose}
              aria-label={`关闭${title}`}
            >
              <IconClose size={15} />
            </button>
          </div>
        </div>

        <div className={`ch-modal-body ${drawer.kind === "plan" ? "ch-drawer-body-flush" : ""}`}>
          {drawer.kind === "operation" ? (
            <OperationDrawerBody
              hub={hub}
              target={drawer.target}
              nav={nav}
              onClose={onClose}
            />
          ) : drawer.kind === "events" ? (
            <EventsDrawerBody hub={hub} nav={nav} onClose={onClose} />
          ) : drawer.kind === "diff" ? (
            <DiffDrawerBody
              hub={hub}
              initialDiff={drawer.diff}
              taskId={drawer.taskId}
              workItemId={drawer.workItemId}
              title={drawer.title}
              focusPath={drawer.focusPath}
            />
          ) : drawer.kind === "releases" ? (
            <ReleasesDrawerBody hub={hub} nav={nav} onClose={onClose} />
          ) : drawer.kind === "release" ? (
            <ReleaseDrawerBody hub={hub} releaseId={drawer.releaseId} nav={nav} />
          ) : drawer.kind === "plan" ? (
            <Suspense fallback={<EmptyState title="正在加载部署计划…" />}>
              <PlanPanel key={drawer.planId} hub={hub} planId={drawer.planId} nav={nav} />
            </Suspense>
          ) : drawer.kind === "delivery" ? (
            <DeliveryDrawerBody
              key={drawer.deliveryId}
              hub={hub}
              deliveryId={drawer.deliveryId}
              nav={nav}
              onClose={onClose}
            />
          ) : drawer.kind === "object" ? (
            <ObjectDrawerBody hub={hub} objectId={drawer.objectId} objectKind={drawer.objectKind} nav={nav} />
          ) : (
            <PermissionsDrawerBody hub={hub} />
          )}
        </div>
        <div {...handleProps} aria-label={`调整${title}宽度`} />
      </div>
    </div>
  );
}
