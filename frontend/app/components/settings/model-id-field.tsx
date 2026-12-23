import NumericText from "@/app/components/ui/numeric-text";
import { Check, ChevronDown, Search } from "lucide-react";
import { memo, useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { shouldOpenUpward, useDismiss } from "@/app/hooks/use-dismiss";
import type { CatalogModel, CatalogProvider } from "@/app/lib/api/types";
import { getCurrentLocale } from "@/app/lib/i18n";
import CatalogBrowser from "./catalog-browser";
import ProviderIcon from "./provider-icon";

interface ModelIdFieldProps {
  id: string;
  directory?: CatalogProvider;
  online?: ReactNode;
  value: string;
  onChange: (value: string, source: "catalog" | "manual") => void;
  disabled: boolean;
}

function filterModels(models: CatalogModel[], text: string) {
  const query = text.trim().toLowerCase();
  if (!query) return models;
  return models.filter((model) =>
    model.id.toLowerCase().includes(query) || model.name.toLowerCase().includes(query)
  );
}

function newestFirst(a: CatalogModel, b: CatalogModel) {
  // ISO date prefixes sort after known days in the same month. Unknown dates come last.
  const left = a.release_date ?? "";
  const right = b.release_date ?? "";
  if (left !== right) return left > right ? -1 : 1;
  return Number(a.status === "deprecated") - Number(b.status === "deprecated");
}

export default function ModelIdField({ id, directory, value, onChange, disabled, online }: ModelIdFieldProps) {
  const { t } = useTranslation();
  const { formatModel, formatRelease } = useModelFormatter();
  const root = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  const listId = useId();
  const [open, setOpen] = useState(false);
  const [filtering, setFiltering] = useState(false);
  const [active, setActive] = useState(-1);
  const [upward, setUpward] = useState(false);
  const models = useMemo(() => [...(directory?.models ?? [])].sort(newestFirst), [directory]);
  const searchable = directory !== undefined && models.length > 0;
  const expanded = open && searchable && !disabled;
  // On reopening an existing selection, allow switching without first clearing the ID.
  const matches = filtering ? filterModels(models, value) : models;
  const optionId = (index: number) => `${listId}-${index}`;

  function showOptions() {
    if (!searchable || open) return;
    setUpward(shouldOpenUpward(root.current, 240));
    setOpen(true);
  }

  function close() {
    setOpen(false);
    setFiltering(false);
    setActive(-1);
  }
  useDismiss(root, expanded, close);

  useEffect(() => {
    if (!expanded) return;
    if (active < 0) {
      document.getElementById(listId)?.scrollTo?.(0, 0);
      return;
    }
    document.getElementById(`${listId}-${active}`)?.scrollIntoView?.({ block: "nearest" });
  }, [active, expanded, listId, value]);

  function choose(model: CatalogModel) {
    onChange(model.id, "catalog");
    close();
  }

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (!searchable || event.nativeEvent.isComposing) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      showOptions();
      if (!matches.length) return;
      const last = matches.length - 1;
      if (event.key === "ArrowDown") setActive(active < last ? active + 1 : 0);
      else setActive(active > 0 ? active - 1 : last);
    } else if (expanded && event.key === "Enter" && matches[active]) {
      event.preventDefault();
      choose(matches[active]);
    }
  }

  return (
    <div className="min-w-0">
      <div className="mb-1.5 flex flex-wrap items-center justify-between gap-x-2">
        <label htmlFor={id} className="text-sm font-medium">{t("catalog.modelId")}</label>
        {online}
      </div>
      <div className="flex items-center gap-2">
        <div className="relative min-w-0 flex-1" ref={root}>
          {searchable && <Search size={16} aria-hidden className="pointer-events-none absolute left-3 top-3 text-text-muted" />}
          <input
            ref={input}
            id={id}
            type="text"
            role={searchable ? "combobox" : undefined}
            aria-expanded={searchable ? expanded : undefined}
            aria-autocomplete={searchable ? "list" : undefined}
            aria-controls={expanded ? listId : undefined}
            aria-activedescendant={expanded && matches[active] ? optionId(active) : undefined}
            disabled={disabled}
            autoComplete="off"
            spellCheck={false}
            value={value}
            onFocus={showOptions}
            onClick={showOptions}
            onBlur={close}
            onKeyDown={onKeyDown}
            onChange={(event) => {
              setActive(-1);
              setFiltering(true);
              showOptions();
              onChange(event.target.value, "manual");
            }}
            placeholder={t(searchable ? "catalog.search" : "settings.modelIdPlaceholder")}
            required
            className={`h-10 w-full rounded-lg border border-border-default bg-surface-primary px-3 text-sm disabled:opacity-50 ${searchable ? "pl-9 pr-9" : ""}`}
          />
          {searchable && (
            <button
              type="button"
              tabIndex={-1}
              aria-label={t("catalog.matches")}
              aria-expanded={expanded}
              disabled={disabled}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => {
                if (expanded) return close();
                input.current?.focus();
                showOptions();
              }}
              className="absolute inset-y-0 right-0 flex w-10 items-center justify-center text-text-muted hover:text-text-primary"
            >
              <ChevronDown size={16} aria-hidden className={`transition-transform ${expanded ? "rotate-180" : ""}`} />
            </button>
          )}
          {expanded && (
            <div className={`select-menu absolute inset-x-0 z-50 rounded-xl border border-border-default bg-surface-primary p-1 shadow-elevated ${upward ? "bottom-[calc(100%+6px)]" : "top-[calc(100%+6px)]"}`}>
              <ul role="listbox" aria-label={t("catalog.matches")} id={listId}
                onMouseDown={(event) => event.preventDefault()}
                className="max-h-[min(15rem,32dvh)] overflow-y-auto overscroll-contain">
                {matches.map((model, index) => (
                  <li
                    key={model.id}
                    role="option"
                    id={optionId(index)}
                    aria-selected={model.id === value}
                    onClick={() => choose(model)}
                    className={`flex cursor-pointer items-center gap-2 rounded-lg px-3 py-2 text-sm hover:bg-surface-secondary ${active === index ? "bg-surface-secondary" : ""}`}
                  >
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-sm font-medium">{model.name}</div>
                      <div className="wrap-anywhere text-xs text-text-muted">{model.id}</div>
                    </div>
                    {model.release_date && (
                      <time dateTime={model.release_date} className="hidden shrink-0 text-xs text-text-muted tabular-nums @min-[26rem]:block">
                        {formatRelease(model.release_date)}
                      </time>
                    )}
                    {model.status === "deprecated" && <span className="text-xs text-warning-text">{t("catalog.deprecated")}</span>}
                    {value === model.id && <Check size={16} aria-hidden />}
                  </li>
                ))}
              </ul>
              {!matches.length && <p role="status" className="px-3 py-2 text-sm text-text-secondary">{t("catalog.noResults")}</p>}
            </div>
          )}
        </div>
        {searchable && (
          <CatalogBrowser
            kind="models"
            disabled={disabled}
            search={(query) => filterModels(models, query)}
            onSelect={choose}
            summary={(count) => (
              <div className="mt-3 flex flex-wrap items-center justify-between gap-x-3 gap-y-1 text-xs text-text-muted">
                <div className="flex min-w-0 items-center gap-2">
                  <ProviderIcon id={directory.id} size={16} />
                  <span className="font-semibold text-text-primary">
                    {t(`catalog.platforms.${directory.id}`, { defaultValue: directory.id })}
                  </span>
                  <span role="status"><NumericText>{t("chat.modelsCount", { count })}</NumericText></span>
                </div>
                <span>{t("catalog.priceUnit")}</span>
              </div>
            )}
          >
            {(results, optionProps) => results.map((model, index) => (
              <div
                {...optionProps(index)}
                key={model.id}
                aria-selected={model.id === value}
                className="group cursor-pointer border-b border-border-light py-1 last:border-b-0"
              >
                <ModelOption model={model} selected={model.id === value} format={formatModel} />
              </div>
            ))}
          </CatalogBrowser>
        )}
      </div>
    </div>
  );
}

