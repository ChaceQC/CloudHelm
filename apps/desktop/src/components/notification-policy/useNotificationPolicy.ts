import { useCallback, useMemo, useState } from "react";
import { sessionChanged } from "../../api";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type {
  NotificationChannelListView,
  NotificationChannelView,
  NotificationOverviewView,
  NotificationSettings,
  NotificationTestResult,
  RoleBindingPage,
} from "../../types";
import type { Hub } from "../../useHub";
import {
  extractBindingId,
  extractProjectId,
  formatMemberLabel,
  resolveNotificationError,
  type MemberOption,
} from "./notificationUtils";

export { resolveNotificationError };

export function useNotificationPolicy({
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
  const channelsRoute = route.replace(/\/notification-policy$/, "/notification-channels");
  const effectiveBindingId = bindingId || extractBindingId(route);
  const projectId = hub.project?.project_id || extractProjectId(route);
  const envRev = effectiveBindingId
    ? ((hub.domainRevs.environmentById[effectiveBindingId] ?? 0) + hub.domainRevs.environments)
    : hub.domainRevs.environments;

  const channelsQuery = useScopedQuery<NotificationChannelListView>({
    hub,
    route: channelsRoute,
    enabled: Boolean(channelsRoute),
    resetKey: `${hub.generation ?? ""}\0${channelsRoute}`,
    deps: [envRev, hub.domainRevs.incidents],
  });

  const membersQuery = useScopedQuery<RoleBindingPage>({
    hub,
    enabled: Boolean(projectId),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0role-bindings`,
    deps: [hub.domainRevs.project],
    fetcher: async isCurrent => {
      try {
        return await hub.query<RoleBindingPage>(
          `/api/projects/${encodeURIComponent(projectId)}/role-bindings?limit=100`,
          isCurrent,
        );
      } catch {
        return { items: [], next_cursor: null };
      }
    },
  });

  const channels = channelsQuery.data?.items ?? data.channels ?? [];
  const members = useMemo<MemberOption[]>(() => {
    const map = new Map<string, MemberOption>();
    if (hub.identity?.user_id) {
      map.set(hub.identity.user_id, {
        userId: hub.identity.user_id,
        displayName: hub.identity.display_name || hub.identity.user_id,
      });
    }
    const ownerId = hub.project?.owner_user_id;
    if (ownerId && !map.has(ownerId)) {
      map.set(ownerId, { userId: ownerId, displayName: ownerId });
    }
    for (const item of membersQuery.data?.items ?? []) {
      if (item.revoked || !item.user_id) continue;
      const existing = map.get(item.user_id);
      const displayName = item.display_name?.trim() || existing?.displayName || item.user_id;
      map.set(item.user_id, { userId: item.user_id, displayName });
    }
    return Array.from(map.values()).sort((a, b) => a.displayName.localeCompare(b.displayName));
  }, [hub.identity?.user_id, hub.identity?.display_name, hub.project?.owner_user_id, membersQuery.data?.items]);

  const memberById = useMemo(() => new Map(members.map(m => [m.userId, m])), [members]);
  const displayRecipient = useCallback(
    (userId: string) => {
      const found = memberById.get(userId);
      return found ? formatMemberLabel(found) : userId;
    },
    [memberById],
  );

  const [modalOpen, setModalOpen] = useState(false);
  const [editingChannel, setEditingChannel] = useState<NotificationChannelView | null>(null);
  const [deletingChannel, setDeletingChannel] = useState<NotificationChannelView | null>(null);
  const [testingId, setTestingId] = useState("");
  const [testResults, setTestResults] = useState<Record<string, NotificationTestResult>>({});
  const [testErrors, setTestErrors] = useState<Record<string, unknown>>({});
  const [savingPolicy, setSavingPolicy] = useState(false);
  const [deletingBusy, setDeletingBusy] = useState(false);

  const channelsConfigured = channels.some(ch => ch.enabled) || Boolean(data.channels_configured);

  const openCreateModal = useCallback(() => {
    setEditingChannel(null);
    setModalOpen(true);
  }, []);

  const openEditModal = useCallback((channel: NotificationChannelView) => {
    setEditingChannel(channel);
    setModalOpen(true);
  }, []);

  const closeChannelModal = useCallback(() => {
    setModalOpen(false);
    setEditingChannel(null);
  }, []);

  const saveChannel = useCallback(async (
    payload: Record<string, unknown>,
    targetChannel: NotificationChannelView | null,
  ): Promise<{ ok: boolean; error?: unknown }> => {
    try {
      // 走密文提交通道，确保渠道密钥不写入本地命令日志。
      const created = await hub.submitSecret<NotificationChannelView>(channelsRoute, payload);

      if (targetChannel) {
        const oldId = targetChannel.channel_id;
        const policySettings = data.policy?.settings;
        if (policySettings?.channel_ids.includes(oldId)) {
          const nextChannelIds = [...new Set(
            policySettings.channel_ids.map(id => (id === oldId ? created.channel_id : id)),
          )];
          const policyOutcome = await hub.command(
            route,
            { ...policySettings, channel_ids: nextChannelIds } as unknown as Record<string, unknown>,
            "POST",
            { lockKey: `env:${effectiveBindingId || "unknown"}:notification-policy`, suppressErrorToast: true },
          );
          if (!policyOutcome.ok) {
            channelsQuery.reload();
            onChanged?.();
            return { ok: false, error: policyOutcome.receipt?.result ?? policyOutcome.error ?? "更新通知策略绑定失败，旧渠道已保留。" };
          }
        }

        const deleteOutcome = await hub.command(
          `${channelsRoute}/${encodeURIComponent(oldId)}/delete`,
          {},
          "POST",
          {
            lockKey: `env:${effectiveBindingId || "unknown"}:notification-channel:${oldId}:delete`,
            suppressErrorToast: true,
          },
        );
        if (!deleteOutcome.ok) {
          channelsQuery.reload();
          onChanged?.();
          return { ok: false, error: deleteOutcome.receipt?.result ?? deleteOutcome.error ?? "新渠道已保存，但删除旧渠道失败，请手动清理旧渠道。" };
        }
      }

      channelsQuery.reload();
      onChanged?.();
      return { ok: true };
    } catch (reason) {
      return { ok: false, error: reason };
    }
  }, [hub, channelsRoute, data.policy?.settings, route, effectiveBindingId, channelsQuery.reload, onChanged]);

  const sendTest = useCallback(async (ch: NotificationChannelView) => {
    setTestErrors(prev => {
      if (!(ch.channel_id in prev)) return prev;
      const next = { ...prev };
      delete next[ch.channel_id];
      return next;
    });
    setTestingId(ch.channel_id);
    try {
      const result = await hub.postRead<NotificationTestResult>(
        `${channelsRoute}/${encodeURIComponent(ch.channel_id)}/test`,
        {},
      );
      setTestResults(prev => ({ ...prev, [ch.channel_id]: result }));
    } catch (reason) {
      if (!sessionChanged(reason)) {
        setTestErrors(prev => ({ ...prev, [ch.channel_id]: reason }));
      }
    } finally {
      setTestingId("");
    }
  }, [hub, channelsRoute]);

  const deleteChannel = useCallback(async (ch: NotificationChannelView): Promise<{ ok: boolean; error?: unknown }> => {
    const lockKey = `env:${effectiveBindingId || "unknown"}:notification-channel:${ch.channel_id}:delete`;
    setDeletingBusy(true);
    try {
      const outcome = await hub.command(
        `${channelsRoute}/${encodeURIComponent(ch.channel_id)}/delete`,
        {},
        "POST",
        { lockKey, suppressErrorToast: true },
      );
      if (outcome.ok) {
        setDeletingChannel(null);
        channelsQuery.reload();
        onChanged?.();
        return { ok: true };
      }
      return { ok: false, error: outcome.receipt?.result ?? outcome.error ?? "删除告警渠道失败" };
    } finally {
      setDeletingBusy(false);
    }
  }, [effectiveBindingId, hub, channelsRoute, channelsQuery.reload, onChanged]);

  const savePolicy = useCallback(async (
    settings: NotificationSettings,
  ): Promise<{ ok: boolean; error?: unknown }> => {
    const lockKey = `env:${effectiveBindingId || "unknown"}:notification-policy`;
    setSavingPolicy(true);
    try {
      const outcome = await hub.command(
        route,
        settings as unknown as Record<string, unknown>,
        "POST",
        { lockKey, suppressErrorToast: true },
      );
      if (outcome.ok) {
        onChanged?.();
        return { ok: true };
      }
      return { ok: false, error: outcome.receipt?.result ?? outcome.error ?? "保存通知策略失败" };
    } finally {
      setSavingPolicy(false);
    }
  }, [effectiveBindingId, hub, route, onChanged]);

  return {
    channelsQuery,
    channels,
    members,
    channelsConfigured,
    displayRecipient,
    modalOpen,
    editingChannel,
    openCreateModal,
    openEditModal,
    closeChannelModal,
    deletingChannel,
    setDeletingChannel,
    deletingBusy,
    testingId,
    testResults,
    testErrors,
    savingPolicy,
    saveChannel,
    sendTest,
    deleteChannel,
    savePolicy,
  };
}
