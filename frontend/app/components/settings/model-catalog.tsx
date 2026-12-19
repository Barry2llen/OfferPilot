import { Database, RefreshCw } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import Button from "@/app/components/ui/button";
import Select from "@/app/components/ui/select";
import { useToast } from "@/app/components/ui/toast";
import { modelCatalogApi } from "@/app/lib/api/model-catalog";
import type { ModelCatalog } from "@/app/lib/api/types";
import { getCurrentLocale } from "@/app/lib/i18n";
import ProviderIcon from "./provider-icon";

export function CatalogStatus({ catalog, loading, onUpdate }: {
  catalog: ModelCatalog | null;
  loading: boolean;
  onUpdate: (catalog: ModelCatalog) => void;
}) {
  const { t } = useTranslation();
  const { addToast } = useToast();
  const [updating, setUpdating] = useState(false);

  async function update() {
    setUpdating(true);
    try {
      const result = await modelCatalogApi.refresh();
      onUpdate(result);
      addToast(t(result.version === catalog?.version ? "catalog.current" : "catalog.refreshed"), "success");
    } catch {
      addToast(t("catalog.failed"), "error");
    } finally {
      setUpdating(false);
    }
  }

  const checked = catalog?.checked_at && new Date(catalog.checked_at);

  return (
    <section aria-label={t("catalog.title")} className="grid grid-cols-[1fr_auto] items-center gap-x-3 gap-y-1.5 sm:grid-cols-[auto_1fr_auto]">
      <span className="row-span-2 hidden size-10 items-center justify-center rounded-xl bg-surface-secondary text-text-secondary sm:flex">
        <Database size={18} aria-hidden />
      </span>
      <h2 className="font-display text-base font-semibold sm:text-lg">{t("catalog.title")}</h2>
      <Button type="button" size="sm" variant="secondary" className="sm:row-span-2" title={t("catalog.refresh")} disabled={loading || updating} onClick={update}>
        <RefreshCw size={14} aria-hidden className={updating ? "motion-safe:animate-spin" : ""} />
        <span className="max-[420px]:sr-only">{t(updating ? "catalog.refreshing" : "catalog.refresh")}</span>
      </Button>
      <div role="status" className="col-span-full flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-text-muted sm:col-span-1">
        {loading ? t("catalog.loading") : !catalog?.version ? t("catalog.unavailable") : (
          <>
            <span title={catalog.version}>{t(`catalog.${catalog.origin}`)}</span>
            {checked && (
              <time dateTime={checked.toISOString()} title={checked.toLocaleString(getCurrentLocale())}>
                {t("catalog.checked", { date: checked.toLocaleDateString(getCurrentLocale()) })}
              </time>
            )}
            <span>{t(catalog.auto_update ? "catalog.automatic" : "catalog.manual")}</span>
          </>
        )}
      </div>
    </section>
  );
}

export function CatalogSelect({ catalog, value, onChange, disabled, mode }: {
  catalog: ModelCatalog;
  value: string;
  onChange: (value: string) => void;
  disabled: boolean;
  mode: "default" | "browse";
}) {
  const { t } = useTranslation();
  const options = [
    { value: "", label: t("catalog.none"), icon: <Database size={16} aria-hidden /> },
    ...catalog.providers.map((preset) => ({
      value: preset.id,
      label: t(`catalog.platforms.${preset.id}`, { defaultValue: preset.id }),
      icon: <ProviderIcon id={preset.id} size={16} />,
    })),
  ];
  return (
    <Select
      aria-label={t(`catalog.${mode}`)}
      value={value}
      options={options}
      disabled={disabled}
      onChange={onChange}
      className="w-full"
      triggerClassName="w-full"
      menuClassName="!w-full"
    />
  );
}
