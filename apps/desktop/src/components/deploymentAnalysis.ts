import type { AgentRunDetail } from "../agent-contract.generated";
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
  task_id: string;
  run_id: string;
};

interface AnalysisSummary extends AnalysisStarted {
  source_ref: EngineeringRef;
  app_directory: string;
  reason: string;
  created_at: string;
  state: AgentRunDetail["state"];
}

export interface AnalysisList {
  items: AnalysisSummary[];
  sources: EngineeringRef[];
}

export interface AnalysisDetail extends AnalysisSummary {
  run: AgentRunDetail;
  task_state: string;
  version: number;
  control_revision: number;
  input_validity_revision: number;
  completion_report_id: string | null;
  handoff: VerifiedDeploymentHandoff | null;
  adoption: DeploymentAdoption | null;
  budget: DeploymentBudget;
}