// A provider may list hundreds of models. Share formatters across all its rows.
function useModelFormatter() {
  const { t } = useTranslation();
  const locale = getCurrentLocale();
  return useMemo(() => {
    const numbers = new Intl.NumberFormat(locale);
    const prices = new Intl.NumberFormat(locale, { maximumSignificantDigits: 8 });
    const list = new Intl.ListFormat(locale, { style: "short", type: "conjunction" });
    const day = new Intl.DateTimeFormat(locale, { dateStyle: "medium", timeZone: "UTC" });
    const month = new Intl.DateTimeFormat(locale, { year: "numeric", month: "short", timeZone: "UTC" });
    const formatRelease = (value: string) => (value.length === 7 ? month : day).format(new Date(value));
    const unknown = t("common.unknown");
    const yes = t("catalog.yes");
    const no = t("catalog.no");
    const support = (value: boolean | null) => value == null ? unknown : value ? yes : no;
    const limit = (value: number | null) => value == null ? unknown : numbers.format(value);
    const price = (value?: number | null) => value == null ? unknown : prices.format(value);
    const formatModel = (model: CatalogModel) => {
      const inputs = model.input_modalities?.map((type) => t(`catalog.types.${type}`, { defaultValue: type }));
      return {
        released: model.release_date && t("catalog.released", { date: formatRelease(model.release_date) }),
        inputs: inputs?.length ? list.format(inputs) : unknown,
        tools: support(model.tool_call),
        reasoning: support(model.reasoning),
        context: limit(model.context),
        inputLimit: limit(model.input_limit),
        output: limit(model.output_limit),
        inputPrice: price(model.cost?.input),
        outputPrice: price(model.cost?.output),
        tiered: Array.isArray(model.cost?.tiers) && model.cost.tiers.length > 0,
      };
    };
    return { formatModel, formatRelease };
  }, [locale, t]);
}

