import type { IncidentView } from "../../types";

/** 判定同环境并发关联故障的时间窗口（5 分钟）。 */
export const CORRELATION_WINDOW_MS = 5 * 60 * 1000;

export const PROBE_INCIDENT_SOURCES = new Set<IncidentView["source"]>([
  "internal_http",
  "external_http",
  "internal_tcp",
  "external_tcp",
]);

export interface IncidentCorrelationInfo {
  /** 同环境 5 分钟时间窗内关联的其他故障（容器故障优先、按首次异常时间排序）。 */
  relatedPeers: IncidentView[];
  /** 若当前是探针类故障，且同窗内存在容器停机故障，则指向最早的容器主故障。 */
  linkedContainerIncident: IncidentView | null;
  /** 若当前是容器故障，则列出同窗内并发的探针类故障。 */
  linkedProbeIncidents: IncidentView[];
  /** 整个关联组的全部故障 ID（包含自身）。 */
  clusterIds: string[];
}

export function isProbeIncidentSource(source: IncidentView["source"]): boolean {
  return PROBE_INCIDENT_SOURCES.has(source);
}

function incidentAnchorMs(item: IncidentView): number {
  const firstFailed = Date.parse(item.first_failed_at);
  if (Number.isFinite(firstFailed)) return firstFailed;
  const opened = Date.parse(item.opened_at);
  return Number.isFinite(opened) ? opened : NaN;
}

export function areIncidentsCorrelated(
  a: IncidentView,
  b: IncidentView,
  windowMs = CORRELATION_WINDOW_MS,
): boolean {
  if (a.incident_id === b.incident_id) return false;
  if (a.binding_id !== b.binding_id) return false;
  const ta = incidentAnchorMs(a);
  const tb = incidentAnchorMs(b);
  if (!Number.isFinite(ta) || !Number.isFinite(tb)) return false;
  return Math.abs(ta - tb) <= windowMs;
}

function sortCorrelatedPeers(peers: IncidentView[]): IncidentView[] {
  return [...peers].sort((a, b) => {
    const aContainer = a.source === "container" ? 0 : 1;
    const bContainer = b.source === "container" ? 0 : 1;
    if (aContainer !== bContainer) return aContainer - bContainer;
    return incidentAnchorMs(a) - incidentAnchorMs(b);
  });
}

export function getRelatedIncidents(
  current: IncidentView,
  items: IncidentView[],
  windowMs = CORRELATION_WINDOW_MS,
): IncidentView[] {
  const peers = items.filter(other => areIncidentsCorrelated(current, other, windowMs));
  return sortCorrelatedPeers(peers);
}

export function buildIncidentCorrelationMap(
  items: IncidentView[],
  windowMs = CORRELATION_WINDOW_MS,
): Map<string, IncidentCorrelationInfo> {
  const result = new Map<string, IncidentCorrelationInfo>();
  for (const item of items) {
    const relatedPeers = getRelatedIncidents(item, items, windowMs);
    const linkedContainerIncident = isProbeIncidentSource(item.source)
      ? (relatedPeers.find(peer => peer.source === "container") ?? null)
      : null;
    const linkedProbeIncidents = item.source === "container"
      ? relatedPeers.filter(peer => isProbeIncidentSource(peer.source))
      : [];
    const clusterIds = [item.incident_id, ...relatedPeers.map(peer => peer.incident_id)];
    result.set(item.incident_id, {
      relatedPeers,
      linkedContainerIncident,
      linkedProbeIncidents,
      clusterIds,
    });
  }
  return result;
}
