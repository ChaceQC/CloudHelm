import { IconChevronDown, IconPlus, IconTrash } from "../Icons";
import type { HeaderRow, JsonAssertionRow, JsonAssertionType } from "./probeUtils";

export function ProbeAdvancedFields({
  bodyContains,
  headerRows,
  jsonRows,
  onBodyContainsChange,
  onAddHeader,
  onUpdateHeader,
  onRemoveHeader,
  onAddJson,
  onUpdateJson,
  onRemoveJson,
}: {
  bodyContains: string;
  headerRows: HeaderRow[];
  jsonRows: JsonAssertionRow[];
  onBodyContainsChange: (next: string) => void;
  onAddHeader: () => void;
  onUpdateHeader: (id: number, patch: Partial<Omit<HeaderRow, "id">>) => void;
  onRemoveHeader: (id: number) => void;
  onAddJson: () => void;
  onUpdateJson: (id: number, patch: Partial<Omit<JsonAssertionRow, "id">>) => void;
  onRemoveJson: (id: number) => void;
}) {
  const advancedCount =
    (bodyContains.trim() ? 1 : 0)
    + headerRows.filter(r => r.name.trim() || r.value.trim()).length
    + jsonRows.filter(r => r.path.trim() || r.value.trim() || r.type === "null").length;

  return (
    <details className="ch-disclosure" open={advancedCount > 0}>
      <summary>
        <span>
          高级断言（{advancedCount > 0 ? `已配置 ${advancedCount} 项` : "可选：响应文本 / 请求头 / JSON 字段"}）
        </span>
        <IconChevronDown size={14} />
      </summary>
      <div className="ch-disclosure-body ch-form-stack">
        <label className="ch-field">
          <span className="ch-field-label">响应包含文本（可选）</span>
          <input
            className="ch-input"
            maxLength={256}
            value={bodyContains}
            onChange={e => onBodyContainsChange(e.target.value)}
            placeholder="留空则不检查正文关键字"
          />
        </label>

        <div className="ch-field">
          <div className="ch-section-head">
            <span className="ch-field-label">自定义请求头（{headerRows.length}/16）</span>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={headerRows.length >= 16}
              onClick={onAddHeader}
            >
              <IconPlus size={12} />
              <span>添加请求头</span>
            </button>
          </div>
          {headerRows.length === 0 ? (
            <span className="ch-field-hint">未配置自定义请求头，可按需添加（如 X-Probe-Source）。</span>
          ) : (
            <div className="ch-kv-editor">
              {headerRows.map(row => (
                <div key={row.id} className="ch-kv-row">
                  <input
                    className="ch-input ch-input-mono"
                    aria-label="请求头名称"
                    maxLength={64}
                    value={row.name}
                    onChange={e => onUpdateHeader(row.id, { name: e.target.value })}
                    placeholder="请求头名称，例如 X-Probe-Source"
                  />
                  <input
                    className="ch-input ch-input-mono"
                    aria-label="请求头值"
                    maxLength={256}
                    value={row.value}
                    onChange={e => onUpdateHeader(row.id, { value: e.target.value })}
                    placeholder="请求头值，例如 cloudhelm"
                  />
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm ch-btn-ghost"
                    title="删除该请求头"
                    onClick={() => onRemoveHeader(row.id)}
                  >
                    <IconTrash size={12} />
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="ch-field">
          <div className="ch-section-head">
            <span className="ch-field-label">JSON 字段断言（{jsonRows.length}/16）</span>
            <button
              type="button"
              className="ch-btn ch-btn-sm"
              disabled={jsonRows.length >= 16}
              onClick={onAddJson}
            >
              <IconPlus size={12} />
              <span>添加断言</span>
            </button>
          </div>
          {jsonRows.length === 0 ? (
            <span className="ch-field-hint">可按点号路径检查 JSON 响应字段，例如字段 status 等于文本 ok。</span>
          ) : (
            <div className="ch-kv-editor">
              {jsonRows.map(row => (
                <div key={row.id} className="ch-kv-row-typed">
                  <input
                    className="ch-input ch-input-mono"
                    aria-label="JSON 字段路径"
                    maxLength={128}
                    value={row.path}
                    onChange={e => onUpdateJson(row.id, { path: e.target.value })}
                    placeholder="字段路径，如 status 或 data.ok"
                  />
                  <select
                    className="ch-select"
                    aria-label="期望值类型"
                    value={row.type}
                    onChange={e => {
                      const nextType = e.target.value as JsonAssertionType;
                      onUpdateJson(row.id, {
                        type: nextType,
                        value: nextType === "boolean" ? "true" : nextType === "null" ? "" : row.value,
                      });
                    }}
                  >
                    <option value="string">文本</option>
                    <option value="number">数字</option>
                    <option value="boolean">布尔</option>
                    <option value="null">null</option>
                  </select>
                  {row.type === "null" ? (
                    <input className="ch-input ch-input-mono" value="null" disabled aria-label="期望值" />
                  ) : row.type === "boolean" ? (
                    <select
                      className="ch-select ch-input-mono"
                      aria-label="期望布尔值"
                      value={row.value === "false" ? "false" : "true"}
                      onChange={e => onUpdateJson(row.id, { value: e.target.value })}
                    >
                      <option value="true">true</option>
                      <option value="false">false</option>
                    </select>
                  ) : (
                    <input
                      className="ch-input ch-input-mono"
                      type={row.type === "number" ? "number" : "text"}
                      step={row.type === "number" ? "any" : undefined}
                      aria-label="期望值"
                      value={row.value}
                      onChange={e => onUpdateJson(row.id, { value: e.target.value })}
                      placeholder={row.type === "number" ? "期望数字，如 0" : "期望文本，如 ok"}
                    />
                  )}
                  <button
                    type="button"
                    className="ch-btn ch-btn-sm ch-btn-ghost"
                    title="删除该断言"
                    onClick={() => onRemoveJson(row.id)}
                  >
                    <IconTrash size={12} />
                  </button>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </details>
  );
}