// Keep the large directory's rows stable as the keyboard highlight moves.
const ModelOption = memo(function ModelOption({ model, selected, format }: {
  model: CatalogModel;
  selected: boolean;
  format: ReturnType<typeof useModelFormatter>["formatModel"];
}) {
  const { t } = useTranslation();
  const facts = format(model);
  return (
    <div className="grid min-w-0 gap-2 rounded-xl p-2 text-xs group-hover:bg-surface-secondary group-data-[active=true]:bg-surface-secondary group-aria-selected:bg-info-bg sm:grid-cols-[minmax(0,1fr)_auto] sm:items-center sm:gap-4">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
          <span className="text-sm font-medium wrap-anywhere">{model.name}</span>
          {facts.released && <time dateTime={model.release_date ?? undefined} className="text-text-muted">{facts.released}</time>}
          {model.status === "deprecated" && <span className="rounded-md bg-warning-bg px-1.5 py-0.5 text-warning-text">{t("catalog.deprecated")}</span>}
          {selected && <Check size={16} aria-hidden className="text-info-text" />}
        </div>
        <div className="mt-0.5 font-mono text-text-muted wrap-anywhere">{model.id}</div>
        <div className="mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-text-secondary tabular-nums">
          <span>{t("catalog.context")} <span className="font-mono font-medium">{facts.context}</span></span>
          {model.input_limit != null && <span>{t("catalog.inputLimit")} <span className="font-mono font-medium">{facts.inputLimit}</span></span>}
          <span>{t("catalog.output")} <span className="font-mono font-medium">{facts.output}</span></span>
        </div>
        <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-text-secondary">
          <span>{t("catalog.input")} {facts.inputs}</span>
          <span>{t("catalog.tools")} {facts.tools}</span>
          <span>{t("catalog.reasoning")} {facts.reasoning}</span>
        </div>
      </div>
      <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1 tabular-nums sm:grid sm:min-w-32 sm:border-l sm:border-border-default sm:pl-4">
        <span className="flex justify-between gap-2 text-text-muted">{t("catalog.inputPrice")} <b className="font-semibold text-text-primary">{facts.inputPrice}</b></span>
        <span className="flex justify-between gap-2 text-text-muted">{t("catalog.outputPrice")} <b className="font-semibold text-text-primary">{facts.outputPrice}</b></span>
        {facts.tiered && <span className="text-text-muted">{t("catalog.tiered")}</span>}
      </div>
    </div>
  );
});

export function ModelReference({ model }: { model: CatalogModel }) {
  const { t } = useTranslation();
  const { formatModel } = useModelFormatter();
  const info = formatModel(model);
  const facts = [
    [t("catalog.input"), info.inputs],
    [t("catalog.tools"), info.tools],
    [t("catalog.reasoning"), info.reasoning],
    [t("catalog.context"), info.context],
    ...(model.input_limit !== null ? [[t("catalog.inputLimit"), info.inputLimit]] : []),
    [t("catalog.output"), info.output],
  ];

  return (
    <section aria-label={t("catalog.reference")} className="rounded-xl bg-surface-secondary px-3.5 py-3 text-xs">
      <div className="flex flex-wrap items-center gap-2">
        <strong className="min-w-0 text-sm font-medium wrap-anywhere">{model.name}</strong>
        {info.released && <time dateTime={model.release_date ?? undefined} className="text-text-muted">{info.released}</time>}
        {model.status === "deprecated" && <span className="text-warning-text">{t("catalog.deprecated")}</span>}
        <span className="text-text-muted">{t("catalog.reference")}</span>
      </div>
      <dl className="mt-3 grid grid-cols-2 gap-x-3 gap-y-2.5 @min-[24rem]:grid-cols-3">
        {facts.map(([label, value]) => (
          <div key={label}>
            <dt className="text-text-muted">{label}</dt>
            <dd className="mt-0.5 font-medium tabular-nums wrap-anywhere"><NumericText>{value}</NumericText></dd>
          </div>
        ))}
      </dl>
      <p className="mt-3 border-t border-border-default pt-2 leading-relaxed text-text-secondary tabular-nums">
        {t("catalog.prices", { input: info.inputPrice, output: info.outputPrice })}
        {info.tiered && <span> · {t("catalog.tiered")}</span>}
      </p>
    </section>
  );
}
