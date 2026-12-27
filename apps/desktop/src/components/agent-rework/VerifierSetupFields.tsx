import type { SetupEvidenceOption } from "./reworkOptions";

export const CHECK_STEP_PRESETS = ["commands", "http_checks", "e2e", "build", "migrate"];
export const CHECK_STEP_PATTERN = /^[a-z0-9][a-z0-9._-]{0,63}$/;
export const LOOPBACK_URL_RE = /^http:\/\/(?:127\.0\.0\.1|localhost|\[::1\]):([0-9]+)\/?$/i;
export const SHA256_DIGEST_RE = /^sha256:[0-9a-f]{64}$/;

export function isValidLoopbackUrl(value: string): boolean {
  const m = LOOPBACK_URL_RE.exec(value.trim());
  if (!m) return false;
  const port = Number(m[1]);
  return Number.isInteger(port) && port >= 1 && port <= 65535;
}

export function VerifierSetupFields({
  includeSetup,
  onIncludeSetupChange,
  setupStep,
  onSetupStepChange,
  setupBaseUrl,
  onSetupBaseUrlChange,
  manualSetupEvidence,
  onManualSetupEvidenceChange,
  setupEvidenceOptions,
  selectedSetupEvidenceKey,
  onSelectSetupEvidence,
  setupEvidenceId,
  onSetupEvidenceIdChange,
  setupEvidenceRevision,
  onSetupEvidenceRevisionChange,
  setupEvidenceAuthority,
  onSetupEvidenceAuthorityChange,
  setupEvidenceDigest,
  onSetupEvidenceDigestChange,
}: {
  includeSetup: boolean;
  onIncludeSetupChange: (next: boolean) => void;
  setupStep: string;
  onSetupStepChange: (next: string) => void;
  setupBaseUrl: string;
  onSetupBaseUrlChange: (next: string) => void;
  manualSetupEvidence: boolean;
  onManualSetupEvidenceChange: (next: boolean) => void;
  setupEvidenceOptions: SetupEvidenceOption[];
  selectedSetupEvidenceKey: string;
  onSelectSetupEvidence: (key: string) => void;
  setupEvidenceId: string;
  onSetupEvidenceIdChange: (next: string) => void;
  setupEvidenceRevision: string;
  onSetupEvidenceRevisionChange: (next: string) => void;
  setupEvidenceAuthority: string;
  onSetupEvidenceAuthorityChange: (next: string) => void;
  setupEvidenceDigest: string;
  onSetupEvidenceDigestChange: (next: string) => void;
}) {
  return (
    <div className="ch-card-subtle ch-stack-sm">
      <label className="ch-check">
        <input type="checkbox" checked={includeSetup} onChange={e => onIncludeSetupChange(e.target.checked)} />
        <span>附加验收环境准备信息（运行验收检查时必需；仅汇总报告时可取消勾选）</span>
      </label>
      {includeSetup && (
        <>
          <div className="ch-form-row">
            <label className="ch-field">
              <span className="ch-field-label">验收检查项标识</span>
              <input
                className="ch-input ch-input-mono"
                value={setupStep}
                onChange={e => onSetupStepChange(e.target.value)}
                maxLength={64}
                placeholder="例如 commands、http_checks、e2e"
                required
              />
              <div className="ch-preset-row">
                {CHECK_STEP_PRESETS.map(preset => (
                  <button
                    key={preset}
                    type="button"
                    className={`ch-preset-btn ch-mono ${setupStep.trim() === preset ? "active" : ""}`}
                    onClick={() => onSetupStepChange(preset)}
                  >
                    {preset}
                  </button>
                ))}
              </div>
            </label>
            <label className="ch-field">
              <span className="ch-field-label">目标服务本地地址</span>
              <input
                className="ch-input ch-input-mono"
                value={setupBaseUrl}
                onChange={e => onSetupBaseUrlChange(e.target.value)}
                placeholder="http://127.0.0.1:58080"
                required
              />
            </label>
          </div>
          <div className="ch-field">
            <div className="ch-row-between">
              <span className="ch-field-label">准备证据引用</span>
              <label className="ch-manual-toggle">
                <input type="checkbox" checked={manualSetupEvidence} onChange={e => onManualSetupEvidenceChange(e.target.checked)} />
                <span>手动输入 ID</span>
              </label>
            </div>
            {!manualSetupEvidence && setupEvidenceOptions.length > 0 ? (
              <>
                <select className="ch-select" value={selectedSetupEvidenceKey} onChange={e => onSelectSetupEvidence(e.target.value)} required>
                  <option value="" disabled>请选择已登记的准备证据</option>
                  {setupEvidenceOptions.map(opt => <option key={opt.key} value={opt.key}>{opt.label}</option>)}
                </select>
                {setupEvidenceId && (
                  <span className="ch-field-hint ch-mono">
                    已选：{setupEvidenceId} (r{setupEvidenceRevision}){setupEvidenceAuthority ? ` · ${setupEvidenceAuthority}` : ""}
                  </span>
                )}
              </>
            ) : (
              <>
                {!manualSetupEvidence && setupEvidenceOptions.length === 0 && (
                  <span className="ch-field-hint">当前项目尚无已登记的验收环境或证据记录，请手动填写。</span>
                )}
                <div className="ch-form-row-3">
                  <label className="ch-field">
                    <span className="ch-field-label">准备证据 ID</span>
                    <input className="ch-input ch-input-mono" value={setupEvidenceId} onChange={e => onSetupEvidenceIdChange(e.target.value)} placeholder="例如 env-setup-ev-1" required />
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">证据修订</span>
                    <input className="ch-input ch-input-mono" value={setupEvidenceRevision} onChange={e => onSetupEvidenceRevisionChange(e.target.value)} placeholder="1" required />
                  </label>
                  <label className="ch-field">
                    <span className="ch-field-label">证据来源（可选）</span>
                    <input className="ch-input ch-input-mono" value={setupEvidenceAuthority} onChange={e => onSetupEvidenceAuthorityChange(e.target.value)} placeholder="可留空" />
                  </label>
                </div>
                <label className="ch-field">
                  <span className="ch-field-label">证据摘要（可选，格式为 sha256:...）</span>
                  <input className="ch-input ch-input-mono" value={setupEvidenceDigest} onChange={e => onSetupEvidenceDigestChange(e.target.value)} placeholder="sha256:..." />
                </label>
              </>
            )}
          </div>
        </>
      )}
    </div>
  );
}
