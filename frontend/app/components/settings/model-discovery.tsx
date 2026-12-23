import { Check, CloudDownload, Link2, LoaderCircle, RefreshCw, Unlink } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import Button from "@/app/components/ui/button";
import { modelProvidersApi } from "@/app/lib/api/model-providers";
import type { ApiMode, CatalogLink, DiscoveryRequest, DiscoveryResult, ModelCatalog } from "@/app/lib/api/types";
import { formatLocaleNumber } from "@/app/lib/i18n";
import CatalogBrowser from "./catalog-browser";
import ProviderIcon from "./provider-icon";
import InputCapabilities from "./input-capabilities";
import { ModelReference } from "./model-id-field";

const row = "flex min-h-12 cursor-pointer items-center gap-3 rounded-xl px-3 py-2.5 text-sm hover:bg-surface-secondary data-[active=true]:bg-surface-secondary aria-selected:bg-info-bg";

export function OnlineModels({ provider, mode, extraParams, value, disabled, onSelect }: {
  provider: string;
  mode: ApiMode;
  extraParams: DiscoveryRequest["extra_params"];
  value: string;
  disabled: boolean;
  onSelect: (modelId: string) => void;
}) {
  const { t } = useTranslation();
  const [result, setResult] = useState<DiscoveryResult>();
  const request = useRef<AbortController | null>(null);
  useEffect(() => () => request.current?.abort(), []);

  async function load() {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setResult(undefined);
    try {
      const data = await modelProvidersApi.discover(provider, mode, controller.signal, { extra_params: extraParams });
      if (!controller.signal.aborted) setResult(data);
    } catch {
      if (!controller.signal.aborted) setResult({ status: "unavailable", models: [] });
    }
  }

  const empty = !result || !result.models.length;
  return (
    <CatalogBrowser<DiscoveryResult["models"][number]>
      kind="models"
      disabled={disabled}
      action={{
        label: t("discovery.fetch"), title: t("discovery.title"),
        icon: <CloudDownload size={15} aria-hidden />,
        onOpen: load, onClose: () => request.current?.abort(),
      }}
      search={(query) => {
        const term = query.trim().toLowerCase();
        return result?.models.filter((m) => m.id.toLowerCase().includes(term) || m.name?.toLowerCase().includes(term)) ?? [];
      }}
      onSelect={(item) => onSelect(item.id)}
      summary={(count) => (
        <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-text-secondary">
          <span className="min-w-0 font-semibold wrap-anywhere">{provider}</span>
          {!empty && <span role="status">{t("chat.modelsCount", { count })}</span>}
          {result?.status === "partial" && <span className="text-warning-text">{t("discovery.partial")}</span>}
          {!empty && (
            <Button type="button" size="sm" variant="ghost" className="ml-auto" onClick={load}>
              <RefreshCw size={13} aria-hidden />{t("discovery.refresh")}
            </Button>
          )}
        </div>
      )}
      emptyState={empty ? (
        <div role="status" className="mx-auto flex max-w-sm flex-col items-center gap-3 py-14 text-center text-sm text-text-secondary">
          {!result ? (
            <><LoaderCircle aria-hidden className="motion-safe:animate-spin" />{t("discovery.loading")}</>
          ) : (
            <>
              <CloudDownload aria-hidden className="text-text-muted" />
              <p>{t(result.status === "complete" ? "discovery.empty" : result.status === "unsupported" ? "discovery.unsupported" : "discovery.failed")}</p>
              <p className="text-xs text-text-muted">{t("discovery.manual")}</p>
              <Button type="button" size="sm" variant="secondary" onClick={load}>{t("common.retry")}</Button>
            </>
          )}
        </div>
      ) : undefined}
    >
      {(results, props) => results.map((model, i) => (
        <div key={model.id} {...props(i)} aria-selected={model.id === value} className={row + " flex-wrap"}>
          <div className="min-w-32 flex-1 wrap-anywhere">
            <p className="font-medium">{model.id}</p>
            {model.name && <p className="mt-0.5 text-sm font-medium text-text-muted">{model.name}</p>}
          </div>
          {model.context_window_tokens != null && (
            <span className="text-xs text-text-secondary tabular-nums">{t("catalog.context")} <span className="font-mono font-medium">{formatLocaleNumber(model.context_window_tokens)}</span></span>
          )}
          {model.features && <InputCapabilities metadata={model.features} compact />}
          {model.id === value && <Check size={16} aria-hidden />}
        </div>
      ))}
    </CatalogBrowser>
  );
}

