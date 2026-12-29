import type { ProjectEnvironmentRef } from "../../types";
import type { CodeAfterOption, ReleaseModeOption } from "./workflowMeta";
import "./flow-launcher.css";

export interface WorkflowPolicyOptionsProps {
  mode: "full" | "code_only";
  afterCode: CodeAfterOption;
  releaseMode: ReleaseModeOption;
  selectedBindingIds: readonly string[];
  environments: readonly ProjectEnvironmentRef[];
  onChangeAfterCode: (next: CodeAfterOption) => void;
  onChangeReleaseMode: (next: ReleaseModeOption) => void;
  onChangeBindingIds: (next: string[]) => void;
  compact?: boolean;
}

const RELEASE_MODE_ITEMS: Array<{
  value: ReleaseModeOption;
  label: string;
  desc: string;
}> = [
  { value: "inherit", label: "沿用项目默认", desc: "按项目自动化设置执行" },
  { value: "manual", label: "仅合入不发布", desc: "合入分支后即结束任务" },
  { value: "pack_only", label: "只打包不部署", desc: "打包生成版本，暂不上线" },
  { value: "deploy", label: "部署到指定环境", desc: "打包后发往选定环境" },
];

export function WorkflowPolicyOptions({
  mode,
  afterCode,
  releaseMode,
  selectedBindingIds,
  environments,
  onChangeAfterCode,
  onChangeReleaseMode,
  onChangeBindingIds,
  compact = false,
}: WorkflowPolicyOptionsProps) {
  const toggleBinding = (bindingId: string) => {
    if (selectedBindingIds.includes(bindingId)) {
      onChangeBindingIds(selectedBindingIds.filter(id => id !== bindingId));
    } else {
      onChangeBindingIds([...selectedBindingIds, bindingId]);
    }
  };

  if (mode === "code_only") {
    return (
      <div className="ch-flow-policy-box" role="group" aria-label="改完代码后的处理方式">
        <div className="ch-flow-policy-head">
          <span className="ch-flow-policy-label">代码改完后怎么处理</span>
          <span className="ch-field-hint">跳过 Docker 镜像构建、自动验收和发布</span>
        </div>
        <div className="ch-flow-option-grid">
          <label className={`ch-flow-radio-card${afterCode === "merge" ? " selected" : ""}`}>
            <input
              type="radio"
              name="ch-code-only-after"
              checked={afterCode === "merge"}
              onChange={() => onChangeAfterCode("merge")}
            />
            <span className="ch-flow-radio-body">
              <span className="ch-flow-radio-title">改完直接合入目标分支</span>
              <span className="ch-flow-radio-desc">
                跳过镜像构建和发布，完成后自动合入目标分支并结单
              </span>
            </span>
          </label>
          <label className={`ch-flow-radio-card${afterCode === "keep_candidate" ? " selected" : ""}`}>
            <input
              type="radio"
              name="ch-code-only-after"
              checked={afterCode === "keep_candidate"}
              onChange={() => onChangeAfterCode("keep_candidate")}
            />
            <span className="ch-flow-radio-body">
              <span className="ch-flow-radio-title">只留改动，暂不合入</span>
              <span className="ch-flow-radio-desc">
                保留冻结候选供你审阅，不会自动加入合并队列
              </span>
            </span>
          </label>
        </div>
      </div>
    );
  }

  return (
    <div className="ch-flow-policy-box" role="group" aria-label="本次任务交付终点">
      <div className="ch-flow-policy-head">
        <span className="ch-flow-policy-label">交付终点（可覆盖项目默认设置）</span>
      </div>
      <div className={`ch-flow-option-grid${compact ? "" : " cols-4"}`}>
        {RELEASE_MODE_ITEMS.map(item => (
          <label
            key={item.value}
            className={`ch-flow-radio-card${releaseMode === item.value ? " selected" : ""}`}
          >
            <input
              type="radio"
              name="ch-full-release-mode"
              checked={releaseMode === item.value}
              onChange={() => onChangeReleaseMode(item.value)}
            />
            <span className="ch-flow-radio-body">
              <span className="ch-flow-radio-title">{item.label}</span>
              <span className="ch-flow-radio-desc">{item.desc}</span>
            </span>
          </label>
        ))}
      </div>

      {releaseMode === "deploy" && (
        <div className="ch-stack-xs">
          <span className="ch-field-hint">
            {environments.length > 0
              ? "勾选要部署的环境（不勾选则沿用项目默认部署环境）："
              : "当前项目尚未绑定部署环境，可先在「发布与环境」页绑定。"}
          </span>
          {environments.length > 0 && (
            <div className="ch-flow-env-chips" role="group" aria-label="选择目标部署环境">
              {environments.map(env => {
                const checked = selectedBindingIds.includes(env.binding_id);
                return (
                  <label
                    key={env.binding_id}
                    className={`ch-flow-env-chip${checked ? " selected" : ""}`}
                  >
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={() => toggleBinding(env.binding_id)}
                    />
                    <span>{env.environment_id || env.binding_id}</span>
                  </label>
                );
              })}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
