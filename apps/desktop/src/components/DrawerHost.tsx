import { useEffect, type ComponentType } from "react";
import type { AppNavigation, DrawerRequest } from "../lib/navigation";
import type { Hub } from "../useHub";
import {
  DiffDrawerBody, EventsDrawerBody, PermissionsDrawerBody, ReleasesDrawerBody,
} from "./DrawerContents";
import { OperationDrawerBody } from "./OperationDrawerBody";
import {
  IconActivity, IconArrowUpRight, IconCheck, IconClose, IconCode, IconPackage, IconSearch,
} from "./Icons";

const DRAWER_META: Record<DrawerRequest["kind"], { title: string; icon: ComponentType<{ size?: number }>; wide?: boolean }> = {
  operation: { title: "操作状态核对", icon: IconSearch },
  events: { title: "业务事件流", icon: IconActivity },
  diff: { title: "代码差异查看", icon: IconCode, wide: true },
  releases: { title: "已打包版本 (Release)", icon: IconPackage },
  permissions: { title: "当前项目权限明细", icon: IconCheck },
};

export function DrawerHost({
  drawer,
  hub,
  selectedTaskId,
  nav,
  onClose,
}: {
  drawer: DrawerRequest | null;
  hub: Hub;
  selectedTaskId: string;
  nav: AppNavigation;
  onClose: () => void;
}) {
  useEffect(() => {
    if (!drawer) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [drawer, onClose]);

  if (!drawer) return null;

  const meta = DRAWER_META[drawer.kind];
  const Icon = meta.icon;
  const title = drawer.kind === "diff" && drawer.title ? drawer.title : meta.title;

  return (
    <div
      className="ch-drawer-backdrop"
      role="dialog"
      aria-modal="true"
      aria-label={title}
      onClick={e => { if (e.target === e.currentTarget) onClose(); }}
    >
      <div className={`ch-drawer ${meta.wide ? "ch-drawer-wide" : ""}`}>
        <div className="ch-modal-head">
          <div style={{ display: "flex", alignItems: "center", gap: 8, minWidth: 0 }}>
            <Icon size={16} />
            <h2 className="ch-modal-title" style={{ overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
              {title}
            </h2>
          </div>
          <div style={{ display: "flex", alignItems: "center", gap: 6, flexShrink: 0 }}>
            {drawer.kind === "operation" && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => {
                  nav.openOperation(drawer.target, { fullPage: true });
                  onClose();
                }}
                title="在排障工具箱中全屏查看与保留查询历史"
              >
                <IconArrowUpRight size={12} />
                <span>全屏核对</span>
              </button>
            )}
            {drawer.kind === "events" && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => {
                  nav.openToolbox("events");
                  onClose();
                }}
              >
                <IconArrowUpRight size={12} />
                <span>在排障工具箱打开</span>
              </button>
            )}
            {drawer.kind === "releases" && (
              <button
                type="button"
                className="ch-btn ch-btn-sm"
                onClick={() => {
                  nav.openToolbox("delivery");
                  onClose();
                }}
              >
                <IconArrowUpRight size={12} />
                <span>全部交付对象</span>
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
              onClick={onClose}
              aria-label={`关闭${title}`}
            >
              <IconClose size={15} />
            </button>
          </div>
        </div>

        <div className="ch-modal-body">
          {drawer.kind === "operation" ? (
            <OperationDrawerBody
              hub={hub}
              target={drawer.target}
              defaultTaskId={selectedTaskId}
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
            />
          ) : drawer.kind === "releases" ? (
            <ReleasesDrawerBody hub={hub} nav={nav} onClose={onClose} />
          ) : (
            <PermissionsDrawerBody hub={hub} />
          )}
        </div>
      </div>
    </div>
  );
}
