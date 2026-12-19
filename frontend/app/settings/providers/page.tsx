import { FileText, Image } from "lucide-react";
import { useCallback, useEffect, useId, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { modelProvidersApi } from "@/app/lib/api/model-providers";
import { modelCatalogApi } from "@/app/lib/api/model-catalog";
import { modelSelectionsApi } from "@/app/lib/api/model-selections";
import { useAsyncData } from "@/app/hooks/use-async-data";
import { useToast } from "@/app/components/ui/toast";
import ProviderForm from "@/app/components/settings/provider-form";
import ProviderIcon from "@/app/components/settings/provider-icon";
import { findProviderPreset } from "@/app/lib/provider-preset";
import SelectionForm from "@/app/components/settings/selection-form";
import FormDrawer from "@/app/components/ui/form-drawer";
import ConfirmDialog from "@/app/components/ui/confirm-dialog";
import Badge from "@/app/components/ui/badge";
import Button from "@/app/components/ui/button";
import { Skeleton } from "@/app/components/ui/skeleton";
import { formatLocaleNumber } from "@/app/lib/i18n";
import type {
  ModelProviderResponse,
  ModelProviderCreate,
  ModelProviderUpdate,
  ModelSelectionResponse,
  ModelSelectionCreate,
  ModelSelectionUpdate,
} from "@/app/lib/api/types";

interface ModelConfigData {
  providers: ModelProviderResponse[];
  selections: ModelSelectionResponse[];
}

const EMPTY_PROVIDERS: ModelProviderResponse[] = [];
const EMPTY_SELECTIONS: ModelSelectionResponse[] = [];

export default function ProvidersPage() {
  const { t } = useTranslation();
  const { data, loading, error, refetch, refresh } = useAsyncData<ModelConfigData>(
    async () => {
      const [providers, selections] = await Promise.all([
        modelProvidersApi.list(),
        modelSelectionsApi.list(),
      ]);
      return { providers, selections };
    },
  );
  const { addToast } = useToast();
  const { data: catalog } = useAsyncData(modelCatalogApi.read);
  const providers = data?.providers ?? EMPTY_PROVIDERS;
  const selections = data?.selections ?? EMPTY_SELECTIONS;

  const [selectedProviderName, setSelectedProviderName] = useState<
    string | null
  >(null);
  useEffect(() => {
    setSelectedProviderName((current) => {
      if (current && providers.some((provider) => provider.name === current)) {
        return current;
      }
      return providers[0]?.name ?? null;
    });
  }, [providers]);

  const selectedProvider = providers.find(
    (provider) => provider.name === selectedProviderName,
  );
  const selectionsByProvider = useMemo(() => {
    const grouped = new Map<string, ModelSelectionResponse[]>();
    for (const selection of selections) {
      const providerName = selection.provider.name;
      const items = grouped.get(providerName) ?? [];
      items.push(selection);
      grouped.set(providerName, items);
    }
    return grouped;
  }, [selections]);
  const selectedProviderSelections = selectedProvider
    ? selectionsByProvider.get(selectedProvider.name) ?? EMPTY_SELECTIONS
    : EMPTY_SELECTIONS;

  const [providerDrawerOpen, setProviderDrawerOpen] = useState(false);
  const [selectionDrawerOpen, setSelectionDrawerOpen] = useState(false);
  const [highlightProvider, setHighlightProvider] = useState<string | null>(
    null,
  );
  const [editingProvider, setEditingProvider] =
    useState<ModelProviderResponse | null>(null);
  const [editingSelection, setEditingSelection] =
    useState<ModelSelectionResponse | null>(null);
  const [defaultProviderName, setDefaultProviderName] = useState("");
  const [providerSubmitting, setProviderSubmitting] = useState(false);
  const [selectionSubmitting, setSelectionSubmitting] = useState(false);
  const [selectionSubmitError, setSelectionSubmitError] = useState<string | null>(null);
  const selectionFormId = useId();
  const [deletingProvider, setDeletingProvider] = useState<string | null>(null);
  const [deletingSelection, setDeletingSelection] = useState<number | null>(
    null,
  );
  const [confirmProviderDelete, setConfirmProviderDelete] =
    useState<ModelProviderResponse | null>(null);
  const [confirmSelectionDelete, setConfirmSelectionDelete] =
    useState<ModelSelectionResponse | null>(null);

  const handleProviderCreate = () => {
    setEditingProvider(null);
    setProviderDrawerOpen(true);
  };

  const handleProviderEdit = (provider: ModelProviderResponse) => {
    setEditingProvider(provider);
    setProviderDrawerOpen(true);
  };

  const handleSelectionCreate = (providerName: string) => {
    setEditingSelection(null);
    setSelectionSubmitError(null);
    setDefaultProviderName(providerName);
    setSelectionDrawerOpen(true);
  };

  const handleSelectionEdit = (selection: ModelSelectionResponse) => {
    setEditingSelection(selection);
    setSelectionSubmitError(null);
    setDefaultProviderName(selection.provider.name);
    setSelectionDrawerOpen(true);
  };

  const handleProviderSubmit = useCallback(
    async (formData: ModelProviderCreate | ModelProviderUpdate) => {
      setProviderSubmitting(true);
      try {
        if (editingProvider) {
          await modelProvidersApi.update(
            editingProvider.name,
            formData as ModelProviderUpdate,
          );
          addToast(t("settings.providerUpdated"), "success");
        } else {
          const createData = formData as ModelProviderCreate;
          await modelProvidersApi.create(createData);
          setSelectedProviderName(createData.name);
          setHighlightProvider(createData.name);
          addToast(t("settings.providerCreated"), "success");
          window.setTimeout(() => setHighlightProvider(null), 3000);
        }
        setProviderDrawerOpen(false);
        refetch();
      } catch (err: unknown) {
        const msg =
          err instanceof Error ? err.message : t("settings.operationFailed");
        addToast(msg, "error");
      } finally {
        setProviderSubmitting(false);
      }
    },
    [editingProvider, refetch, addToast, t],
  );

  const handleSelectionSubmit = useCallback(
    async (formData: ModelSelectionCreate | ModelSelectionUpdate) => {
      setSelectionSubmitError(null);
      setSelectionSubmitting(true);
      try {
        if (editingSelection) {
          await modelSelectionsApi.update(
            editingSelection.id,
            formData as ModelSelectionUpdate,
          );
          addToast(t("settings.selectionUpdated"), "success");
        } else {
          await modelSelectionsApi.create(formData as ModelSelectionCreate);
          addToast(t("settings.selectionCreated"), "success");
        }
        if (formData.provider_name) setSelectedProviderName(formData.provider_name);
        setSelectionDrawerOpen(false);
        refetch();
      } catch (err: unknown) {
        const msg =
          err instanceof Error ? err.message : t("settings.operationFailed");
        setSelectionSubmitError(msg);
      } finally {
        setSelectionSubmitting(false);
      }
    },
    [editingSelection, refetch, addToast, t],
  );

  const handleProviderDelete = async () => {
    if (!confirmProviderDelete) return;
    const deletedName = confirmProviderDelete.name;
    const deletedIndex = providers.findIndex(
      (provider) => provider.name === deletedName,
    );
    const fallbackProvider =
      providers.find(
        (provider, index) => index > deletedIndex && provider.name !== deletedName,
      ) ??
      providers.find(
        (provider, index) => index < deletedIndex && provider.name !== deletedName,
      );

    setDeletingProvider(deletedName);
    try {
      await modelProvidersApi.delete(deletedName);
      if (selectedProviderName === deletedName) {
        setSelectedProviderName(fallbackProvider?.name ?? null);
      }
      addToast(t("settings.providerDeleted"), "success");
      setConfirmProviderDelete(null);
      refetch();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : t("settings.deleteFailed");
      addToast(msg, "error");
    } finally {
      setDeletingProvider(null);
    }
  };

  const handleSelectionDelete = async () => {
    if (!confirmSelectionDelete) return;
    setDeletingSelection(confirmSelectionDelete.id);
    try {
      await modelSelectionsApi.delete(confirmSelectionDelete.id);
      addToast(t("settings.selectionDeleted"), "success");
      setConfirmSelectionDelete(null);
      refetch();
    } catch (err: unknown) {
      const msg = err instanceof Error ? err.message : t("settings.deleteFailed");
      addToast(msg, "error");
    } finally {
      setDeletingSelection(null);
    }
  };

  if (loading) {
    return (
      <div className="space-y-4">
        <div className="flex justify-end">
          <Skeleton className="h-10 w-28 rounded-xl" />
        </div>
        <div className="grid gap-4 lg:grid-cols-[240px_minmax(0,1fr)]">
          <Skeleton className="h-72 rounded-[20px]" />
          <Skeleton className="h-72 rounded-[20px]" />
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="py-20 text-center">
        <p className="mb-4 text-sm text-error-text">{error}</p>
        <Button variant="secondary" onClick={refetch}>
          {t("common.retry")}
        </Button>
      </div>
    );
  }

  return (
    <div className="flex flex-1 flex-col gap-5">
      {providers.length === 0 ? (
        <div className="rounded-[20px] border-2 border-dashed border-border-default px-5 py-16 text-center">
          <p className="mb-3 text-sm text-text-muted">{t("settings.noProviders")}</p>
          <Button variant="secondary" onClick={handleProviderCreate}>
            {t("settings.createFirstProvider")}
          </Button>
        </div>
      ) : (
        <div className="grid flex-1 gap-4 lg:grid-cols-[240px_minmax(0,1fr)]">
          <section aria-labelledby="settings-providers-title" className="min-w-0">
            <div className="mb-3 flex items-center justify-between gap-3 px-1">
              <h2
                id="settings-providers-title"
                className="text-sm font-semibold text-text-primary"
              >
                {t("settings.providersTitle")}
              </h2>
              <span className="text-xs text-text-muted">
                {t("settings.providerCount", {
                  count: providers.length,
                })}
              </span>
            </div>
            <Button variant="ghost" size="sm" onClick={handleProviderCreate} className="mb-3 w-full justify-start">+ {t("settings.addProvider")}</Button>
            <div className="space-y-1">
              {providers.map((provider) => (
                <ProviderListItem
                  key={provider.name}
                  provider={provider}
                  iconId={findProviderPreset(provider, catalog)?.id ?? provider.provider}
                  modelCount={
                    selectionsByProvider.get(provider.name)?.length ?? 0
                  }
                  selected={selectedProviderName === provider.name}
                  highlight={highlightProvider === provider.name}
                  onSelect={() => setSelectedProviderName(provider.name)}
                />
              ))}
            </div>
          </section>

          {selectedProvider ? (
            <ProviderModelsPanel
              provider={selectedProvider}
              iconId={findProviderPreset(selectedProvider, catalog)?.id ?? selectedProvider.provider}
              selections={selectedProviderSelections}
              deletingSelection={deletingSelection}
              onAddModel={() => handleSelectionCreate(selectedProvider.name)}
              onEditProvider={handleProviderEdit}
              onDeleteProvider={setConfirmProviderDelete}
              onEditSelection={handleSelectionEdit}
              onDeleteSelection={setConfirmSelectionDelete}
            />
          ) : null}
        </div>
      )}

      <FormDrawer
        busy={providerSubmitting}
        open={providerDrawerOpen}
        title={
          editingProvider
            ? t("settings.editProvider")
            : t("settings.addProviderTitle")
        }
        onClose={() => setProviderDrawerOpen(false)}
      >
        <ProviderForm
          catalog={catalog}
          initial={editingProvider ?? undefined}
          onSubmit={handleProviderSubmit}
          onCancel={() => setProviderDrawerOpen(false)}
          submitting={providerSubmitting}
        />
      </FormDrawer>

      <FormDrawer
        busy={selectionSubmitting}
        open={selectionDrawerOpen}
        title={
          editingSelection
            ? t("settings.editSelection")
            : t("settings.addSelection")
        }
        onClose={() => setSelectionDrawerOpen(false)}
        footer={
          <div className="w-full space-y-2">
            {selectionSubmitError && (
              <p role="alert" className="max-h-24 overflow-y-auto rounded-lg bg-error-bg px-3 py-2 text-sm wrap-anywhere text-error-text">
                {selectionSubmitError}
              </p>
            )}
            <div className="flex flex-wrap justify-end gap-2 max-[400px]:*:flex-1">
              <Button type="button" variant="secondary" disabled={selectionSubmitting || !selectionDrawerOpen} onClick={() => setSelectionDrawerOpen(false)}>
                {t("common.cancel")}
              </Button>
              <Button type="submit" form={selectionFormId} disabled={selectionSubmitting || !selectionDrawerOpen || !providers.length}>
                {t(selectionSubmitting ? "common.saving" : editingSelection ? "settings.save" : "common.create")}
              </Button>
            </div>
          </div>
        }
      >
        <SelectionForm
          catalog={catalog}
          id={selectionFormId}
          initial={editingSelection ?? undefined}
          providers={providers}
          defaultProviderName={defaultProviderName}
          selections={selections}
          onRefreshCapacity={async (id) => {
            const updated = await modelSelectionsApi.refreshCapacity(id);
            refresh((message) => addToast(message, "error"));
            return updated;
          }}
          onSubmit={handleSelectionSubmit}
          submitting={selectionSubmitting}
        />
      </FormDrawer>

      <ConfirmDialog
        open={!!confirmProviderDelete}
        title={t("settings.deleteProviderTitle")}
        message={t("settings.deleteProviderMessage", {
          name: confirmProviderDelete?.name,
        })}
        confirmLabel={t("settings.delete")}
        variant="danger"
        onConfirm={handleProviderDelete}
        onCancel={() => setConfirmProviderDelete(null)}
        loading={!!deletingProvider}
      />

      <ConfirmDialog
        open={!!confirmSelectionDelete}
        title={t("settings.deleteSelectionTitle")}
        message={t("settings.deleteSelectionMessage", {
          name: confirmSelectionDelete && selectionDescription(confirmSelectionDelete),
        })}
        confirmLabel={t("settings.delete")}
        variant="danger"
        onConfirm={handleSelectionDelete}
        onCancel={() => setConfirmSelectionDelete(null)}
        loading={!!deletingSelection}
      />
    </div>
  );
}

function selectionDescription({ provider, model_name, display_name }: ModelSelectionResponse) {
  const label = display_name && display_name !== model_name ? `${display_name} · ${model_name}` : model_name;
  return `${provider.name} / ${label}`;
}

function ProviderListItem({ provider, iconId, modelCount, selected, highlight, onSelect }: {
  provider: ModelProviderResponse;
  iconId: string;
  modelCount: number;
  selected: boolean;
  highlight: boolean;
  onSelect: () => void;
}) {
  const { t } = useTranslation();
  return <button type="button" onClick={onSelect} aria-pressed={selected}
    className={`provider-list-row ${selected ? "is-selected" : ""} ${highlight ? "ring-2 ring-primary-500" : ""}`}>
    <span className="flex items-center gap-3">
      <ProviderIcon id={iconId} size={22} />
      <span className="min-w-0">
        <span className="block truncate text-sm font-semibold">{provider.name}</span>
        <span className="mt-1 block text-xs text-text-secondary">{provider.provider}</span>
      </span>
    </span>
    <span className="mt-3 flex flex-wrap items-center gap-2 text-xs text-text-muted">
      <span className={`h-1.5 w-1.5 rounded-full ${provider.has_api_key ? "bg-success-text" : "bg-warning-text"}`} />
      {t(provider.has_api_key ? "settings.configuredKey" : "settings.unconfiguredKey")}
      <span>· {t("settings.modelCount", { count: modelCount })}</span>
    </span>
  </button>;
}

function ProviderModelsPanel({ provider, iconId, selections, deletingSelection, onAddModel, onEditProvider, onDeleteProvider, onEditSelection, onDeleteSelection }: {
  provider: ModelProviderResponse;
  iconId: string;
  selections: ModelSelectionResponse[];
  deletingSelection: number | null;
  onAddModel: () => void;
  onEditProvider: (provider: ModelProviderResponse) => void;
  onDeleteProvider: (provider: ModelProviderResponse) => void;
  onEditSelection: (selection: ModelSelectionResponse) => void;
  onDeleteSelection: (selection: ModelSelectionResponse) => void;
}) {
  const { t } = useTranslation();
  return <section className="provider-model-panel">
    <header className="flex flex-wrap items-start justify-between gap-3">
      <div className="flex min-w-0 grow basis-44 items-center gap-3">
        <ProviderIcon id={iconId} size={28} />
        <div className="min-w-0">
          <h2 className="wrap-anywhere text-xl font-semibold">{provider.name}</h2>
          <p className="mt-1 text-sm text-text-secondary">{provider.provider}</p>
        </div>
      </div>
      <div className="flex flex-wrap gap-1">
        <Button variant="secondary" size="sm" onClick={() => onEditProvider(provider)}>{t("settings.editProvider")}</Button>
        <Button size="sm" onClick={onAddModel}>{t("settings.addModel")}</Button>
        <Button variant="ghost" size="sm" onClick={() => onDeleteProvider(provider)} className="text-error-text">{t("common.delete")}</Button>
      </div>
    </header>
    {provider.base_url && <p className="my-5 break-all border-y border-border-default py-3 text-sm text-text-secondary">{provider.base_url}</p>}
    <div className="mt-6">
      <h3 className="mb-4 text-sm font-semibold">{t("settings.modelSelections")} <span className="ml-2 font-normal text-text-muted">{t("settings.modelCount", { count: selections.length })}</span></h3>
      {selections.length === 0 ? <div className="border-y border-border-default py-8 text-center text-sm text-text-muted">{t("settings.noProviderModels")}</div> : <div className="model-table">
        <div className="model-table-head" aria-hidden="true"><span>{t("catalog.modelId")}</span><span>{t("settings.imageInput")}</span><span>{t("settings.thinking")}</span><span /></div>
        {selections.map((selection) => {
          const thinking = selection.thinking?.value;
          const thinkingLabel = thinking === null || thinking === undefined ? t("settings.providerDefault") : typeof thinking === "number" ? formatLocaleNumber(thinking) : t(`settings.thinkingValue_${thinking}`);
          return <div key={selection.id} className="model-table-row">
            <div className="model-name min-w-0 wrap-anywhere">
              <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
                <h4 className="min-w-0 text-sm font-medium">{selection.model_name}</h4>
                {!selection.provider.has_api_key && <Badge variant="warning" size="sm">{t("settings.missingKey")}</Badge>}
              </div>
              {selection.display_name && selection.display_name !== selection.model_name && (
                <p className="mt-1 text-xs text-text-secondary">{selection.display_name}</p>
              )}
            </div>
            <div className="model-capability flex items-center gap-2 text-xs text-text-secondary"><ModelCapabilityIcon supportsImage={selection.supports_image_input} /><span>{t(selection.supports_image_input ? "settings.imageSupported" : "settings.textOnly")}</span></div>
            <p className="model-thinking text-xs text-text-secondary">{thinkingLabel}</p>
            <div className="model-actions flex items-center gap-1"><Button variant="ghost" size="sm" onClick={() => onEditSelection(selection)}>{t("common.edit")}</Button><Button variant="ghost" size="sm" disabled={deletingSelection === selection.id} onClick={() => onDeleteSelection(selection)} className="text-error-text">{t(deletingSelection === selection.id ? "settings.deleting" : "common.delete")}</Button></div>
          </div>;
        })}
      </div>}
    </div>
  </section>;
}

function ModelCapabilityIcon({ supportsImage }: { supportsImage: boolean }) {
  const { t } = useTranslation();
  const label = supportsImage
    ? t("settings.imageSupported")
    : t("settings.textOnly");
  const Icon = supportsImage ? Image : FileText;
  const className = supportsImage
    ? "bg-success-bg text-success-text"
    : "bg-surface-secondary text-text-muted";

  return (
    <span
      aria-label={label}
      title={label}
      className={`inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md ${className}`}
    >
      <Icon aria-hidden="true" className="h-3.5 w-3.5" strokeWidth={2} />
    </span>
  );
}
