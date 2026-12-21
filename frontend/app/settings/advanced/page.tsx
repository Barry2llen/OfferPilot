import { useState } from "react";
import { Link } from "react-router";
import { useTranslation } from "react-i18next";
import { contextCompactionSettingsApi } from "@/app/lib/api/context-compaction-settings";
import { modelCatalogApi } from "@/app/lib/api/model-catalog";
import { modelSelectionsApi } from "@/app/lib/api/model-selections";
import { useAsyncData } from "@/app/hooks/use-async-data";
import { useToast } from "@/app/components/ui/toast";
import { CatalogStatus } from "@/app/components/settings/model-catalog";
import Badge from "@/app/components/ui/badge";
import Button, { buttonClassName } from "@/app/components/ui/button";
import Card from "@/app/components/ui/card";
import Select from "@/app/components/ui/select";
import { Skeleton } from "@/app/components/ui/skeleton";
import type {
  ContextCompactionSettingsResponse,
  ContextCompactionSettingsUpdate,
  ModelCatalog,
  ModelSelectionResponse,
} from "@/app/lib/api/types";

interface AdvancedSettingsData {
  selections: ModelSelectionResponse[];
  contextCompactionSettings: ContextCompactionSettingsResponse;
}

const groups = [
  ["localStages", ["historical_tool_results", "historical_attachments", "current_turn"]],
  ["summaryStages", ["auto_compact", "summary_repair"]],
] as const;

export default function AdvancedSettingsPage() {
  const { data, loading } = useAsyncData(modelCatalogApi.read);
  const [updated, setUpdated] = useState<ModelCatalog | null>(null);

  return (
    <div className="max-w-3xl space-y-5">
      <Card padding="lg">
        <CatalogStatus catalog={updated ?? data} loading={loading} onUpdate={setUpdated} />
      </Card>
      <ContextCompactionSettings />
    </div>
  );
}

