import { useState, useEffect } from "react";
import { useTranslation } from "react-i18next";
import Button from "@/app/components/ui/button";
import Select from "@/app/components/ui/select";
import ThinkingControl from "@/app/components/settings/thinking-control";
import ModelCapacityFields from "./model-capacity-fields";
import { defaultThinkingType } from "@/app/lib/thinking";
import { modelProvidersApi } from "@/app/lib/api/model-providers";
import { capacityOverrideKeys, maxCapacityOverride } from "@/app/lib/api/model-selections";
import type {
  ModelSelectionCreate,
  ModelSelectionResponse,
  ModelProviderResponse,
  ModelSelectionUpdate,
  ModelCapacityOverrides,
  CapacityOverrideKey,
  ApiMode,
  ThinkingSettings,
} from "@/app/lib/api/types";

interface SelectionFormProps {
  initial?: ModelSelectionResponse;
  providers?: ModelProviderResponse[];
  defaultProviderName?: string;
  selections?: readonly ModelSelectionResponse[];
  onRefreshCapacity?: (id: number) => Promise<ModelSelectionResponse>;
  onSubmit: (data: ModelSelectionCreate | ModelSelectionUpdate) => Promise<void>;
  onCancel: () => void;
  submitting: boolean;
}

export default function SelectionForm({
  initial,
  providers: providedProviders,
  defaultProviderName,
  selections,
  onRefreshCapacity,
  onSubmit,
  onCancel,
  submitting,
}: SelectionFormProps) {
  const { t } = useTranslation();
  const [providerName, setProviderName] = useState(
    initial?.provider.name || defaultProviderName || ""
  );
  const [modelName, setModelName] = useState(initial?.model_name || "");
  const [supportsImage, setSupportsImage] = useState(
    initial?.supports_image_input || false
  );
  const [apiMode, setApiMode] = useState<ApiMode>(initial?.api_mode ?? "auto");
  const [thinking, setThinking] = useState<ThinkingSettings | null>(initial?.thinking ?? null);
  const [extraJson, setExtraJson] = useState(JSON.stringify(initial?.extra_params ?? {}, null, 2));
  const [jsonError, setJsonError] = useState(false);
  const [capacityOverrides, setCapacityOverrides] = useState<Partial<Record<CapacityOverrideKey, string>>>({});
  const [capacityInvalid, setCapacityInvalid] = useState(false);
  const [refreshingId, setRefreshingId] = useState<number | null>(null);
  const [refreshError, setRefreshError] = useState<{ id: number; message: string } | null>(null);
  const [refreshedSelection, setRefreshedSelection] = useState<ModelSelectionResponse | null>(null);
  const [fetchedProviders, setFetchedProviders] = useState<
    ModelProviderResponse[]
  >([]);

  const isEdit = !!initial;
  const providers = providedProviders ?? fetchedProviders;
  const selectedProvider = providers.find((provider) => provider.name === providerName)?.provider ?? initial?.provider.provider ?? "";
  const thinkingValue = thinking ?? { type: defaultThinkingType(selectedProvider), value: null };
  const matchesModel = (item: ModelSelectionResponse) => (
    item.provider.name === providerName && item.model_name === modelName
  );
  const savedSelection = selections?.find(matchesModel) ?? (initial && matchesModel(initial) ? initial : undefined);
  const capacitySelection = savedSelection && ((savedSelection.api_mode ?? "auto") === apiMode)
    ? (refreshedSelection?.id === savedSelection.id && matchesModel(refreshedSelection) && (refreshedSelection.api_mode ?? "auto") === apiMode
      ? refreshedSelection : savedSelection)
    : undefined;

  const clearCapacityDraft = () => {
    setCapacityOverrides({});
    setCapacityInvalid(false);
    setRefreshError(null);
  };

  const refreshCapacity = async (id: number) => {
    if (!onRefreshCapacity) return;
    setRefreshingId(id);
    setRefreshError(null);
    try {
      setRefreshedSelection(await onRefreshCapacity(id));
    } catch (error) {
      setRefreshError({ id, message: error instanceof Error ? error.message : t("settings.operationFailed") });
    } finally {
      setRefreshingId(null);
    }
  };

  useEffect(() => {
    if (providedProviders) {
      return;
    }

    modelProvidersApi
      .list()
      .then(setFetchedProviders)
      .catch(() => {});
  }, [providedProviders]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    let extraParams: unknown;
    try {
      extraParams = JSON.parse(extraJson);
      if (!extraParams || typeof extraParams !== "object" || Array.isArray(extraParams)) throw new Error();
      setJsonError(false);
    } catch {
      setJsonError(true);
      return;
    }
    const changedOverrides: ModelCapacityOverrides = {};
    for (const key of capacityOverrideKeys) {
      const draft = capacityOverrides[key];
      if (draft === undefined) continue;
      const value = draft === "" ? null : Number(draft);
      if (value !== null && (!Number.isSafeInteger(value) || value < 1 || value > maxCapacityOverride)) {
        setCapacityInvalid(true);
        return;
      }
      changedOverrides[key] = value;
    }
    setCapacityInvalid(false);
    await onSubmit({
      provider_name: providerName,
      model_name: modelName,
      supports_image_input: supportsImage,
      api_mode: apiMode,
      thinking: thinking === null || thinking.value === null ? null : thinking,
      extra_params: extraParams as Record<string, unknown>,
      ...changedOverrides,
    });
  };

  return (
    <form onSubmit={handleSubmit} className="space-y-5">
      <div>
        <label className="block text-sm font-medium text-text-primary mb-1.5">
          {t("settings.modelProvider")}
        </label>
        <Select
          aria-label={t("settings.modelProvider")}
          disabled={submitting}
          value={providerName}
          onChange={(value) => {
            if (value === providerName) return;
            setProviderName(value);
            setThinking(null);
            setApiMode("auto");
            clearCapacityDraft();
          }}
          className="w-full"
          triggerClassName="h-[42px] rounded-xl px-3.5"
          placeholder={t("settings.chooseProvider")}
          options={[
            { value: "", label: t("settings.chooseProvider") },
            ...providers.map((p) => ({
              value: p.name,
              label: p.name,
              description: `${p.provider} · ${p.has_api_key ? t("settings.providerConfigured") : t("settings.providerNotConfigured")}`,
            })),
          ]}
        />
        {providers.length === 0 && (
          <p className="text-xs text-warning-text mt-1">
            {t("settings.noAvailableProviders")}
          </p>
        )}
      </div>


      <div>
        <label className="block text-sm font-medium text-text-primary mb-1.5">
          {t("settings.modelName")}
        </label>
        <input
          type="text"
          aria-label={t("settings.modelName")}
          disabled={submitting}
          value={modelName}
          onChange={(e) => {
            setModelName(e.target.value);
            clearCapacityDraft();
          }}
          placeholder={t("settings.modelNamePlaceholder")}
          required
          className="w-full rounded-xl border border-border-default px-3.5 py-2.5 text-sm bg-surface-primary"
        />
      </div>

      <div>
        <label className="flex items-center gap-3 cursor-pointer">
          <div className="relative">
            <input
              type="checkbox"
              checked={supportsImage}
              onChange={(e) => setSupportsImage(e.target.checked)}
              className="sr-only"
            />
            <div className={`w-9 h-5 rounded-full transition-colors ${supportsImage ? "bg-primary-500" : "bg-border-default"}`} />
            <div className={`absolute top-0.5 left-0.5 w-4 h-4 bg-surface-primary rounded-full shadow-sm transition-transform ${supportsImage ? "translate-x-4" : "translate-x-0"}`} />
          </div>
          <span className="text-sm font-medium text-text-primary">
            {t("settings.imageInput")}
          </span>
          <span className="text-xs text-text-muted">
            {t("settings.imageInputDescription")}
          </span>
        </label>
      </div>

      <ModelCapacityFields
        capacity={capacitySelection?.capacity}
        saved={savedSelection}
        values={capacityOverrides}
        onChange={(key, value) => {
          setCapacityOverrides((previous) => ({ ...previous, [key]: value }));
          setCapacityInvalid(false);
        }}
        onRefresh={capacitySelection && onRefreshCapacity ? () => void refreshCapacity(capacitySelection.id) : undefined}
        refreshing={refreshingId !== null}
        disabled={submitting}
        error={capacitySelection && refreshError?.id === capacitySelection.id ? refreshError.message : null}
        invalid={capacityInvalid}
      />

      <details
        className="rounded-xl border border-border-default p-4"
        open={jsonError || undefined}
        onInvalidCapture={(event) => {
          // Reveal synchronously so native validation can focus the invalid field.
          event.currentTarget.open = true;
        }}
      >
        <summary className="text-sm font-semibold">{t("settings.advancedTab")}</summary>
        <div className="mt-5 space-y-5">
      {(selectedProvider === "OpenAI" || selectedProvider === "OpenAI Compatible") && <div>
        <label htmlFor="api-mode" className="block text-sm font-medium mb-1.5">{t("settings.apiMode")}</label>
        <Select<ApiMode> id="api-mode" className="w-full" triggerClassName="h-[42px] rounded-xl px-3.5" value={apiMode} disabled={submitting} onChange={setApiMode}
          options={[{ value: "auto", label: t("settings.apiAuto") }, { value: "responses", label: "Responses" }, { value: "chat_completions", label: "Chat Completions" }]} />
      </div>}
      <ThinkingControl provider={selectedProvider} value={thinkingValue} onChange={setThinking} disabled={submitting} />
      <div>
        <label htmlFor="advanced-params" className="block text-sm font-medium mb-1.5">{t("settings.advancedParams")}</label>
        <textarea id="advanced-params" className="w-full rounded-xl border border-border-default px-3.5 py-2.5 font-mono text-sm" rows={4} value={extraJson} disabled={submitting} onChange={(e) => setExtraJson(e.target.value)} />
        <p className="text-xs text-text-muted">{t("settings.advancedHelp")}</p>
        {jsonError && <p role="alert" className="text-xs text-error-text">{t("settings.invalidJson")}</p>}
      </div>
        </div>
      </details>
      <div className="flex gap-3 pt-2">
        <Button
          type="submit"
          disabled={submitting || !providerName || !modelName}
          className="flex-1"
        >
          {submitting ? t("common.saving") : isEdit ? t("settings.save") : t("common.create")}
        </Button>
        <Button
          type="button"
          variant="secondary"
          onClick={onCancel}
          disabled={submitting}
          className="flex-1"
        >
          {t("common.cancel")}
        </Button>
      </div>
    </form>
  );
}
