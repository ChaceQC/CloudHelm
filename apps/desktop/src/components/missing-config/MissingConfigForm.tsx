import { DeliveryConfigFields } from "../DeliveryConfigFields";
import { DeploymentResourceFields } from "../DeploymentResourceFields";
import { ActionButton, Callout, ErrorNotice, SegmentedControl } from "../Primitives";
import { ParameterFieldsSection } from "./ParameterFieldsSection";
import { SecretAndFileBindingsSection } from "./SecretAndFileBindingsSection";
import { useMissingConfigForm, type UseMissingConfigFormOptions } from "./useMissingConfigForm";

export function MissingConfigForm(props: UseMissingConfigFormOptions) {
  const {
    hub,
    projectId,
    bindingId,
    releaseId,
    missingParameters,
    envDetail = null,
    disabledReason,
  } = props;

  const form = useMissingConfigForm(props);

  return (
    <form className="ch-form-stack" onSubmit={e => void form.handleSubmit(e)}>
      <div className="ch-section-head ch-row-wrap">
        <SegmentedControl<"missing" | "all">
          ariaLabel="配置填写范围"
          value={form.viewMode}
          onChange={next => {
            if (next === "all") {
              form.setFullParams(prev => ({ ...prev, ...form.params }));
              form.setFullSecrets(prev => ({ ...prev, ...form.secrets }));
              form.setFullFiles(prev => ({ ...prev, ...form.configFiles }));
            }
            form.setViewMode(next);
          }}
          options={[
            { value: "missing", label: "只看缺项" },
            { value: "all", label: "查看全部配置" },
          ]}
        />
        {form.restoredDraft && form.viewMode === "missing" && (
          <div className="ch-btn-group">
            <span className="ch-code-tag" role="status">已恢复上次未提交的配置选择</span>
            <button type="button" className="ch-btn ch-btn-sm" disabled={form.submitting} onClick={form.resetDraft}>
              重置表单
            </button>
          </div>
        )}
      </div>

      <DeploymentResourceFields
        value={form.resources}
        onChange={form.handleResourcesChange}
        availableCapacity={form.effectiveAvailableCapacity}
        recommendedResources={form.effectiveRecommended}
        minimumResources={form.effectiveMinimum}
        isUsingRecommendedDefault={form.usingRecommendedResources}
        disabled={form.submitting || !!disabledReason}
      />

      {form.viewMode === "all" ? (
        <DeliveryConfigFields
          hub={hub}
          projectId={projectId}
          environments={[]}
          bindingId={bindingId}
          setBindingId={() => {}}
          releaseId={releaseId}
          setReleaseId={() => {}}
          envDetail={envDetail}
          preview={form.configPreview}
          previewLoading={form.previewLoading}
          previewError={form.previewError}
          paramContract={form.paramContract}
          secretContract={form.secretContract}
          configFileContract={form.configFileContract}
          hubSecrets={form.hubSecrets}
          hubConfigFiles={form.hubConfigFiles}
          paramValues={form.fullParams}
          setParamValues={form.setFullParams}
          secretValues={form.fullSecrets}
          setSecretValues={form.setFullSecrets}
          configFileValues={form.fullFiles}
          setConfigFileValues={form.setFullFiles}
          clearConfigFiles={form.fullClearedFiles}
          setClearConfigFiles={form.setFullClearedFiles}
          resources={form.resources}
          setResources={form.handleResourcesChange}
          current={envDetail?.observation_status === "current"}
          refresh={form.reloadInputs}
          onInputsCreated={form.reloadInputs}
          hideTargetSelectors
          hideResources
        />
      ) : (
        <div className="ch-form-stack">
          <ParameterFieldsSection
            slots={missingParameters}
            values={form.params}
            onChange={(name, value) => form.updateFormState(prev => ({
              ...prev,
              params: { ...prev.params, [name]: value },
            }))}
          />
          <SecretAndFileBindingsSection
            secretSlots={form.secretSlots}
            configSlots={form.configSlots}
            hubSecrets={form.hubSecrets}
            hubConfigFiles={form.hubConfigFiles}
            secrets={form.secrets}
            configFiles={form.configFiles}
            disabledReason={disabledReason}
            quickBusy={form.quickBusy}
            onSelectSecret={(slotName, secretRef) => form.updateFormState(prev => {
              const nextSecrets = { ...prev.secrets };
              if (secretRef) nextSecrets[slotName] = secretRef;
              else delete nextSecrets[slotName];
              return { ...prev, secrets: nextSecrets };
            })}
            onSelectConfigFile={(slotName, picked) => form.updateFormState(prev => {
              const nextFiles = { ...prev.configFiles };
              if (!picked) delete nextFiles[slotName];
              else {
                nextFiles[slotName] = {
                  file_version_id: picked.file_version_id,
                  content_sha256: picked.content_sha256,
                };
              }
              return { ...prev, configFiles: nextFiles };
            })}
            onQuickSaveSecret={form.handleQuickSecretSave}
            onQuickSaveConfigFile={form.handleQuickConfigSave}
            onError={form.setError}
          />
        </div>
      )}

      {form.adoptedMessage && <Callout tone="success">{form.adoptedMessage}</Callout>}
      {form.error && <ErrorNotice code={form.error} prefix="提交配置失败" />}

      <div className="ch-row-end">
        <ActionButton
          type="submit"
          size="sm"
          variant="primary"
          disabled={form.submitting || !!disabledReason || !!form.incomplete}
          disabledReason={disabledReason ?? form.incomplete}
        >
          {form.submitting ? "正在提交…" : form.effectiveSubmitLabel}
        </ActionButton>
      </div>
    </form>
  );
}
