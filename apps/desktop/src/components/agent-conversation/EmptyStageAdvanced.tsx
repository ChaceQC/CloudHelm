import { useUxMode } from "../../lib/uxMode";
import type { Hub } from "../../useHub";
import { IconCode } from "../Icons";
import { ActionButton } from "../Primitives";
import { shortBranchName } from "./EmptyStagePopovers";

export interface EmptyStageAdvancedProps {
  hub: Hub;
  targetBranch: string;
  defaultBranch: string | null;
  humanTest: "required" | "disabled";
  skipAllowed: boolean;
  projectHumanTestRequired: boolean;
  projectSkipForbidden: boolean;
  codeOnlyMode?: boolean;
  writableGlobsText: string;
  onChangeTargetBranch: (value: string) => void;
  onChangeHumanTest: (value: "required" | "disabled") => void;
  onChangeSkipAllowed: (value: boolean) => void;
  onChangeWritableGlobsText: (value: string) => void;
  onOpenRawDeclaration?: () => void;
}

export function EmptyStageAdvanced({
  hub,
  targetBranch,
  defaultBranch,
  humanTest,
  skipAllowed,
  projectHumanTestRequired,
  projectSkipForbidden,
  codeOnlyMode = false,
  writableGlobsText,
  onChangeTargetBranch,
  onChangeHumanTest,
  onChangeSkipAllowed,
  onChangeWritableGlobsText,
  onOpenRawDeclaration,
}: EmptyStageAdvancedProps) {
  const { isExpert } = useUxMode();
  const disableHumanTestOff = projectHumanTestRequired && !codeOnlyMode;

  return (
    <div className="ch-empty-advanced">
      <div className="ch-form-row">
        <label className="ch-field">
          <span className="ch-field-label">目标合入分支（选填）</span>
          <input
            className="ch-input ch-input-sm ch-input-mono"
            value={targetBranch}
            maxLength={200}
            placeholder={`留空默认合入 ${shortBranchName(defaultBranch)}`}
            onChange={e => onChangeTargetBranch(e.target.value)}
          />
        </label>

        <label className="ch-field">
          <span className="ch-field-label">人工测试策略</span>
          <select
            className="ch-select ch-select-sm"
            value={humanTest}
            onChange={e => {
              const next = e.target.value as "required" | "disabled";
              onChangeHumanTest(next);
              if (next !== "required") onChangeSkipAllowed(false);
            }}
          >
            <option value="disabled" disabled={disableHumanTestOff}>无需人工测试</option>
            <option value="required">完成前需要人工测试</option>
          </select>
        </label>
      </div>

      {humanTest === "required" && (
        <label className="ch-check" style={{ fontSize: "var(--text-sm)" }}>
          <input
            type="checkbox"
            disabled={projectSkipForbidden}
            checked={skipAllowed}
            onChange={e => onChangeSkipAllowed(e.target.checked)}
          />
          <span>
            {projectSkipForbidden
              ? "项目策略要求必须完成人工测试，不可跳过"
              : "允许有权限的测试人员填写原因后跳过人工测试"}
          </span>
        </label>
      )}

      <label className="ch-field">
        <span className="ch-field-label">可写路径 Glob（选填，每行一条）</span>
        <textarea
          className="ch-textarea ch-input-mono"
          rows={3}
          spellCheck={false}
          value={writableGlobsText}
          placeholder={"**/*\napps/desktop/**"}
          onChange={e => onChangeWritableGlobsText(e.target.value)}
        />
        <span className="ch-field-hint">
          留空默认按项目可写范围执行，最多 128 条规则。
        </span>
      </label>

      {isExpert && onOpenRawDeclaration && (
        <div className="ch-row-between" style={{ paddingTop: 4, borderTop: "1px solid var(--border-subtle)" }}>
          <span className="ch-field-hint">需要手动指定源码与策略引用对象？</span>
          <ActionButton
            type="button"
            size="sm"
            disabled={!hub.can("task.command")}
            disabledReason={hub.whyCannot("task.command")}
            onClick={onOpenRawDeclaration}
          >
            <IconCode size={14} />
            <span>导入原始 JSON 声明</span>
          </ActionButton>
        </div>
      )}
    </div>
  );
}
