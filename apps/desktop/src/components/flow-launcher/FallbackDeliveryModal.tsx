import type { AppNavigation } from "../../lib/navigation";
import { useScopedQuery } from "../../lib/useScopedQuery";
import type { DeliveryProgress as DeliveryProgressData } from "../../types";
import type { Hub } from "../../useHub";
import { DeliveryProgress } from "../DeliveryProgress";
import { ModalShell } from "../ModalShell";
import { ErrorNotice } from "../Primitives";

export interface FallbackDeliveryModalProps {
  hub: Hub;
  deliveryId: string;
  nav?: AppNavigation | null;
  onSelectDelivery: (deliveryId: string) => void;
  onClose: () => void;
}

const NOOP = () => {};

export function FallbackDeliveryModal({
  hub,
  deliveryId,
  nav,
  onSelectDelivery,
  onClose,
}: FallbackDeliveryModalProps) {
  const projectId = hub.project?.project_id ?? "";
  const route = projectId && deliveryId
    ? `/api/projects/${encodeURIComponent(projectId)}/deliveries/${encodeURIComponent(deliveryId)}`
    : undefined;

  const query = useScopedQuery<DeliveryProgressData>({
    hub,
    route,
    enabled: Boolean(route),
    resetKey: `${hub.generation ?? ""}\0${projectId}\0fallback-deliv\0${deliveryId}`,
    deps: [hub.domainRevs.deliveries, hub.domainRevs.deployments, hub.domainRevs.releases],
  });

  if (!deliveryId) return null;

  const fallbackNav: AppNavigation = nav ?? {
    goPage: NOOP,
    openSettings: NOOP,
    openTasksTab: NOOP,
    openTask: NOOP,
    openVerification: NOOP,
    openMergeQueue: NOOP,
    openActions: NOOP,
    openDeploy: NOOP,
    openTargets: NOOP,
    openIncident: NOOP,
    openPlan: NOOP,
    openRelease: NOOP,
    openDelivery: onSelectDelivery,
    openObject: NOOP,
    openOperation: NOOP,
    openDrawer: NOOP,
  };

  return (
    <ModalShell open size="xl" closeOnBackdrop title="交付进度" onClose={onClose}>
      {query.data ? (
        <DeliveryProgress
          hub={hub}
          delivery={query.data}
          nav={fallbackNav}
          mode="drawer"
          onRefresh={query.reload}
          onCloseDrawer={onClose}
        />
      ) : query.error ? (
        <ErrorNotice code={query.error} prefix="读取交付进度失败" />
      ) : (
        <p className="ch-muted">正在加载交付进度…</p>
      )}
    </ModalShell>
  );
}
