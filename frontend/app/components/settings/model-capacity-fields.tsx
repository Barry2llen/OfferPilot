import { useTranslation } from "react-i18next";
import Button from "@/app/components/ui/button";
import { capacityOverrideKeys, maxCapacityOverride } from "@/app/lib/api/model-selections";
import type { CapacityOverrideKey, ModelCapacity, ModelCapacityField, ModelCapacityOverrides } from "@/app/lib/api/types";
import { formatLocaleNumber, getCurrentLocale } from "@/app/lib/i18n";

const capacityFields: ModelCapacityField[] = ["context_window_tokens", "max_input_tokens", "max_output_tokens"];
const overrideLabels = {
  context_window_tokens_override: "settings.capacityWindowOverride",
  max_input_tokens_override: "settings.capacityInputOverride",
};

interface ModelCapacityFieldsProps {
  capacity?: ModelCapacity;
  saved?: ModelCapacityOverrides;
  values: Partial<Record<CapacityOverrideKey, string>>;
  onChange: (field: CapacityOverrideKey, value: string) => void;
  onRefresh?: () => void;
  refreshing: boolean;
  disabled: boolean;
  error: string | null;
  invalid: boolean;
}

export default function ModelCapacityFields({
  capacity, saved, values, onChange, onRefresh, refreshing, disabled, error, invalid,
}: ModelCapacityFieldsProps) {
  const { t } = useTranslation();
  const format = (value: number | null) => value === null ? t("settings.capacityUnknownValue") : formatLocaleNumber(value);
  const primary = capacity?.budget_semantics === "shared" ? "context_window_tokens_override"
    : capacity?.budget_semantics === "separate" ? "max_input_tokens_override"
    : null;
  const optional = capacityOverrideKeys.find((key) => (
    primary && key !== primary && saved?.[key] == null
  ));
  const overrideInput = (key: CapacityOverrideKey) => (
    <label key={key} className="block space-y-1 text-sm">
      <span className="font-medium">{t(overrideLabels[key])}</span>
      <input
        className="w-full rounded-xl border border-border-default bg-surface-primary px-3.5 py-2"
        type="number"
        inputMode="numeric"
        min={1}
        max={maxCapacityOverride}
        step={1}
        value={values[key] ?? saved?.[key] ?? ""}
        placeholder={t("settings.capacityAutomatic")}
        disabled={disabled}
        onChange={(event) => onChange(key, event.target.value)}
      />
    </label>
  );

  return (
    <section aria-label={t("settings.capacity")} className="space-y-3 rounded-xl border border-border-default p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold">{t("settings.capacity")}</h3>
        {onRefresh && capacity && capacity.discovery_status !== "unsupported" && (
          <Button type="button" size="sm" variant="secondary" disabled={disabled || refreshing} onClick={onRefresh}>
            {t(refreshing ? "settings.capacityRefreshing" : "settings.capacityRefresh")}
          </Button>
        )}
      </div>
      <div aria-live="polite" className="space-y-2">
        {capacity ? (
          <>
            <p className="text-sm text-text-primary">{t(`settings.capacitySemantics_${capacity.budget_semantics}`)}</p>
            <dl className="grid grid-cols-1 gap-2 text-xs sm:grid-cols-2">
              {capacityFields.map((field) => {
                const source = capacity.sources[field];
                return (
                  <div key={field} className="min-w-0">
                    <dt className="text-text-muted">{t(`settings.capacityField_${field}`)}</dt>
                    <dd>{format(capacity[field])}{source && <span className="ml-1 text-text-muted">· {t(`settings.capacitySource_${source.kind}`)}</span>}</dd>
                  </div>
                );
              })}
              <div>
                <dt className="text-text-muted">{t("settings.capacityEffectiveInput")}</dt>
                <dd>{format(capacity.available_input_tokens)}</dd>
              </div>
            </dl>
            {capacity.fallback_context_window_tokens !== null && (
              <p className="text-xs text-text-muted">{t("settings.capacityFallback", { value: format(capacity.fallback_context_window_tokens) })}</p>
            )}
            {(capacity.uses_stale_cache || capacity.discovery_status === "unavailable") && (
              <p className="text-xs text-warning-text">
                {t(capacity.uses_stale_cache ? "settings.capacityStale" : "settings.capacityUnavailable")}
              </p>
            )}
            {capacity.last_checked_at && (
              <p className="text-xs text-text-muted">
                {t("settings.capacityLastChecked", { time: new Intl.DateTimeFormat(getCurrentLocale(), {
                  dateStyle: "medium", timeStyle: "short",
                }).format(new Date(capacity.last_checked_at)) })}
              </p>
            )}
            {capacity.budget_error && <p role="alert" className="text-xs text-error-text">{capacity.budget_error}</p>}
          </>
        ) : <p className="text-xs text-text-muted">{t("settings.capacityAfterSave")}</p>}
        {error && <p role="alert" className="text-xs text-error-text">{error}</p>}
      </div>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {capacityOverrideKeys.filter((key) => key !== optional).map(overrideInput)}
      </div>
      {optional && (
        <details className="space-y-2" onInvalidCapture={(event) => { event.currentTarget.open = true; }}>
          <summary className="cursor-pointer text-xs text-text-muted">{t("settings.capacityOtherOverride")}</summary>
          {overrideInput(optional)}
        </details>
      )}
      {invalid && <p role="alert" className="text-xs text-error-text">{t("settings.capacityInvalidOverride")}</p>}
    </section>
  );
}
