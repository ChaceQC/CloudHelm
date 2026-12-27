import type { ReactNode } from "react";
import type { AgentSummary } from "../../hub-contract.generated";
import { shortenId, workItemName } from "../../lib/format";
import type { AppNavigation } from "../../lib/navigation";
import type { Task, WorkItem } from "../../types";
import type { Hub } from "../../useHub";
import { ConfirmDialog } from "../ConfirmDialog";
import { IconFolder } from "../Icons";
import { ModalShell } from "../ModalShell";
import { Callout, ErrorNotice } from "../Primitives";
import { WorkItemAcceptModal } from "../WorkItemAcceptModal";
import { WorkspaceControlDrawer } from "../WorkspaceControlDrawer";

export function TaskModals({
  hub,
  task,
  nav,
  version,
  workspaceItems,
  activeWorkspaceItem,
  takeoverOpen,
  onCloseTakeover,
  onSelectWorkspaceItem,
  onRefreshProgress,
  confirmCancel,
  cancelling,
  cancelReason,
  setCancelReason,
  cancelError,
  cancelRetryAction,
  onCloseCancel,
  onConfirmCancel,
  confirmDelete,
  deleting,
  deleteError,
  deleteRetryAction,
  onCloseDelete,
  onConfirmDelete,
  acceptingItem,
  onCloseAcceptingItem,
}: {
  hub: Hub;
  task: Task;
  nav: AppNavigation;
  version: {
    expected_version: number;
    expected_control_revision: number;
    expected_input_validity_revision: number;
  };
  workspaceItems: NonNullable<AgentSummary["work_items"]>;
  activeWorkspaceItem: NonNullable<AgentSummary["work_items"]>[number] | null;
  takeoverOpen: boolean;
  onCloseTakeover: () => void;
  onSelectWorkspaceItem: (workItemId: string) => void;
  onRefreshProgress: () => void;
  confirmCancel: boolean;
  cancelling: boolean;
  cancelReason: string;
  setCancelReason: (value: string) => void;
  cancelError: string;
  cancelRetryAction?: ReactNode;
  onCloseCancel: () => void;
  onConfirmCancel: () => void;
  confirmDelete: boolean;
  deleting: boolean;
  deleteError: string;
  deleteRetryAction?: ReactNode;
  onCloseDelete: () => void;
  onConfirmDelete: () => void;
  acceptingItem: WorkItem | null;
  onCloseAcceptingItem: () => void;
}) {
  return (
    <>
      <ModalShell
        open={takeoverOpen}
        title={
          <>
            <IconFolder size={16} />
            <span>人工接管与工作区控制</span>
          </>
        }
        size="xl"
        closeOnBackdrop
        onClose={onCloseTakeover}
      >
        {workspaceItems.length > 1 && (
          <div className="ch-workspace-modal-tabs">
            <span className="ch-muted">选择要接管的工作项：</span>
            <div className="ch-filter-chips" role="tablist" aria-label="选择工作区">
              {workspaceItems.map(item => {
                const work = task.work_items.find(w => w.work_item_id === item.work_item_id);
                const label = work?.assignment ? workItemName(work.assignment.key) : shortenId(item.work_item_id, 6, 4);
                const selected = activeWorkspaceItem?.work_item_id === item.work_item_id;
                return (
                  <button
                    key={item.work_item_id}
                    type="button"
                    role="tab"
                    aria-selected={selected}
                    className={`ch-filter-chip ${selected ? "active" : ""}`}
                    onClick={() => onSelectWorkspaceItem(item.work_item_id)}
                  >
                    {label}
                  </button>
                );
              })}
            </div>
          </div>
        )}
        {activeWorkspaceItem ? (
          <WorkspaceControlDrawer
            key={activeWorkspaceItem.workspace_id}
            hub={hub}
            task={task}
            nav={nav}
            version={version}
            item={activeWorkspaceItem}
            onRefresh={onRefreshProgress}
          />
        ) : (
          <Callout tone="info">开发会话准备好工作区后，即可在这里接管并编辑文件。</Callout>
        )}
      </ModalShell>

      <ConfirmDialog
        open={confirmCancel}
        title="确认取消此任务？"
        confirmLabel="确认取消"
        busy={cancelling}
        description={
          <div className="ch-form-stack">
            <p className="ch-task-dialog-text">
              进行中的步骤会停止，已改动的代码会保留。
            </p>
            <label className="ch-field">
              <span className="ch-field-label">取消原因</span>
              <input
                className="ch-input"
                value={cancelReason}
                maxLength={160}
                disabled={cancelling}
                onChange={e => setCancelReason(e.target.value)}
                placeholder="例如：需求变更，改用新方案"
              />
            </label>
            {cancelError && (
              <ErrorNotice code={cancelError} prefix="取消任务失败" action={cancelRetryAction} />
            )}
          </div>
        }
        onCancel={onCloseCancel}
        onConfirm={onConfirmCancel}
      />

      <ConfirmDialog
        open={confirmDelete}
        title="确认删除此任务？"
        confirmLabel="确认删除"
        busy={deleting}
        description={
          <div className="ch-form-stack">
            <p className="ch-task-dialog-text">
              确定删除 <strong>{task.declaration.title}</strong>？删除后无法恢复。
            </p>
            {deleteError && (
              <ErrorNotice code={deleteError} prefix="删除任务失败" action={deleteRetryAction} />
            )}
          </div>
        }
        onCancel={onCloseDelete}
        onConfirm={onConfirmDelete}
      />

      {acceptingItem && (
        <WorkItemAcceptModal
          hub={hub}
          task={task}
          workItem={acceptingItem}
          close={onCloseAcceptingItem}
        />
      )}
    </>
  );
}