function ContextCompactionSettings() {
  const { t } = useTranslation();
  const { data, loading, error, refetch } = useAsyncData<AdvancedSettingsData>(
    async () => {
      const [selections, contextCompactionSettings] = await Promise.all([
        modelSelectionsApi.list(),
        contextCompactionSettingsApi.get(),
      ]);
      return { selections, contextCompactionSettings };
    },
  );
  const { addToast } = useToast();
  const [draftProvider, setDraftProvider] = useState<string>();
  const [saved, setSaved] = useState<ContextCompactionSettingsResponse>();
  const [pending, setPending] = useState<ContextCompactionSettingsUpdate>();

  const save = async (patch: ContextCompactionSettingsUpdate) => {
    setPending(patch);
    try {
      setSaved(await contextCompactionSettingsApi.update(patch));
      addToast(t("settings.contextCompactionUpdated"), "success");
    } catch (err: unknown) {
      addToast(err instanceof Error ? err.message : t("settings.operationFailed"), "error");
    } finally {
      setPending(undefined);
    }
  };

  if (loading) {
    return <Skeleton className="h-56 rounded-[20px]" />;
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

  if (!data) return null;
  const { selections } = data;
  const settings = { ...(saved ?? data.contextCompactionSettings), ...pending };
  const disabled = !!pending || !settings.enabled;

  const selection = selections.find(({ id }) => id === settings.model_selection_id);
  const provider = draftProvider ?? selection?.provider.name ?? "";
  const providers = [...new Set(selections.map((model) => model.provider.name))];
  const models = selections.filter((model) => model.provider.name === provider);
  const follow = t("settings.followCurrentConversationModel");

  const changeProvider = (name: string) => {
    setDraftProvider(name && name !== selection?.provider.name ? name : undefined);
    if (!name && settings.model_selection_id !== null) {
      void save({ model_selection_id: null });
    }
  };

  return (
    <Card padding="lg">
      <div className="flex items-center justify-between gap-2">
        <h2 className="font-display text-lg font-semibold text-text-primary">
          {t("settings.contextCompactionTitle")}
        </h2>
        <span role="status" className="text-xs text-text-muted">
          {pending && t("common.saving")}
        </span>
      </div>
      <p className="mt-1 text-sm leading-6 text-text-muted">
        {t("settings.contextCompactionDescription")}
      </p>
      {!settings.enabled && (
        <Badge variant="warning" className="mt-3">{t("settings.serverDisabled")}</Badge>
      )}

      {groups.map(([title, keys]) => (
        <fieldset key={title} disabled={disabled} className="mt-5 min-w-0">
          <legend className="mb-2 text-xs font-semibold tracking-wide text-text-secondary">
            {t(`settings.${title}`)}
          </legend>
          <div className="divide-y divide-border-light overflow-hidden rounded-xl border border-border-default">
            {keys.map((key) => (
              <button
                key={key}
                type="button"
                role="switch"
                aria-checked={settings[key]}
                aria-labelledby={key}
                aria-describedby={`${key}-hint`}
                onClick={() => void save({ [key]: !settings[key] })}
                className="flex w-full items-center justify-between gap-4 px-4 py-3 text-left transition-colors hover:bg-surface-secondary focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-brand-blue disabled:cursor-default disabled:opacity-60"
              >
                <span>
                  <span id={key} className="block text-sm font-medium text-text-primary">
                    {t(`settings.${key}`)}
                  </span>
                  <span id={`${key}-hint`} className="mt-0.5 block text-xs leading-5 text-text-muted">
                    {t(`settings.${key}Hint`)}
                  </span>
                </span>
                <span aria-hidden className={`flex h-6 w-11 shrink-0 items-center rounded-full p-1 transition-colors ${settings[key] ? "bg-brand-blue" : "bg-text-muted"}`}>
                  <span className={`size-4 rounded-full bg-white shadow-sm transition-transform motion-reduce:transition-none ${settings[key] ? "translate-x-5" : ""}`} />
                </span>
              </button>
            ))}
          </div>
        </fieldset>
      ))}
      {settings.enabled && !settings.auto_compact && (
        <p className="mt-3 rounded-lg bg-warning-bg px-3 py-2 text-xs leading-5 text-warning-text">
          {t("settings.manualWarning")}
        </p>
      )}

      <fieldset className="mt-5 min-w-0">
        <legend className="mb-2 text-xs font-semibold tracking-wide text-text-secondary">
          {t("settings.contextCompactionModel")}
        </legend>
        <div className="grid gap-3 sm:grid-cols-2">
          <div className="min-w-0">
            <label htmlFor="compaction-provider" className="block text-sm text-text-primary">
              {t("settings.provider")}
            </label>
            <Select
              id="compaction-provider"
              className="mt-1.5 w-full"
              value={provider}
              onChange={changeProvider}
              disabled={disabled || !providers.length}
              options={[
                { value: "", label: t("settings.followConversation") },
                ...providers.map((name) => ({ value: name, label: name })),
              ]}
            />
          </div>
          <div className="min-w-0">
            <label htmlFor="compaction-model" className="block text-sm text-text-primary">
              {t("chat.modelLabel")}
            </label>
            <Select
              id="compaction-model"
              className="mt-1.5 w-full"
              value={draftProvider ? "" : String(settings.model_selection_id ?? "")}
              placeholder={provider ? t("chat.chooseModel") : follow}
              onChange={(value) => {
                setDraftProvider(undefined);
                void save({ model_selection_id: Number(value) });
              }}
              disabled={disabled || !provider}
              options={models.map((model) => ({
                value: String(model.id),
                label: model.display_name || model.model_name,
                description: model.display_name && model.display_name !== model.model_name ? model.model_name : undefined,
              }))}
            />
          </div>
        </div>
        {draftProvider && (
          <p className="mt-2 break-words text-xs text-text-muted" role="status">
            {t("settings.activeSummaryModel", {
              model: selection ? `${selection.provider.name} / ${selection.display_name || selection.model_name}` : follow,
            })}
          </p>
        )}
      </fieldset>

      {selections.length === 0 ? (
        <div className="mt-5 rounded-xl border border-dashed border-border-default bg-surface-secondary/50 px-4 py-4">
          <p className="text-sm leading-6 text-text-secondary">
            {t("settings.noCompactionModels")}
          </p>
          <Link
            to="/settings/providers"
            className={buttonClassName({
              variant: "secondary",
              size: "sm",
              className: "mt-3",
            })}
          >
            {t("settings.goToModelConfig")}
          </Link>
        </div>
      ) : null}
    </Card>
  );
}
