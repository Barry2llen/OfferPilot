import { ChevronDown, Image } from "lucide-react";
import { useState, useEffect, useMemo, type FormEvent } from "react";
import { useTranslation } from "react-i18next";
import Select from "@/app/components/ui/select";
import ThinkingControl from "@/app/components/settings/thinking-control";
import ModelCapacityFields from "./model-capacity-fields";
import ModelIdField, { ModelReference } from "./model-id-field";
import { CatalogSelect } from "./model-catalog";
import { MetadataLink, OnlineModels } from "./model-discovery";
import InputCapabilities from "./input-capabilities";
import ProviderIcon from "./provider-icon";
import { findBuiltInProvider, providerIconId } from "@/app/lib/provider-preset";
import { defaultThinkingType } from "@/app/lib/thinking";
import { modelProvidersApi } from "@/app/lib/api/model-providers";
import { capacityOverrideKeys, maxCapacityOverride } from "@/app/lib/api/model-selections";
import type {
  CatalogLink,
  ModelCatalog,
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
  catalog?: ModelCatalog | null;
  id: string;
  initial?: ModelSelectionResponse;
  providers?: ModelProviderResponse[];
  defaultProviderName?: string;
  selections?: readonly ModelSelectionResponse[];
  onRefreshCapacity?: (id: number) => Promise<ModelSelectionResponse>;
  onSubmit: (data: ModelSelectionCreate | ModelSelectionUpdate) => Promise<void>;
  submitting: boolean;
}

const discoveryProtocolKeys = ["previous_response_id", "text", "context_management", "include", "reasoning", "truncation"];

function parseExtraParams(json: string): Record<string, unknown> | null {
  try {
    const value: unknown = JSON.parse(json);
    if (value === null || typeof value !== "object" || Array.isArray(value)) return null;
    return value as Record<string, unknown>;
  } catch {
    return null;
  }
}

