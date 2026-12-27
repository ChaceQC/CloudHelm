import "../../styles/deploy.css";
import type { NotificationOverviewView } from "../../types";
import type { Hub } from "../../useHub";
import { NotificationChannelModal } from "./NotificationChannelModal";
import { NotificationChannelsSection } from "./NotificationChannelsSection";
import { NotificationPolicyForm } from "./NotificationPolicyForm";
import { useNotificationPolicy } from "./useNotificationPolicy";

export type NotificationOverview = NotificationOverviewView;

export function NotificationPolicy({
  hub,
  route,
  bindingId,
  data,
  onChanged,
}: {
  hub: Hub;
  route: string;
  bindingId?: string;
  data: NotificationOverviewView;
  onChanged?: () => void;
}) {
  const state = useNotificationPolicy({ hub, route, bindingId, data, onChanged });

  return (
    <div className="ch-form-stack">
      <NotificationChannelsSection
        hub={hub}
        channels={state.channels}
        channelsConfigured={state.channelsConfigured}
        canManage={data.can_manage}
        queryError={state.channelsQuery.error}
        refreshError={state.channelsQuery.refreshError}
        onReload={state.channelsQuery.reload}
        testingId={state.testingId}
        testResults={state.testResults}
        testErrors={state.testErrors}
        deletingChannel={state.deletingChannel}
        deletingBusy={state.deletingBusy}
        onOpenCreate={state.openCreateModal}
        onOpenEdit={state.openEditModal}
        onSendTest={state.sendTest}
        onRequestDelete={state.setDeletingChannel}
        onCancelDelete={() => state.setDeletingChannel(null)}
        onConfirmDelete={state.deleteChannel}
      />

      <NotificationPolicyForm
        hub={hub}
        policy={data.policy}
        channels={state.channels}
        channelsConfigured={state.channelsConfigured}
        members={state.members}
        canManage={data.can_manage}
        saving={state.savingPolicy}
        displayRecipient={state.displayRecipient}
        onSavePolicy={state.savePolicy}
      />

      {data.can_manage && (
        <NotificationChannelModal
          open={state.modalOpen}
          hub={hub}
          editingChannel={state.editingChannel}
          onSave={state.saveChannel}
          onClose={state.closeChannelModal}
        />
      )}
    </div>
  );
}
