import { useEffect, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import type { Hub } from "../useHub";
import type { AppNavigation } from "./navigation";

export const incidentStates = { investigating: "排查中", observing: "观察中", resolved: "已恢复", closed: "已关闭" };
export const probeSources = { internal_http: "机内探测", external_http: "机外探测", drift: "版本核对" };
export const serviceNames = { backend: "便签后端", frontend: "前端", postgres: "数据库" };
export const amountPattern = "(0|[1-9][0-9]{0,15})([.][0-9]{1,8})?";

export interface Incident {
  incident_id: string; project_id: string; binding_id: string; environment_id: string; previous_id: string | null;
  source: keyof typeof probeSources; severity: "critical" | "warning"; status: keyof typeof incidentStates;
  impact: string; owner_id: string | null; first_failed_at: string; opened_at: string;
  resolved_at: string | null; closed_at: string | null; revision: number;
}

export interface IncidentProps {
  hub: Hub; nav: AppNavigation; incident: Incident; route: string; reload: number;
}

export function useIncidentQuery<T>(hub: Hub, route: string, reload: number) {
  const [data, setData] = useState<T>();
  const [error, setError] = useState("");
  useEffect(() => {
    let active = true;
    setError("");
    void hub.query<T>(route, () => active).then(setData).catch(reason => {
      if (!sessionChanged(reason)) { setData(undefined); setError(codeOf(reason)); }
    });
    return () => { active = false; };
  }, [route, hub.snapshot?.captured_at, reload]);
  return { data, error };
}
