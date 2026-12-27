import "../../styles/deploy.css";
import type { EnvironmentView } from "../../types";
import type { Hub } from "../../useHub";
import { ConfirmDialog } from "../ConfirmDialog";
import { IconRefresh } from "../Icons";
import { Callout, ErrorNotice, StatusBadge } from "../Primitives";
import { ConfigFilesList } from "./ConfigFilesList";
import { ConfigFileEditorForm, SecretEditorForm } from "./SecretAndFileForms";
import { SecretItemsList } from "./SecretItemsList";
import { useEnvironmentSecrets } from "./useEnvironmentSecrets";

export function EnvironmentSecretsPanel({
  hub,
  projectId,
  bindingId,
  envDetail,
  activeReleaseId,
  onChanged,
}: {
  hub: Hub;
  projectId: string;
  bindingId: string;
  envDetail?: EnvironmentView | null;
  activeReleaseId?: string | null;
  onChanged?: () => void;
}) {
  const s = useEnvironmentSecrets({ hub, projectId, bindingId, activeReleaseId, onChanged });
  const savedConfigRev = envDetail?.config_revision ?? envDetail?.runtime?.adopted_config_revision ?? 0;

  return (
    <div className="ch-stack-lg">
      <div className="ch-section-head">
        <div className="ch-row ch-row-wrap">
          <strong>Hub 托管的密钥与配置文件</strong>
          {savedConfigRev > 0 && (
            <span className="ch-code-tag">已保存配置 配置 v{savedConfigRev}</span>
          )}
        </div>
        <button
          type="button"
          className="ch-btn ch-btn-sm"
          disabled={s.loading}
          onClick={s.dataQuery.reload}
        >
          <IconRefresh size={12} />
          <span>{s.dataQuery.refreshing ? "刷新中…" : "刷新"}</span>
        </button>
      </div>

      {s.dataQuery.error && (
        <ErrorNotice
          code={s.dataQuery.error}
          prefix="读取环境密钥或配置文件失败"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={s.dataQuery.reload}>重试</button>}
        />
      )}
      {s.dataQuery.refreshError && (
        <ErrorNotice
          tone="warn"
          code={s.dataQuery.refreshError}
          prefix="后台刷新环境密钥或配置文件失败（仍显示上次结果）"
          action={<button type="button" className="ch-btn ch-btn-sm" onClick={s.dataQuery.reload}>重试</button>}
        />
      )}

      <Callout tone="info" title="状态说明：最近上传 / 下次选用 / 线上实际生效">
        只上传新密钥或新配置文件不会影响线上正在运行的服务。需先在「运行配置」中保存采用（标记为<strong>下次选用</strong>），并在部署完成、节点核对容器后，才会更新<strong>线上实际生效</strong>标记。
        {envDetail?.runtime && envDetail.runtime.observation_status !== "current" && (
          <div className="ch-mt-xs">
            当前环境现场观测状态为「<StatusBadge value={envDetail.runtime.observation_status} domain="deployment" />」，线上实际生效标记将在节点重新上报后刷新。
          </div>
        )}
      </Callout>

      <section className="ch-card-subtle ch-stack-md">
        <SecretItemsList
          bindingId={bindingId}
          secretGroups={s.secretGroups}
          totalCount={s.secrets.length}
          canManage={s.canManage}
          manageDisabledReason={s.manageDisabledReason}
          isRevokingAny={s.revokeAction.running}
          isRevokingId={key => s.revokeAction.isRunning(key)}
          onStartRotate={s.startRotateSecret}
          onRequestRevoke={item => {
            s.revokeAction.clearError();
            s.setRevokeTarget(item);
          }}
        />
        <SecretEditorForm
          bindingId={bindingId}
          formRef={s.secretFormRef}
          inputRef={s.secretInputRef}
          textareaRef={s.secretTextareaRef}
          fileInputRef={s.secretFileInputRef}
          secretKind={s.secretKind}
          secretName={s.secretName}
          secretValue={s.secretValue}
          secretMultiline={s.secretMultiline}
          secretFileBase64={s.secretFileBase64}
          secretFilename={s.secretFilename}
          secretFileSize={s.secretFileSize}
          rotatingSecret={s.rotatingSecret}
          secretSlots={s.secretSlots}
          activeSecretNames={s.activeSecretNames}
          saving={s.savingSecret}
          submitDisabled={s.secretSubmitDisabled}
          manageDisabledReason={s.manageDisabledReason}
          error={s.secretError}
          onKindChange={s.handleSecretKindChange}
          onNameChange={s.handleSecretNameChange}
          onValueChange={s.setSecretValue}
          onMultilineChange={s.setSecretMultiline}
          onFileChange={e => void s.handleSelectSecretFile(e)}
          onApplySlot={s.applySecretSlot}
          onCancelRotate={s.cancelRotateSecret}
          onSubmit={e => void s.handleSaveSecret(e)}
        />
      </section>

      <section className="ch-card-subtle ch-stack-md">
        <ConfigFilesList
          configGroups={s.configGroups}
          totalCount={s.configFiles.length}
          canManage={s.canManage}
          manageDisabledReason={s.manageDisabledReason}
          onStartUpdate={s.startUpdateConfigSlot}
        />
        <ConfigFileEditorForm
          bindingId={bindingId}
          formRef={s.configFormRef}
          textareaRef={s.configTextareaRef}
          fileInputRef={s.configFileInputRef}
          slotName={s.slotName}
          configText={s.configText}
          configSlots={s.configSlots}
          configuredSlotNames={s.configuredSlotNames}
          canManage={s.canManage}
          saving={s.savingConfig}
          manageDisabledReason={s.manageDisabledReason}
          error={s.configError}
          onSlotNameChange={s.setSlotName}
          onConfigTextChange={s.setConfigText}
          onFileChange={e => void s.handleSelectConfigFile(e)}
          onApplySlot={s.applyConfigSlot}
          onSubmit={e => void s.handleSaveConfigFile(e)}
        />
      </section>

      <ConfirmDialog
        open={s.revokeTarget !== null}
        title="确认撤销环境密钥？"
        confirmLabel="确认撤销"
        danger
        busy={s.revoking}
        description={
          s.revokeTarget && (
            <div className="ch-form-stack">
              <p className="ch-md-p">
                确定撤销密钥 <span className="ch-code-inline">{s.revokeTarget.name}</span>（版本{" "}
                <span className="ch-code-inline">v{s.revokeTarget.version}</span>）？
              </p>
              <p className="ch-muted">
                撤销后不可恢复。依赖该版本密钥的服务在下次重启或部署时将失效，请先确认已切换到新版本。
              </p>
              {s.revokeAction.error && <ErrorNotice code={s.revokeAction.error} prefix="撤销密钥失败" />}
            </div>
          )
        }
        onCancel={() => {
          if (!s.revoking) {
            s.setRevokeTarget(null);
            s.revokeAction.clearError();
          }
        }}
        onConfirm={() => void s.handleConfirmRevokeSecret()}
      />
    </div>
  );
}