export function MetadataLink({ catalog, modelId, link, onChange, disabled, browseId }: {
  catalog?: ModelCatalog | null;
  modelId: string;
  link?: CatalogLink | null;
  onChange: (link: CatalogLink | null) => void;
  disabled: boolean;
  browseId: string;
}) {
  const { t } = useTranslation();
  const entries = useMemo(() => catalog?.providers.flatMap((provider) => {
    const platform = t(`catalog.platforms.${provider.id}`, { defaultValue: provider.id });
    return provider.models.map((model) => ({
      platform, model, providerId: provider.id,
      search: [platform, provider.id, model.id, model.name].join(" ").toLowerCase(),
    }));
  }) ?? [], [catalog, t]);
  const matches = entries.filter((entry) => entry.model.id === modelId);
  const recommendation = matches.find((entry) => entry.providerId === browseId)
    ?? (matches.length === 1 ? matches[0] : undefined);
  const linked = link && entries.find((entry) => entry.providerId === link.provider_id && entry.model.id === link.model_id);
  const candidate = link ? linked : recommendation;
  const select = (entry: typeof entries[number]) => onChange({ provider_id: entry.providerId, model_id: entry.model.id });
  if (!link && !entries.length) return null;

  return (
    <section aria-label={t("discovery.source")} className="rounded-xl border border-border-default p-3 text-xs">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <h3 className="mr-auto font-semibold">{t(link ? "discovery.linked" : candidate ? "discovery.suggested" : "discovery.source")}</h3>
        <div className="ml-auto flex items-center gap-1">
          {!!entries.length && (
            <CatalogBrowser<typeof entries[number]>
              kind="models" disabled={disabled}
              action={{ label: t(link ? "discovery.change" : "discovery.choose"), title: t("discovery.choose"), icon: <Link2 size={14} aria-hidden /> }}
              search={(query) => {
                const words = query.toLowerCase().trim().split(/\s+/);
                const found = entries.filter((entry) => words.every((word) => entry.search.includes(word)));
                return found.sort((a, b) => Number(b.model.id === modelId) - Number(a.model.id === modelId));
              }}
              onSelect={select}
              summary={() => <p className="mt-2.5 text-xs text-text-secondary wrap-anywhere">{t("discovery.linkHelp", { id: modelId })}</p>}
            >
              {(results, props) => results.map(({ model, platform, providerId }, i) => {
                const selected = link?.provider_id === providerId && link.model_id === model.id;
                return (
                  <div key={providerId + "/" + model.id} {...props(i)} aria-selected={selected} className={row}>
                    <ProviderIcon id={providerId} />
                    <div className="min-w-0 flex-1 wrap-anywhere">
                      <p className="font-medium">{model.name}</p>
                      <p className="mt-0.5 text-xs text-text-muted">{platform} · {model.id}</p>
                    </div>
                    {model.context != null && <span className="text-xs text-text-muted tabular-nums">{t("catalog.context")} <span className="font-mono font-medium">{formatLocaleNumber(model.context)}</span></span>}
                    {selected && <Check size={16} aria-hidden />}
                  </div>
                );
              })}
            </CatalogBrowser>
          )}
          {link && (
            <Button type="button" size="sm" variant="ghost" disabled={disabled} onClick={() => onChange(null)}>
              <Unlink size={13} aria-hidden />{t("discovery.unlink")}
            </Button>
          )}
        </div>
      </div>
      <div className="mt-1 flex flex-wrap items-center gap-2 text-text-secondary">
        {candidate ? (
          <>
            <ProviderIcon id={candidate.providerId} size={15} />
            <span className="min-w-0 flex-1 wrap-anywhere">{candidate.platform} · {candidate.model.id}</span>
            {!link && <Button type="button" size="sm" variant="secondary" disabled={disabled} onClick={() => select(candidate)}>{t("discovery.confirm")}</Button>}
          </>
        ) : link ? (
          <span className="text-warning-text wrap-anywhere">{t("discovery.missing", { id: link.provider_id + "/" + link.model_id })}</span>
        ) : (
          <p className="leading-relaxed">{t(matches.length > 1 ? "discovery.multiple" : "discovery.hint")}</p>
        )}
      </div>
      {candidate && (link || !browseId || candidate.providerId === browseId) && (
        <details className="mt-2 wrap-anywhere">
          <summary className="cursor-pointer py-1 text-text-secondary">{t(link ? "discovery.linkHelp" : "discovery.preview", { id: modelId })}</summary>
          <ModelReference model={candidate.model} />
        </details>
      )}
    </section>
  );
}
