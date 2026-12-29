import { IconCode, IconFileCheck, IconRocket, IconSparkles } from "../Icons";
import type { LaunchMode } from "./workflowMeta";
import "./flow-launcher.css";

export interface WorkflowModeTabsProps {
  value: LaunchMode;
  onChange: (mode: LaunchMode) => void;
}

const MODE_OPTIONS: Array<{
  value: LaunchMode;
  label: string;
  desc: string;
  icon: typeof IconSparkles;
}> = [
  { value: "full", label: "全流程", desc: "改代码、验收并按需交付", icon: IconSparkles },
  { value: "code_only", label: "只改代码", desc: "跳过镜像构建与发布", icon: IconCode },
  { value: "test_only", label: "只测试", desc: "对已有代码做独立检查", icon: IconFileCheck },
  { value: "release_only", label: "只发布", desc: "从提交或版本直接打包部署", icon: IconRocket },
];

export function WorkflowModeTabs({ value, onChange }: WorkflowModeTabsProps) {
  return (
    <div className="ch-flow-mode-tabs" role="tablist" aria-label="选择任务模式">
      {MODE_OPTIONS.map(option => {
        const Icon = option.icon;
        const active = value === option.value;
        return (
          <button
            key={option.value}
            type="button"
            role="tab"
            aria-selected={active}
            className={`ch-flow-mode-tab${active ? " active" : ""}`}
            onClick={() => onChange(option.value)}
          >
            <span className="ch-flow-mode-tab-head">
              <Icon size={14} />
              <span>{option.label}</span>
            </span>
            <span className="ch-flow-mode-tab-desc">{option.desc}</span>
          </button>
        );
      })}
    </div>
  );
}
