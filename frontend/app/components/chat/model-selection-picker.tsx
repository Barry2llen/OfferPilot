import NumericText from "@/app/components/ui/numeric-text";
import { ChevronDown, CircleHelp, Image, ImageOff } from "lucide-react";
import { useMediaQuery } from "@/app/hooks/use-media-query";
import { shouldOpenUpward, useDismiss } from "@/app/hooks/use-dismiss";
import FormDrawer from "@/app/components/ui/form-drawer";
import { useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import Button from "@/app/components/ui/button";
import { selectMenuClassName, selectTriggerClassName } from "@/app/components/ui/select-styles";
import type { ModelSelectionResponse } from "@/app/lib/api/types";
import i18n from "@/app/lib/i18n";

interface ModelSelectionPickerProps {
  models: ModelSelectionResponse[];
  compact?: boolean;
  /** Horizontal menu anchor, independent of the trigger's compact styling. */
  align?: "start" | "end";
  loading: boolean;
  value: number | null;
  disabled?: boolean;
  onChange: (id: number | null) => void;
}

interface ProviderGroup {
  provider: string;
  items: ModelSelectionResponse[];
}

const providerStyles: Record<string, string> = {
  DeepSeek: "bg-info-bg text-info-text",
  Google: "bg-success-bg text-success-text",
  OpenAI: "bg-text-charcoal text-on-accent",
  Anthropic: "bg-warning-bg text-warning-text",
  "OpenAI Compatible": "bg-surface-secondary text-text-secondary",
};

function modelLabel(model: ModelSelectionResponse): string {
  return `${model.provider.provider} / ${model.display_name || model.model_name}`;
}

function providerClass(provider: string): string {
  return providerStyles[provider] ?? "bg-surface-secondary text-text-secondary";
}

function groupModels(
  models: ModelSelectionResponse[],
  query: string
): ProviderGroup[] {
  const normalizedQuery = query.trim().toLowerCase();
  const filtered = normalizedQuery
    ? models.filter((model) =>
        [
          model.provider.provider,
          model.provider.name,
          model.display_name,
          model.model_name,
        ]
          .join(" ")
          .toLowerCase()
          .includes(normalizedQuery)
      )
    : models;

  const groups = new Map<string, ModelSelectionResponse[]>();
  for (const model of filtered) {
    const provider = model.provider.provider || i18n.t("chat.other");
    groups.set(provider, [...(groups.get(provider) ?? []), model]);
  }

  return Array.from(groups.entries()).map(([provider, items]) => ({
    provider,
    items,
  }));
}

function EmptyState({
  loading,
  query,
}: {
  loading: boolean;
  query: string;
}) {
  const { t } = useTranslation();

  return (
    <div className="px-4 py-8 text-center text-sm text-text-muted">
      {loading
        ? t("chat.loadingModels")
        : query
          ? t("chat.noMatchingModels")
          : t("chat.noModels")}
    </div>
  );
}

function SelectionList({
  groups,
  selectedId,
  query,
  loading,
  onSelect,
}: {
  groups: ProviderGroup[];
  selectedId: number | null;
  query: string;
  loading: boolean;
  onSelect: (id: number | null) => void;
}) {
  const { t } = useTranslation();

  if (groups.length === 0) {
    return <EmptyState loading={loading} query={query} />;
  }

  return (
    <div className="space-y-4">
      {!query && (
        <button
          type="button"
          onClick={() => onSelect(null)}
          className={`flex w-full items-center justify-between rounded-xl px-3 py-2.5 text-left text-sm transition ${
            selectedId === null
              ? "bg-info-bg text-info-text"
              : "text-text-secondary hover:bg-surface-secondary"
          }`}
        >
          <span>{t("chat.noSelection")}</span>
          {selectedId === null && (
            <span className="text-xs font-semibold">{t("common.current")}</span>
          )}
        </button>
      )}

      {groups.map((group) => (
        <section key={group.provider} className="space-y-2">
          <div className="flex items-center justify-between px-1">
            <div className="flex items-center gap-2">
              <span
                className={`rounded-full px-2.5 py-1 text-xs font-semibold ${providerClass(group.provider)}`}
              >
                {group.provider}
              </span>
              <span className="text-xs text-text-muted">
                <NumericText>{t("chat.modelsCount", { count: group.items.length })}</NumericText>
              </span>
            </div>
          </div>

          <div className="space-y-1">
            {group.items.map((model) => {
              const selected = model.id === selectedId;
              const imageInput = model.metadata?.image_input;
              const ImageIcon = imageInput == null ? CircleHelp : imageInput ? Image : ImageOff;
              const imageLabel = imageInput == null
                ? t("chat.imageInputUnknown")
                : t(imageInput ? "chat.imageInput" : "chat.imageInputUnsupported");
              return (
                <button
                  key={model.id}
                  type="button"
                  onClick={() => onSelect(model.id)}
                  className={`group flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left transition ${
                    selected
                      ? "bg-text-charcoal text-on-accent shadow-sm"
                      : "hover:bg-surface-secondary"
                  }`}
                >
                  <span
                    className={`flex h-8 w-8 shrink-0 items-center justify-center rounded-full text-xs font-semibold ${
                      selected
                        ? "bg-surface-primary/15 text-on-accent"
                        : providerClass(group.provider)
                    }`}
                  >
                    {group.provider.slice(0, 1).toUpperCase()}
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-sm font-medium">
                      {model.display_name || model.model_name}
                    </span>
                    <span
                      className={`mt-0.5 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs ${
                        selected ? "text-on-accent/65" : "text-text-muted"
                      }`}
                    >
                      <span className="max-w-full truncate">
                        {model.provider.name}
                        {model.display_name && model.display_name !== model.model_name && ` · ${model.model_name}`}
                      </span>
                      <span className="inline-flex items-center gap-1">
                        <ImageIcon aria-hidden="true" size={13} />
                        {imageLabel}
                      </span>
                    </span>
                  </span>
                  {selected && (
                    <span className="shrink-0 text-xs font-semibold">
                      {t("common.current")}
                    </span>
                  )}
                </button>
              );
            })}
          </div>
        </section>
      ))}
    </div>
  );
}

export default function ModelSelectionPicker({
  models,
  loading,
  value,
  disabled = false,
  compact = false,
  align = compact ? "end" : "start",
  onChange,
}: ModelSelectionPickerProps) {
  const { t } = useTranslation();
  const mobile = useMediaQuery("(max-width: 767px)");
  const [open, setOpen] = useState(false);
  const [expanded, setExpanded] = useState(false);
  const [query, setQuery] = useState("");
  const [upward, setUpward] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);

  const selected = useMemo(
    () => models.find((model) => model.id === value) ?? null,
    [models, value]
  );
  const groups = useMemo(() => groupModels(models, query), [models, query]);
  const isDisabled = disabled || loading || models.length === 0;

  // The drawer handles its own Escape; outside clicks only close the inline popover.
  useDismiss(rootRef, open, (reason) => {
    setQuery("");
    setOpen(false);
    if (reason === "escape") triggerRef.current?.focus();
  });

  const handleSelect = (id: number | null) => {
    onChange(id);
    setQuery("");
    setOpen(false);
    setExpanded(false);
  };

  const renderPickerContent = (listClassName: string) => (
    <>
      <div className="relative">
        <svg
          className="pointer-events-none absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-text-muted"
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path
            strokeLinecap="round"
            strokeLinejoin="round"
            strokeWidth={2}
            d="M21 21l-4.35-4.35m1.1-5.15a6.25 6.25 0 11-12.5 0 6.25 6.25 0 0112.5 0z"
          />
        </svg>
        <input
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          aria-label={t("chat.searchModels")}
          placeholder={t("chat.searchModels")}
          className="h-10 w-full rounded-xl bg-surface-secondary pl-9 pr-3 text-sm text-text-primary outline-none transition"
        />
      </div>
      <div className={listClassName}>
        <SelectionList
          groups={groups}
          selectedId={value}
          query={query}
          loading={loading}
          onSelect={handleSelect}
        />
      </div>
    </>
  );

  return (
    <div ref={rootRef} className="relative flex min-w-0 items-center gap-2">
      {!compact && <span className="shrink-0 text-xs text-text-muted">{t("chat.modelLabel")}</span>}
      <button
        ref={triggerRef}
        type="button"
        onClick={() => {
          if (!isDisabled) {
            if (mobile) { setExpanded(true); return; }
            if (open) setQuery("");
            else setUpward(shouldOpenUpward(triggerRef.current, 480));
            setOpen(!open);
          }
        }}
        disabled={isDisabled}
        data-open={open}
        aria-haspopup="dialog"
        aria-expanded={open || expanded}
        aria-label={t("chat.chooseModel")}
        title={disabled ? t("chat.modelSwitchDisabled") : selected ? modelLabel(selected) : undefined}
        className={`${selectTriggerClassName("md", "outline")} h-9 w-auto min-w-40 max-w-72`}
      >
        <span className="min-w-0 flex-1 truncate font-medium">
          {loading
            ? t("common.loading")
            : selected
              ? compact ? selected.display_name || selected.model_name : modelLabel(selected)
              : models.length === 0
                ? t("chat.noModels")
                : t("chat.noSelection")}
        </span>
        <ChevronDown
          aria-hidden="true"
          size={16}
          className={`shrink-0 text-text-muted transition-transform duration-150 ${open ? "rotate-180" : ""}`}
        />
      </button>

      {open && (
        <div role="dialog" aria-label={t("chat.chooseModel")} className={`${selectMenuClassName} ${align === "end" ? "right-0" : "left-0"} ${upward ? "bottom-[calc(100%+6px)]" : "top-[calc(100%+6px)]"} w-[26rem] max-w-[calc(100vw-2rem)] p-3`}>
          {renderPickerContent("mt-4 max-h-[22rem] overflow-y-auto pr-1")}
          <div className="mt-3 flex items-center justify-between border-t border-border-light pt-3">
            <span className="text-xs text-text-muted">
              <NumericText>{t("chat.modelsCount", { count: models.length })}</NumericText>
            </span>
            <Button
              variant="secondary"
              size="sm"
              onClick={() => {
                setExpanded(true);
                setOpen(false);
              }}
            >
              {t("chat.expandSelection")}
            </Button>
          </div>
        </div>
      )}

      <FormDrawer open={expanded} title={t("chat.chooseModel")} onClose={() => { setQuery(""); setExpanded(false); }}>
        {renderPickerContent("mt-4")}
      </FormDrawer>
    </div>
  );
}
