import { Maximize2, Search, SearchX, X } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import Modal from "@/app/components/ui/modal";

const batchSize = 100;

interface CatalogBrowserProps<T> {
  kind: "models" | "providers";
  disabled: boolean;
  action?: {
    label: string;
    icon: ReactNode;
    title: string;
    onOpen?: () => void;
    onClose?: () => void;
  };
  emptyState?: ReactNode;
  search: (query: string) => readonly T[];
  onSelect: (item: T) => void;
  summary?: (count: number) => ReactNode;
  children: (results: readonly T[], optionProps: (index: number) => {
    id: string;
    role: "option";
    "data-active": boolean;
    onClick: () => void;
  }) => ReactNode;
}

export default function CatalogBrowser<T>({
  kind, disabled, search, onSelect, summary, children, action, emptyState,
}: CatalogBrowserProps<T>) {
  const { t } = useTranslation();
  const models = kind === "models";
  const expand = action?.label ?? t(models ? "catalog.expandModels" : "catalog.expand");
  const title = action?.title ?? t(models ? "catalog.modelsTitle" : "catalog.pickerTitle");
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [active, setActive] = useState(-1);
  const input = useRef<HTMLInputElement>(null);
  const listId = useId();
  const [limit, setLimit] = useState(batchSize);
  const results = useMemo(() => open ? search(query) : [], [open, query, search]);
  // Keep keyboard navigation and search over the entire provider list, but
  // avoid mounting thousands of rows when opening a large gateway.
  const visible = action ? results.slice(0, limit) : results;

  useEffect(() => {
    if (open) input.current?.focus();
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const target = active < 0 ? listId : `${listId}-${active}`;
    document.getElementById(target)?.scrollIntoView?.({ block: active < 0 ? "start" : "nearest" });
  }, [active, listId, open, query]);

  function setSearch(text: string) {
    setQuery(text);
    setActive(-1);
    setLimit(batchSize);
  }

  function close() {
    setOpen(false);
    action?.onClose?.();
  }

  function choose(option: T) {
    if (disabled) return;
    onSelect(option);
    close();
  }

  function onKeyDown(event: KeyboardEvent<HTMLInputElement>) {
    if (event.nativeEvent.isComposing) return;
    if (event.key === "Enter") {
      event.preventDefault();
      const match = results[active] ?? results[0];
      if (match) choose(match);
    } else if (results.length && (event.key === "ArrowDown" || event.key === "ArrowUp")) {
      event.preventDefault();
      const last = results.length - 1;
      const next = event.key === "ArrowDown"
        ? active < last ? active + 1 : 0
        : active > 0 && active <= last ? active - 1 : visible.length - 1;
      if (next >= limit) setLimit(next + batchSize);
      setActive(next);
    }
  }

  return (
    <>
      <button
        type="button"
        title={expand}
        aria-label={expand}
        aria-haspopup="dialog"
        aria-expanded={open}
        className={action
          ? "inline-flex min-h-7 shrink-0 items-center gap-1.5 rounded-md px-2 text-xs font-medium text-text-secondary transition-colors hover:bg-surface-secondary hover:text-text-primary disabled:opacity-50"
          : "inline-flex size-10 shrink-0 items-center justify-center rounded-xl border border-border-default text-text-secondary transition-colors hover:bg-surface-secondary hover:text-text-primary disabled:opacity-50"}
        disabled={disabled}
        onClick={() => { setSearch(""); setOpen(true); action?.onOpen?.(); }}
      >
        {action ? <>{action.icon}{action.label}</> : <Maximize2 size={17} aria-hidden />}
      </button>
      <Modal
        open={open}
        title={title}
        onClose={close}
        wide={models}
        contentClassName={models ? "h-[34rem] !py-2" : "h-[32rem]"}
        toolbar={
          <>
            <div className="relative flex items-center">
              <Search size={17} aria-hidden className="pointer-events-none absolute left-3 text-text-muted" />
              <input
                ref={input}
                role="combobox"
                aria-autocomplete="list"
                aria-expanded={open}
                aria-label={t(models ? "catalog.searchModels" : "catalog.searchProviders")}
                aria-controls={open ? listId : undefined}
                aria-activedescendant={results[active] ? `${listId}-${active}` : undefined}
                value={query}
                onChange={(event) => setSearch(event.target.value)}
                onKeyDown={onKeyDown}
                placeholder={t(models ? "catalog.modelSearchHint" : "catalog.searchHint")}
                autoComplete="off"
                spellCheck={false}
                className="h-10 w-full rounded-xl border border-border-default bg-surface-secondary pl-10 pr-9 text-base sm:text-sm"
              />
              {query && (
                <button type="button" aria-label={t("catalog.clearSearch")}
                  className="absolute right-1 flex size-8 items-center justify-center rounded-lg text-text-muted hover:text-text-primary"
                  onClick={() => { setSearch(""); input.current?.focus(); }}>
                  <X size={16} aria-hidden />
                </button>
              )}
            </div>
            {summary?.(results.length)}
          </>
        }
      >
        <div role="listbox" id={listId} aria-label={title} className={models ? "-mx-2 scroll-mt-2" : "scroll-mt-4"}>
          {children(visible, (index) => ({
            role: "option",
            id: `${listId}-${index}`,
            "data-active": index === active,
            onClick: () => choose(results[index]),
          }))}
        </div>
        {visible.length < results.length && (
          <button type="button" className="mt-2 w-full rounded-lg bg-surface-secondary px-3 py-2.5 text-sm font-medium hover:bg-border-default"
            onClick={() => setLimit((previous) => previous + batchSize)}>
            {t("discovery.more", { count: Math.min(batchSize, results.length - visible.length) })}
          </button>
        )}
        {!results.length && (emptyState ?? (
          <div role="status" className="flex flex-col items-center gap-2 py-12 text-center">
            <SearchX size={26} aria-hidden className="mb-1 text-text-muted" />
            <p className="text-sm font-semibold">{t(models ? "catalog.noModelsFound" : "catalog.noProvidersFound")}</p>
            <p className="text-xs text-text-muted">{t(models ? "catalog.tryModel" : "catalog.tryAnother")}</p>
          </div>
        ))}
      </Modal>
    </>
  );
}