export default function SelectionForm({
  catalog,
  id,
  initial,
  providers: providedProviders,
  defaultProviderName,
  selections,
  onRefreshCapacity,
  onSubmit,
  submitting,
}: SelectionFormProps) {
  const { t } = useTranslation();
  const [providerName, setProviderName] = useState(
    initial?.provider.name || defaultProviderName || ""
  );
  const [model, setModel] = useState({ id: initial?.model_name ?? "", fromCatalog: false });
  const modelName = model.id;
  const [linkDraft, setLinkDraft] = useState<CatalogLink | null>();
  const [displayName, setDisplayName] = useState(initial?.display_name ?? "");
  const [browseId, setBrowseId] = useState<string>();
  const [supportsImage, setSupportsImage] = useState(
    initial?.supports_image_input || false
  );
  const [apiMode, setApiMode] = useState<ApiMode>(initial?.api_mode ?? "auto");
  const [thinking, setThinking] = useState<ThinkingSettings | null>(initial?.thinking ?? null);
  const [extraJson, setExtraJson] = useState(JSON.stringify(initial?.extra_params ?? {}, null, 2));
  const [jsonError, setJsonError] = useState(false);
  const [providerRequired, setProviderRequired] = useState(false);
  const [capacityOverrides, setCapacityOverrides] = useState<Partial<Record<CapacityOverrideKey, string>>>({});
  const [invalidOverride, setInvalidOverride] = useState<CapacityOverrideKey | null>(null);
  const [refreshingId, setRefreshingId] = useState<number | null>(null);
  const [refreshError, setRefreshError] = useState<{ id: number; message: string } | null>(null);
  const [refreshedSelection, setRefreshedSelection] = useState<ModelSelectionResponse | null>(null);
  const [fetchedProviders, setFetchedProviders] = useState<
    ModelProviderResponse[]
  >([]);

  const providers = providedProviders ?? fetchedProviders;
  const connection = initial?.provider.name === providerName
    ? initial.provider
    : providers.find((provider) => provider.name === providerName);
  const selectedProvider = connection?.provider ?? "";
  const supportsApiMode = selectedProvider === "OpenAI" || selectedProvider === "OpenAI Compatible";
  const extraParams = useMemo(() => parseExtraParams(extraJson), [extraJson]);
  const discoveryOptions = supportsApiMode && apiMode === "auto" && extraParams
    ? Object.fromEntries(discoveryProtocolKeys
      .filter((key) => Object.hasOwn(extraParams, key))
      .map((key) => [key, extraParams[key]]))
    : {};
  const builtIn = connection && findBuiltInProvider(connection, catalog);
  const catalogId = builtIn?.id ?? browseId ?? connection?.catalog_provider_id ?? "";
  const directory = catalog?.providers.find((item) => item.id === catalogId);
  const allowCatalogSelection = catalog?.version && connection && !builtIn;
  const selectedModel = directory?.models.find((model) => model.id === modelName);
  const thinkingValue = thinking ?? { type: defaultThinkingType(selectedProvider), value: null };
  const matchesModel = (item: ModelSelectionResponse) => (
    item.provider.name === providerName && item.model_name === modelName
  );
  const savedSelection = selections?.find(matchesModel) ?? (initial && matchesModel(initial) ? initial : undefined);
  const capacitySelection = savedSelection && ((savedSelection.api_mode ?? "auto") === apiMode)
    ? (refreshedSelection?.id === savedSelection.id && matchesModel(refreshedSelection) && (refreshedSelection.api_mode ?? "auto") === apiMode
      ? refreshedSelection : savedSelection)
    : undefined;

  const link = linkDraft === undefined ? savedSelection?.catalog_model : linkDraft;
  const linkChanged = (link?.model_id !== savedSelection?.catalog_model?.model_id
    || link?.provider_id !== savedSelection?.catalog_model?.provider_id);
  const showLink = !!modelName.trim() && (!builtIn || !selectedModel || !!link);

  const clearCapacityDraft = () => {
    setLinkDraft(undefined);
    setCapacityOverrides({});
    setInvalidOverride(null);
    setRefreshError(null);
  };

  function chooseId(value: string, source: "manual" | "catalog" | "online") {
    setModel({ id: value, fromCatalog: source === "catalog" });
    if (value !== modelName) clearCapacityDraft();
  }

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

  const providerId = `${id}-provider`;
  const modelId = `${id}-model`;
  const imageDescriptionId = `${id}-image-description`;
  const apiModeId = `${id}-api-mode`;
  const paramsId = `${id}-params`;

  const handleSubmit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (submitting) return;
    const form = event.currentTarget;
    if (!providerName) {
      setProviderRequired(true);
      revealField(form, providerId);
      return;
    }
    const changedOverrides: ModelCapacityOverrides = {};
    for (const key of capacityOverrideKeys) {
      const draft = capacityOverrides[key];
      if (draft === undefined) continue;
      const value = draft === "" ? null : Number(draft);
      if (value !== null && (!/^\d+$/.test(draft) || value < 1 || value > maxCapacityOverride)) {
        setInvalidOverride(key);
        revealField(form, key);
        return;
      }
      changedOverrides[key] = value;
    }
    setInvalidOverride(null);
    if (extraParams === null) {
      setJsonError(true);
      revealField(form, paramsId);
      return;
    }
    setJsonError(false);
    await onSubmit({
      provider_name: providerName,
      model_name: modelName,
      display_name: displayName.trim() || null,
      supports_image_input: supportsImage,
      api_mode: apiMode,
      thinking: thinking === null || thinking.value === null ? null : thinking,
      extra_params: extraParams,
      ...(linkDraft !== undefined ? { catalog_model: linkDraft } : {}),
      ...changedOverrides,
    });
  };

  return (
    <form id={id} onSubmit={handleSubmit} className="@container space-y-4">
      <div className="grid gap-3 @min-[26rem]:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
        <div className={allowCatalogSelection ? "min-w-0" : "col-span-full min-w-0"}>
          <label htmlFor={providerId} className="mb-1.5 block text-sm font-medium">{t("settings.modelProvider")}</label>
          <Select
            id={providerId}
            disabled={submitting}
            value={providerName}
            onChange={(value) => {
              const next = providers.find((item) => item.name === value);
              const target = next && findBuiltInProvider(next, catalog);
              if (model.fromCatalog && target && !target.models.some((item) => item.id === model.id)) {
                setModel({ id: "", fromCatalog: false });
              }
              setProviderName(value);
              setBrowseId(undefined);
              setProviderRequired(false);
              setThinking(null);
              setApiMode("auto");
              clearCapacityDraft();
            }}
            className="w-full"
            triggerClassName="h-10 rounded-lg px-3"
            placeholder={t("settings.chooseProvider")}
            options={providers.map((provider) => ({
              value: provider.name,
              label: provider.name,
              icon: <ProviderIcon id={providerIconId(provider, catalog)} size={16} />,
              description: `${provider.provider} · ${provider.has_api_key ? t("settings.providerConfigured") : t("settings.providerNotConfigured")}`,
            }))}
          />
          {providers.length === 0 ? (
            <p className="mt-1 text-xs text-warning-text">{t("settings.noAvailableProviders")}</p>
          ) : providerRequired && (
            <p role="alert" className="mt-1 text-xs text-error-text">{t("settings.chooseProvider")}</p>
          )}
        </div>
        {allowCatalogSelection && (
          <div className="min-w-0">
            <div className="mb-1.5 text-sm font-medium">{t("catalog.browse")}</div>
            <CatalogSelect catalog={catalog} value={catalogId} onChange={setBrowseId}
              disabled={submitting} mode="browse" />
          </div>
        )}
        <div className="col-span-full min-w-0">
          <ModelIdField
            key={`${providerName}:${catalogId}`}
            directory={directory}
            id={modelId}
            value={modelName}
            disabled={submitting}
            onChange={chooseId}
            online={connection && (
              <OnlineModels
                key={JSON.stringify([providerName, apiMode, discoveryOptions])}
                provider={providerName}
                mode={apiMode}
                extraParams={discoveryOptions}
                disabled={submitting}
                value={modelName}
                onSelect={(value) => chooseId(value, "online")}
              />
            )}
          />
        </div>
        <div className="col-span-full min-w-0">
          <div className="mb-1.5 flex items-baseline gap-1.5 text-sm">
            <label htmlFor={`${id}-display-name`} className="font-medium">{t("settings.displayName")}</label>
            <span className="text-xs text-text-muted">{t("common.optional")}</span>
          </div>
          <input
            id={`${id}-display-name`}
            type="text"
            autoComplete="off"
            maxLength={255}
            value={displayName}
            disabled={submitting}
            onChange={(event) => setDisplayName(event.target.value)}
            placeholder={t("settings.displayNamePlaceholder")}
            className="h-10 w-full rounded-lg border border-border-default bg-surface-primary px-3 text-sm disabled:opacity-50"
          />
        </div>
      </div>
      {showLink ? (
        <MetadataLink catalog={catalog} modelId={modelName} link={link} browseId={catalogId}
          disabled={submitting} onChange={setLinkDraft} />
      ) : selectedModel && <ModelReference model={selectedModel} />}
      {linkChanged && <p role="status" className="text-xs text-text-secondary">{t("discovery.pending")}</p>}
      {capacitySelection?.metadata && !linkChanged && (
        <section className="space-y-2">
          <h3 className="text-sm font-medium">{t("discovery.inputs")}</h3>
          <InputCapabilities metadata={capacitySelection.metadata} />
        </section>
      )}

      <label className="flex cursor-pointer items-center gap-3 rounded-xl border border-border-default px-3.5 py-2.5 has-disabled:cursor-default has-disabled:opacity-60">
        <Image aria-hidden="true" size={17} className="shrink-0 text-text-muted" />
        <span className="min-w-0 flex-1">
          <span id={`${id}-image-label`} className="block text-sm font-medium">{t("settings.imageInput")}</span>
          <span id={imageDescriptionId} className="block text-xs text-text-muted">{t("settings.imageInputDescription")}</span>
        </span>
        <input
          type="checkbox"
          role="switch"
          aria-labelledby={`${id}-image-label`}
          aria-describedby={imageDescriptionId}
          checked={supportsImage}
          disabled={submitting}
          onChange={(event) => setSupportsImage(event.target.checked)}
          className="peer sr-only"
        />
        <span aria-hidden="true" className="relative h-5 w-9 shrink-0 rounded-full border border-border-default bg-surface-secondary transition-colors after:absolute after:top-0.5 after:left-0.5 after:size-3.5 after:rounded-full after:bg-text-muted after:transition-transform peer-checked:border-text-primary peer-checked:bg-text-primary peer-checked:after:translate-x-4 peer-checked:after:bg-on-accent peer-focus-visible:outline-2 peer-focus-visible:outline-offset-2" />
      </label>

      <ModelCapacityFields
        capacity={linkChanged ? undefined : capacitySelection?.capacity}
        saved={savedSelection}
        values={capacityOverrides}
        onChange={(key, value) => {
          setCapacityOverrides((previous) => ({ ...previous, [key]: value }));
          if (invalidOverride === key) setInvalidOverride(null);
        }}
        onRefresh={!linkChanged && capacitySelection && onRefreshCapacity ? () => void refreshCapacity(capacitySelection.id) : undefined}
        refreshing={refreshingId !== null}
        disabled={submitting}
        error={capacitySelection && refreshError?.id === capacitySelection.id ? refreshError.message : null}
        invalidField={invalidOverride}
      />

      <details
        className="group rounded-xl border border-border-default"
        onInvalidCapture={(event) => {
          // Reveal synchronously so native validation can focus the invalid field.
          event.currentTarget.open = true;
        }}
      >
        <summary className="flex min-h-11 cursor-pointer list-none items-center justify-between gap-3 rounded-xl px-3.5 py-2.5 text-sm font-medium hover:bg-surface-secondary [&::-webkit-details-marker]:hidden">
          {t("settings.advancedRequestSettings")}
          <ChevronDown aria-hidden="true" size={16} className="shrink-0 text-text-muted transition-transform group-open:rotate-180" />
        </summary>
        <div className="space-y-4 border-t border-border-default p-3.5">
          {supportsApiMode && (
            <div>
              <label htmlFor={apiModeId} className="mb-1.5 block text-sm font-medium">{t("settings.apiMode")}</label>
              <Select<ApiMode> id={apiModeId} className="w-full" triggerClassName="h-10 rounded-lg px-3" value={apiMode} disabled={submitting} onChange={setApiMode}
                options={[{ value: "auto", label: t("settings.apiAuto") }, { value: "responses", label: "Responses" }, { value: "chat_completions", label: "Chat Completions" }]} />
            </div>
          )}
          <ThinkingControl provider={selectedProvider} value={thinkingValue} onChange={setThinking} disabled={submitting} />
          <div>
            <label htmlFor={paramsId} className="mb-1.5 block text-sm font-medium">{t("settings.advancedParams")}</label>
            <textarea
              id={paramsId}
              className="block w-full resize-y rounded-lg border border-border-default px-3 py-2 font-mono text-sm aria-invalid:border-error-text"
              rows={4}
              value={extraJson}
              disabled={submitting}
              spellCheck={false}
              aria-invalid={jsonError || undefined}
              aria-describedby={jsonError ? `${paramsId}-error` : `${paramsId}-help`}
              onChange={(event) => {
                setExtraJson(event.target.value);
                setJsonError(false);
              }}
            />
            {jsonError ? (
              <p id={`${paramsId}-error`} role="alert" className="mt-1.5 text-xs text-error-text">{t("settings.invalidJson")}</p>
            ) : (
              <p id={`${paramsId}-help`} className="mt-1.5 text-xs text-text-muted">
                {t(selectedProvider === "OpenAI Compatible" ? "settings.advancedCompatibleHelp" : "settings.advancedHelp")}
              </p>
            )}
          </div>
        </div>
      </details>
    </form>
  );
}

function revealField(form: HTMLFormElement, name: string) {
  const field = form.elements.namedItem(name);
  if (!(field instanceof HTMLElement)) return;
  const disclosure = field.closest("details");
  if (disclosure) disclosure.open = true;
  field.focus();
}
