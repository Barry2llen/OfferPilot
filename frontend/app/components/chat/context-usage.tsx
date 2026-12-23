import NumericText from "@/app/components/ui/numeric-text";
import { useEffect, useId, useRef, useState } from "react";
import { FoldVertical, LoaderCircle } from "lucide-react";
import { useTranslation } from "react-i18next";
import Button from "@/app/components/ui/button";
import { useDismiss } from "@/app/hooks/use-dismiss";
import type { useContextUsage } from "@/app/hooks/use-context-usage";
import type { ContextCompactionStatus } from "@/app/lib/chat/types";
import { formatLocaleNumber, getCurrentLocale } from "@/app/lib/i18n";

type Props = ReturnType<typeof useContextUsage> & {
  budget: number;
  trigger: number;
  automatic: ContextCompactionStatus;
};

export default function ContextUsage({
  usage, budget, trigger, compact, running, busy, empty, automatic,
}: Props) {
  const { t } = useTranslation();
  const id = useId();
  const root = useRef<HTMLDivElement>(null);
  const anchor = useRef<HTMLButtonElement>(null);
  const timer = useRef<number | undefined>(undefined);
  const [open, setOpen] = useState(false);
  const result = usage?.result;
  const used = result?.after_tokens;
  const limit = result?.available_input_tokens ?? budget;
  const threshold = result?.trigger_input_tokens ?? trigger;
  const ratio = used === undefined || !limit ? 0 : used / limit;
  const working = running || automatic === "running";
  const danger = usage?.error || (automatic === "failed" && usage?.status !== "done");
  const nearLimit = used !== undefined && used >= threshold;
  const percentage = new Intl.NumberFormat(getCurrentLocale(), {
    style: "percent", maximumFractionDigits: 1,
  }).format(ratio);
  const estimate = used !== undefined
    ? t("chat.contextEstimate", { used: formatLocaleNumber(used), limit: formatLocaleNumber(limit) })
    : t(empty ? "chat.compactEmpty" : busy ? "chat.contextBusy" : usage?.status === "unavailable"
        ? "chat.contextUnavailable" : "chat.contextEstimating");
  const triggerLabel = result?.auto_compact_enabled === false
    ? t("chat.autoSummaryOff")
    : t("chat.contextTrigger", { value: formatLocaleNumber(threshold) });
  const status = working ? t("chat.contextCompacting")
    : usage?.error ?? (usage?.status === "done" ? usage.feedback
      : automatic === "failed" ? t("chat.contextCompactionFailed")
      : automatic === "completed" ? t("chat.contextCompacted") : undefined);

  useEffect(() => () => window.clearTimeout(timer.current), []);
  useDismiss(root, open, (reason) => {
    window.clearTimeout(timer.current);
    if (reason === "escape") anchor.current?.focus();
    setOpen(false);
  });

  return (
    <div
      ref={root}
      className="flex shrink-0"
      onPointerEnter={(event) => {
        window.clearTimeout(timer.current);
        if (event.pointerType === "mouse") setOpen(true);
      }}
      onPointerLeave={(event) => {
        if (event.pointerType !== "mouse") return;
        timer.current = window.setTimeout(() => {
          if (!root.current?.querySelector(":focus-visible")) setOpen(false);
        }, 150);
      }}
      onFocus={(event) => {
        if (event.target.matches(":focus-visible")) setOpen(true);
      }}
      onBlur={(event) => {
        if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setOpen(false);
      }}
    >
      <button
        ref={anchor}
        type="button"
        aria-label={[t("chat.contextUsage"), used !== undefined && percentage, working && t("chat.compactingNow")].filter(Boolean).join(" ")}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={open ? id : undefined}
        className="composer-icon-button focus-visible:outline-2 focus-visible:outline-brand-blue"
        onClick={(event) => {
          if (event.detail === 0 || (event.currentTarget.matches(":hover") && !matchMedia("(pointer: coarse)").matches)) {
            setOpen(true);
          } else {
            setOpen((visible) => !visible);
          }
        }}
      >
        <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true" fill="none" strokeWidth="2.8"
          className={working ? "motion-safe:animate-spin" : "-rotate-90"}>
          <circle cx="12" cy="12" r="9" className="stroke-text-muted/25" />
          <circle cx="12" cy="12" r="9" pathLength="1" strokeLinecap="round"
            strokeDasharray={`${working ? 0.68 : Math.min(1, ratio)} 1`}
            className={danger ? "stroke-error-text" : nearLimit ? "stroke-warning-text" : "stroke-brand-blue"} />
        </svg>
      </button>
      {open && (
        <div className="absolute right-0 bottom-full z-40 w-[min(18rem,calc(100vw-3rem))] pb-2.5">
          <div role="dialog" id={id} aria-labelledby={`${id}-title`}
            className="select-menu max-h-[min(25rem,60dvh)] overflow-y-auto rounded-2xl border border-border-light bg-surface-primary p-4 text-xs leading-relaxed text-text-secondary shadow-elevated">
            <div className="flex items-center justify-between gap-2">
              <h3 id={`${id}-title`} className="text-sm font-semibold text-text-primary">{t("chat.contextUsage")}</h3>
              {used !== undefined && <span className="text-sm font-mono font-medium tabular-nums text-text-primary">{percentage}</span>}
            </div>
            {used !== undefined && (
              <div className="relative my-2.5 h-1.5 rounded-full bg-border-light" aria-hidden>
                <div className={`h-full rounded-full transition-[width] ${nearLimit ? "bg-warning-text" : "bg-brand-blue"}`}
                  style={{ width: `${Math.min(1, ratio) * 100}%` }} />
                <div className="absolute -top-0.5 h-2.5 w-px bg-text-muted" style={{ left: `${100 * threshold / limit}%` }} />
              </div>
            )}
            <p className="mt-1"><NumericText>{estimate}</NumericText></p>
            <p className="text-text-muted"><NumericText>{triggerLabel}</NumericText></p>
            <div role="status" aria-live="polite" className={`mt-2 wrap-anywhere empty:hidden ${danger ? "text-error-text" : "text-text-primary"}`}>
              {status && <NumericText>{status}</NumericText>}
            </div>
            <div className="mt-3 flex items-center justify-between gap-2 border-t border-border-light pt-3">
              <kbd className="rounded-md bg-surface-secondary px-1.5 py-0.5 font-mono text-text-secondary">/compact</kbd>
              <Button type="button" size="sm"
                aria-disabled={working || busy || empty} aria-busy={working}
                className="aria-disabled:cursor-default aria-disabled:opacity-60"
                onClick={() => { if (!working && !busy && !empty) compact(false); }}
                title={t(busy ? "chat.contextBusy" : "chat.compactCommand")}>
                {working ? <LoaderCircle size={14} className="motion-safe:animate-spin" aria-hidden /> : <FoldVertical size={14} aria-hidden />}
                {t(working ? "chat.compactingNow" : "chat.compactNow")}
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
