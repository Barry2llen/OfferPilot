import NumericText from "@/app/components/ui/numeric-text";
import { useId } from "react";
import { ChevronDown, RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";
import Badge from "@/app/components/ui/badge";
import Button from "@/app/components/ui/button";
import { capacityOverrideKeys, maxCapacityOverride } from "@/app/lib/api/model-selections";
import type { CapacityOverrideKey, ModelCapacity, ModelCapacityField, ModelCapacityOverrides } from "@/app/lib/api/types";
import { formatLocaleNumber, getCurrentLocale } from "@/app/lib/i18n";

const capacityFields: ModelCapacityField[] = ["context_window_tokens", "max_input_tokens", "max_output_tokens"];
const overrideLabels = {
  context_window_tokens_override: "settings.capacityWindowOverride",
  max_input_tokens_override: "settings.capacityInputOverride",
  max_output_tokens_override: "settings.capacityOutputOverride",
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
  invalidField: CapacityOverrideKey | null;
}

export default function ModelCapacityFields({
  capacity, saved, values, onChange, onRefresh, refreshing, disabled, error, invalidField,
}: ModelCapacityFieldsProps) {
  const { t } = useTranslation();
  const id = useId();
  const available = capacity?.available_input_tokens;
  const fallback = capacity?.fallback_context_window_tokens;
  const fields = capacityFields.filter((field) => capacity?.[field] != null);
  const overrideKeys = capacity?.budget_semantics === "separate"
    ? [capacityOverrideKeys[1], capacityOverrideKeys[0], capacityOverrideKeys[2]]
    : capacityOverrideKeys;
  const hasChanges = overrideKeys.some((key) => values[key] !== undefined && values[key] !== String(saved?.[key] ?? ""));
  const hasSavedOverride = overrideKeys.some((key) => saved?.[key] != null);

  return (
    <section aria-labelledby={id} className="rounded-xl border border-border-default">
      <div className="space-y-3 rounded-t-xl bg-surface-secondary px-3.5 py-3">
        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1">
          <h3 id={id} className="text-sm font-semibold">{t("settings.capacity")}</h3>
          {onRefresh && capacity && capacity.discovery_status !== "unsupported" && (
            <Button type="button" size="sm" variant="ghost" className="-mr-2"
              disabled={disabled || refreshing} onClick={onRefresh}>
              <RefreshCw aria-hidden="true" size={14} className={refreshing ? "motion-safe:animate-spin" : undefined} />
              {t(refreshing ? "settings.capacityRefreshing" : "settings.capacityRefresh")}
            </Button>
          )}
        </div>
        <div aria-live="polite" className="space-y-2">
          {capacity ? (
            <>
              <dl>
                <dt className="text-xs font-medium text-text-secondary">{t("settings.capacityEffectiveInput")}</dt>
                <dd className="mt-1 flex flex-wrap items-baseline gap-x-2 gap-y-1">
                  {available != null ? (
                    <>
                      <span className="text-sm font-mono font-medium tabular-nums">{formatLocaleNumber(available)}</span>
                      <span className="text-xs text-text-muted">{t("settings.capacityTokenUnit")}</span>
                      {fallback != null && <Badge variant="warning">{t("settings.capacityFallbackBadge")}</Badge>}
                    </>
                  ) : (
                    <span className="text-sm text-text-secondary">{t("settings.capacityNoBudget")}</span>
                  )}
                </dd>
              </dl>
              {capacity.trigger_input_tokens != null && (
                <p className="text-xs text-text-secondary">
                  <NumericText>{t("chat.contextThreshold", { value: formatLocaleNumber(capacity.trigger_input_tokens) })}</NumericText>
                </p>
              )}
              {fallback != null && (
                <p className="text-xs leading-relaxed text-text-muted"><NumericText>{t("settings.capacityFallback", { value: formatLocaleNumber(fallback) })}</NumericText></p>
              )}
              {capacity.discovery_status === "id_only" && (
                <p className="text-xs leading-relaxed text-text-muted">{t("discovery.idOnly")}</p>
              )}
              {(capacity.uses_stale_cache || capacity.discovery_status === "unavailable") && (
                <p className="text-xs leading-relaxed text-warning-text">
                  {t(capacity.uses_stale_cache ? "settings.capacityStale" : "settings.capacityUnavailable")}
                </p>
              )}
              {capacity.budget_error && <p role="alert" className="text-xs wrap-anywhere text-error-text">{capacity.budget_error}</p>}
            </>
          ) : <p className="text-sm text-text-muted">{t("settings.capacityAfterSave")}</p>}
          {error && <p role="alert" className="text-xs wrap-anywhere text-error-text">{error}</p>}
        </div>
      </div>
      {capacity && (
        <details className="group border-t border-border-default">
          <summary className="flex min-h-10 cursor-pointer list-none items-center justify-between gap-2 px-3.5 py-2 text-sm font-medium hover:bg-surface-secondary [&::-webkit-details-marker]:hidden">
            {t("settings.capacityDetails")}
            <ChevronDown aria-hidden="true" size={16} className="shrink-0 text-text-muted transition-transform group-open:rotate-180" />
          </summary>
          <div className="space-y-2 px-3.5 pt-0.5 pb-3.5 text-xs">
            <p className="font-medium text-text-secondary">{t(`settings.capacitySemantics_${capacity.budget_semantics}`)}</p>
            {fields.length > 0 ? (
              <dl className="divide-y divide-border-default">
                {fields.map((field) => {
                  const source = capacity.sources[field];
                  const value = capacity[field];
                  return (
                    <div key={field} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 py-1.5">
                      <dt className="text-text-secondary">{t(`settings.capacityField_${field}`)}</dt>
                      <dd className="flex flex-wrap items-baseline gap-x-1.5">
                        <span className="font-mono font-medium tabular-nums">{value != null && formatLocaleNumber(value)}</span>
                        {source && <span className="text-text-muted">{t(`settings.capacitySource_${source.kind}`)}</span>}
                      </dd>
                    </div>
                  );
                })}
              </dl>
            ) : <p className="text-text-muted">{t("settings.capacityNoDetails")}</p>}
            {capacity.last_checked_at && (
              <p className="text-text-muted">
                {t("settings.capacityLastChecked", { time: new Intl.DateTimeFormat(getCurrentLocale(), {
                  dateStyle: "medium", timeStyle: "short",
                }).format(new Date(capacity.last_checked_at)) })}
              </p>
            )}
          </div>
        </details>
      )}
      <details className="group rounded-b-xl border-t border-border-default">
        <summary className="flex min-h-10 cursor-pointer list-none flex-wrap items-center gap-2 rounded-b-xl px-3.5 py-2 text-sm font-medium hover:bg-surface-secondary group-open:rounded-none [&::-webkit-details-marker]:hidden">
          <span className="flex-1">{t("settings.capacityOverrides")}</span>
          {hasChanges ? <Badge variant="info">{t("settings.capacityUnsaved")}</Badge>
            : hasSavedOverride && <Badge>{t("settings.capacityOverridesActive")}</Badge>}
          <ChevronDown aria-hidden="true" size={16} className="shrink-0 text-text-muted transition-transform group-open:rotate-180" />
        </summary>
        <div className="space-y-3 px-3.5 pt-0.5 pb-3.5">
          <p className="text-xs leading-relaxed text-text-muted">{t("settings.capacityOverrideHelp")}</p>
          <div className="grid gap-3 @min-[28rem]:grid-cols-3">
            {overrideKeys.map((key) => {
              const fieldId = `${id}-${key}`;
              const label = t(overrideLabels[key]);
              const value = values[key] ?? String(saved?.[key] ?? "");
              const invalid = invalidField === key;
              return (
                <div key={key} className="min-w-0">
                  <label htmlFor={fieldId} className="mb-1.5 block text-xs font-medium">{label}</label>
                  <div className="flex flex-wrap items-center gap-1">
                    <input
                      id={fieldId}
                      name={key}
                      className="h-9 min-w-24 flex-1 rounded-lg border border-border-default bg-surface-primary px-2.5 text-sm font-mono font-medium tabular-nums aria-invalid:border-error-text"
                      type="text"
                      inputMode="numeric"
                      autoComplete="off"
                      value={value}
                      placeholder={t("settings.capacityAutomatic")}
                      disabled={disabled}
                      aria-invalid={invalid || undefined}
                      aria-describedby={invalid ? `${fieldId}-error` : undefined}
                      onChange={(event) => onChange(key, event.target.value)}
                    />
                    {value !== "" && (
                      <Button type="button" size="sm" variant="ghost" className="px-2!" disabled={disabled}
                        aria-label={t("settings.capacityResetField", { field: label })}
                        onClick={(event) => {
                          const field = event.currentTarget.form?.elements.namedItem(key);
                          if (field instanceof HTMLElement) field.focus();
                          onChange(key, "");
                        }}>
                        {t("settings.capacityReset")}
                      </Button>
                    )}
                  </div>
                  {invalid && (
                    <p id={`${fieldId}-error`} role="alert" className="mt-1.5 text-xs text-error-text">
                      {t("settings.capacityInvalidOverride", { max: formatLocaleNumber(maxCapacityOverride) })}
                    </p>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </details>
    </section>
  );
}
