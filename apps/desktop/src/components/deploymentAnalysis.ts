import type { ReadonlyAgentRunDetail } from "../agent-contract.generated";
import type { EngineeringRef } from "../types";
import type { DeploymentBudget } from "./DeploymentFields";

interface DeploymentFinding {
  description: string;
  evidence: { path: string; start_line: number; end_line: number }[];
}

export interface VerifiedDeploymentHandoff {
  observed_refs: string[];
  summary: string;
  findings: DeploymentFinding[];
  unsupported: DeploymentFinding[];
  missing_files: string[];
  required_inputs: { name: string; purpose: string; provider: string; sensitive: boolean; impact: string }[];
  questions: { question: string; options: { choice: string; impact: string }[] }[];
  checks_to_repeat: string[];
  proposed_changes: { path: string; reason: string; content: string; base_digest: string | null; diff: string }[];
}

export type DeploymentAdoption = {
  adoption_id: string;
  analysis_id: string;
  decision: "record_source" | "create_work_item";
  selected_paths: string[];
  task_id: string | null;
  work_item_id: string | null;
};

export type AnalysisStarted = {
  analysis_id: string;
  run_id: string;
  binding_id?: string | null;
  result_id?: string | null;
};

interface AnalysisSummary extends AnalysisStarted {
  source_ref: EngineeringRef;
  app_directory: string;
  reason: string;
  created_at: string;
  state: ReadonlyAgentRunDetail["state"];
  cancel_requested_at: string | null;
}

export interface AnalysisList {
  items: AnalysisSummary[];
  sources: EngineeringRef[];
}

export interface AnalysisDetail extends AnalysisSummary {
  run: ReadonlyAgentRunDetail;
  handoff: VerifiedDeploymentHandoff | null;
  adoption: DeploymentAdoption | null;
  budget: DeploymentBudget;
}
