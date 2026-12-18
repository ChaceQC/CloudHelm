import { useEffect, useState } from "react";
import { codeOf, sessionChanged } from "../api";
import type { AgentDiff, WorkspaceHandoffRecord } from "../types";
import type { Hub } from "../useHub";
import { DiffViewer } from "./DiffViewer";
import { ErrorNotice } from "./Primitives";

export function HandoffDiff({ hub, handoff }: { hub: Hub; handoff: WorkspaceHandoffRecord }) {
  const [diff, setDiff] = useState<AgentDiff | null>(null);
  const [error, setError] = useState("");
  const route = `/api/workspaces/${encodeURIComponent(handoff.workspace_id)}/handoffs/${encodeURIComponent(handoff.handoff_id)}/diff`;
  useEffect(() => {
    if (!handoff.changes.length) return;
    let current = true;
    setDiff(null);
    setError("");
    void hub.query<AgentDiff>(route, () => current).then(setDiff, reason => {
      if (current && !sessionChanged(reason)) setError(codeOf(reason));
    });
    return () => { current = false; };
  }, [route, hub.generation]);
  if (!handoff.changes.length) return <span>接手期间没有修改文件。</span>;
  if (error) return <ErrorNotice code={error} prefix="无法读取接手期间的差异" />;
  return diff ? <DiffViewer diff={diff} title="接手期间的修改" /> : <span role="status">正在对比接手和交还时的代码…</span>;
}
