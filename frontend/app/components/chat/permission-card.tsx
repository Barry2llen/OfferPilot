import { Check, ChevronDown, ShieldQuestion, Terminal, TriangleAlert } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { PendingPermissionInput } from "@/app/lib/api/types";
import Button from "@/app/components/ui/button";

type PreviewProps = { parameters: PendingPermissionInput["parameters"] };

function Arguments({ parameters }: PreviewProps) {
  const { t } = useTranslation();
  return (
    <div>
      <p className="mb-1 text-xs text-text-muted">{t("chat.permission.parameters")}</p>
      <pre className="max-h-72 overflow-auto whitespace-pre-wrap rounded-lg bg-surface-secondary p-3 text-xs leading-5">
        {JSON.stringify(parameters, null, 2)}
      </pre>
    </div>
  );
}

function ShellPreview({ parameters }: PreviewProps) {
  const { t } = useTranslation();
  return (
    <div className="space-y-3">
      <div className="overflow-hidden rounded-xl bg-zinc-900 text-zinc-100">
        <details className="group border-b border-white/10 text-xs text-zinc-300">
          <summary className="flex cursor-pointer list-none items-center gap-2 px-3 py-2 hover:bg-white/5">
            <Terminal aria-hidden size={15} className="shrink-0" />
            <code>{String(parameters.shell).split(/[\\/]/).pop()}</code>
            <ChevronDown aria-hidden size={14} className="ml-auto transition-transform group-open:rotate-180" />
          </summary>
          <code className="block px-3 pb-3 leading-5">{String(parameters.shell)}</code>
        </details>
        <pre dir="ltr" className="max-h-72 overflow-auto whitespace-pre-wrap p-3 text-[13px] leading-5">
          {String(parameters.command)}
        </pre>
      </div>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1.5 text-xs leading-5">
        <dt className="col-span-2 text-text-muted sm:col-span-1">{t("chat.shell.cwd")}</dt>
        <dd className="col-span-2 font-mono sm:col-span-1">{String(parameters.cwd)}</dd>
        <dt className="text-text-muted">{t("chat.permission.timeout")}</dt>
        <dd>{t("chat.permission.seconds", { count: Number(parameters.timeout) })}</dd>
      </dl>
      <p className="flex gap-2 rounded-lg bg-warning-bg px-3 py-2 text-xs leading-5 text-text-primary">
        <TriangleAlert aria-hidden size={15} className="mt-0.5 shrink-0 text-warning-text" />
        {t("chat.permission.warning")}
      </p>
    </div>
  );
}

const previews = new Map([["shell", ShellPreview]]);

export default function PermissionCard({ input, busy, onDecision }: {
  input: PendingPermissionInput;
  busy: boolean;
  onDecision: (decision: "approve" | "deny") => void;
}) {
  const { t } = useTranslation();
  const Preview = previews.get(input.tool_name) ?? Arguments;
  return (
    <section aria-busy={busy} className="min-w-0 space-y-3 rounded-2xl border border-border-default bg-surface-primary p-4 text-sm text-text-primary shadow-sm [overflow-wrap:anywhere] sm:p-5">
      <h3 className="flex flex-wrap items-center gap-2 font-semibold">
        <ShieldQuestion size={18} aria-hidden />
        {t("chat.permission.title")}
        <code className="rounded-md bg-surface-secondary px-2 py-1 text-xs font-medium">{input.tool_name}</code>
      </h3>
      <div>
        <p className="mb-1 text-xs text-text-muted">{t("chat.permission.reason")}</p>
        <p className="whitespace-pre-wrap leading-relaxed">{input.reason}</p>
      </div>
      <Preview parameters={input.parameters} />
      <div className="flex justify-end gap-2 pt-1">
        {busy && <span role="status" className="self-center text-xs text-text-muted">{t("chat.permission.busy")}</span>}
        <Button type="button" variant="secondary" disabled={busy} onClick={() => onDecision("deny")}>
          {t("chat.permission.deny")}
        </Button>
        <Button type="button" disabled={busy} onClick={() => onDecision("approve")}>
          <Check aria-hidden size={16} />{t("chat.permission.approve")}
        </Button>
      </div>
    </section>
  );
}
