import { Terminal } from "lucide-react";
import NumericText from "@/app/components/ui/numeric-text";
import { useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { AnimatePresence, motion } from "motion/react";
import { Link } from "react-router";
import type { WebSource as SearchResult } from "@/app/lib/api/types";
import type { AnalysisToolProgress, ToolCallEntry } from "@/app/lib/chat/types";
import { analysisDetailPath } from "@/app/lib/analysis-events/links";
import i18n from "@/app/lib/i18n";

type ToolStatus = ToolCallEntry["status"];

interface ToolCallCardProps {
  entry: ToolCallEntry;
  defaultExpanded?: boolean;
}

interface QueryToolOutput {
  question: string;
  choice: string;
  note: string | null;
  firstChoice?: string;
  firstChoiceDescription?: string;
  secondChoice?: string;
  secondChoiceDescription?: string;
  thirdChoice?: string;
  thirdChoiceDescription?: string;
  selected_options?: { id: string; label: string }[];
  free_text?: string | null;
}

const statusLabelKeys: Record<ToolStatus, string> = {
  running: "chat.toolRunning",
  success: "chat.toolSuccess",
  error: "chat.toolFailed",
};

const statusClassNames: Record<ToolStatus, string> = {
  running: "text-info-text",
  success: "text-success-text",
  error: "text-error-text",
};

const dotClassNames: Record<ToolStatus, string> = {
  running: "bg-info-text animate-pulse",
  success: "bg-success-text",
  error: "bg-error-text",
};

const similarToolNames = new Set(["find_similar", "find_similar_exa"]);
const searchToolNames = new Set(["web_search", "web_search_exa", ...similarToolNames]);
const fetchToolNames = new Set(["web_fetch", "web_fetch_exa"]);
const analysisToolNames = new Set(["analyze_resume", "analyze_job_description"]);

export default function ToolCallCard({
  entry,
  defaultExpanded = false,
}: ToolCallCardProps) {
  useTranslation();
  const [expanded, setExpanded] = useState(defaultExpanded);
  const isWebTool = isWebResultTool(entry.name);
  const isQuery = isQueryTool(entry.name);
  const isAnalysis = isAnalysisTool(entry.name);
  const canExpand = hasToolDetails(entry);
  const searchResults = useMemo(() => {
    const results = getSearchResults(entry.name, entry.output);
    // Fetch counts include every requested URL, even when it cannot be linked.
    return isFetchTool(entry.name) ? results : results.filter((result) => safeWebUrl(result.url));
  }, [entry.name, entry.output]);
  const showSearchEmpty =
    isWebTool &&
    entry.status === "success" &&
    entry.output !== undefined &&
    searchResults.length === 0;
  const summary = buildSummary(entry, searchResults, showSearchEmpty);
  const partial = entry.status === "success" && searchResults.some((result) => result.error);
  const statusLabel = partial ? i18n.t("chat.webPartial") : getStatusLabel(entry);
  const toolDisplayName = getToolDisplayName(entry);
  const shellDuration = entry.name === "shell" ? shellData(entry)?.duration_ms : undefined;

  return (
    <div className="py-1">
      <div
        className={`mx-auto w-full max-w-3xl rounded-xl border bg-surface-primary/60 ${
          entry.status === "error" ? "border-error-text/25" : "border-border-default"
        }`}
      >
        <button
          type="button"
          onClick={canExpand ? () => setExpanded((value) => !value) : undefined}
          disabled={!canExpand}
          className={`flex w-full items-center gap-2 px-3 py-2 text-left text-sm text-text-secondary transition-colors ${
            canExpand ? "hover:bg-surface-secondary/45" : "cursor-default"
          }`}
          aria-expanded={canExpand ? expanded : undefined}
        >
          <span
            className={`h-2 w-2 shrink-0 rounded-full ${partial ? "bg-info-text" : dotClassNames[entry.status]}`}
          />
          <ToolIcon name={entry.name} className="w-4 h-4 text-text-secondary shrink-0" />
          <span className="min-w-0 flex-1">
            <span className="flex items-center gap-2">
              <span className="truncate text-sm font-medium text-text-secondary">
                {toolDisplayName}
              </span>
              {statusLabel && (
                <span
                  className={`shrink-0 text-xs font-medium ${
                    partial ? "text-info-text" : statusClassNames[entry.status]
                  }`}
                >
                  {statusLabel}
                </span>
              )}
              {typeof shellDuration === "number" && (
                <span className="ml-auto shrink-0 text-xs tabular-nums text-text-muted">
                  {i18n.t("chat.shell.duration", { ms: shellDuration.toLocaleString(i18n.language) })}
                </span>
              )}
            </span>
            {summary && (
              <span className={`mt-0.5 block truncate text-xs text-text-muted ${entry.name === "shell" ? "font-mono" : ""}`}>
                {isAnalysis ? <NumericText>{summary}</NumericText> : summary}
              </span>
            )}
          </span>
          {canExpand && (
            <svg
              className={`h-3.5 w-3.5 shrink-0 text-text-muted transition-transform ${
                expanded ? "rotate-90" : ""
              }`}
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
            >
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
            </svg>
          )}
        </button>

        {entry.analysis && (
          <div className="px-3 pb-2 text-xs">
            <Link to={analysisDetailPath(entry.analysis.resourceType, entry.analysis.resourceId)}
              className="font-medium text-brand-blue hover:underline">
              {i18n.t("chat.openAnalysis")} <span aria-hidden="true">→</span>
            </Link>
          </div>
        )}
        <AnimatePresence>
          {canExpand && expanded && (
            <motion.div
              className="overflow-hidden border-t border-border-default px-3 py-2"
              initial={{ height: 0, opacity: 0 }}
              animate={{ height: "auto", opacity: 1 }}
              exit={{ height: 0, opacity: 0 }}
              transition={{ duration: 0.2, ease: "easeInOut" }}
            >
              {entry.name === "shell" && shellData(entry) ? (
                <ShellDetails entry={entry} />
              ) : isAnalysis && entry.analysis ? (
                <AnalysisToolDetails analysis={entry.analysis} />
              ) : isQuery ? (
                <QueryToolDetails entry={entry} />
              ) : isWebTool && searchResults.length > 0 ? (
                <SearchResultList results={searchResults} />
              ) : isWebTool && entry.status === "error" ? (
                <div className="text-xs text-error-text">{summary}</div>
              ) : showSearchEmpty ? (
                <SearchEmptyState />
              ) : (
                <ToolRawDetails entry={entry} />
              )}
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </div>
  );
}

function AnalysisToolDetails({ analysis }: { analysis: AnalysisToolProgress }) {
  const progress = Math.round(Math.max(0, Math.min(analysis.progress, 1)) * 100);
  const detail =
    analysis.status === "failed"
      ? analysis.error || analysis.modelError || i18n.t("chat.analysisFailed")
      : analysis.message ||
        (analysis.status === "parsed"
          ? i18n.t("chat.analysisComplete")
          : i18n.t("chat.analysisWorking"));

  return (
    <div className="space-y-2 text-xs leading-relaxed text-text-secondary">
      <div className="flex items-center justify-between gap-2">
        <span>{detail}</span>
        <span className="shrink-0 font-mono font-medium tabular-nums text-text-muted">{progress}%</span>
      </div>
      <div
        className="h-1.5 overflow-hidden rounded-full bg-surface-secondary"
        role="progressbar"
        aria-label={i18n.t("chat.analysisWorking")}
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={progress}
      >
        <div
          className={`h-full rounded-full transition-[width] ${
            analysis.status === "failed" ? "bg-error-text" : "bg-primary-500"
          }`}
          style={{ width: `${progress}%` }}
        />
      </div>
      {analysis.modelError && (
        <DetailBlock
          label={i18n.t("chat.analysisModelRetry")}
          value={analysis.modelError}
          tone="error"
        />
      )}
      {analysis.error && analysis.error !== analysis.modelError && (
        <DetailBlock
          label={i18n.t("chat.analysisError")}
          value={analysis.error}
          tone="error"
        />
      )}
    </div>
  );
}

function QueryToolDetails({ entry }: { entry: ToolCallEntry }) {
  const question = getQueryQuestion(entry);
  const answer = getQueryAnswer(entry);

  return (
    <div className="space-y-2 whitespace-pre-wrap break-words text-xs leading-relaxed text-text-secondary">
      <DetailBlock label={i18n.t("chat.question")} value={question || i18n.t("chat.noQuestion")} />
      {entry.status === "success" && (
        <DetailBlock label={i18n.t("chat.answer")} value={answer || i18n.t("chat.noAnswer")} />
      )}
      {entry.status === "running" && (
        <DetailBlock label={i18n.t("chat.status")} value={i18n.t("chat.waitingUserDecision")} />
      )}
    </div>
  );
}

function shellData(entry: ToolCallEntry) {
  const value = entry.output ?? entry.input;
  if (!value || typeof value !== "object" || !("command" in value) || typeof value.command !== "string") return;
  return value as Record<string, unknown> & { command: string };
}

function shellSummary(entry: ToolCallEntry) {
  const data = shellData(entry);
  if (!data) return entry.error || "";
  return data.command.trim().split("\n")[0];
}

function ShellDetails({ entry }: { entry: ToolCallEntry }) {
  const { t } = useTranslation();
  const data = shellData(entry);
  if (!data) return null;
  return (
    <div className="min-w-0 space-y-2 text-xs">
      {typeof data.cwd === "string" && (
        <div className="text-text-muted [overflow-wrap:anywhere]">
          {t("chat.shell.cwd")} <code className="text-text-secondary">{data.cwd}</code>
        </div>
      )}
      <pre dir="ltr" className="max-h-48 overflow-auto rounded-lg bg-surface-secondary p-3 font-mono leading-relaxed text-text-primary whitespace-pre-wrap [overflow-wrap:anywhere]">{data.command}</pre>
      {(["stdout", "stderr"] as const).map((key) => {
        const value = data[key];
        return typeof value === "string" && value.length > 0 ? (
          <div key={key} className={key === "stderr" ? "text-error-text" : "text-text-secondary"}>
            <div className="mb-1 font-medium">{t(`chat.shell.${key}`)}</div>
            <pre dir="ltr" className="max-h-64 overflow-auto font-mono leading-relaxed whitespace-pre-wrap [overflow-wrap:anywhere]">{value}</pre>
          </div>
        ) : null;
      })}
      {entry.error && !data.error && !data.stderr ? <div className="text-error-text">{entry.error}</div> : null}
      <div className="flex flex-wrap gap-2 text-text-muted">
        {typeof data.exit_code === "number" && <span>{t("chat.shell.exit", { code: data.exit_code })}</span>}
        {data.truncated === true && <span className="text-info-text">{t("chat.shell.truncated")}</span>}
      </div>
    </div>
  );
}

function ToolRawDetails({ entry }: { entry: ToolCallEntry }) {
  return (
    <div className="space-y-2 whitespace-pre-wrap break-words font-mono text-xs leading-relaxed text-text-secondary">
      {entry.input !== undefined && (
        <DetailBlock label="input" value={formatUnknown(entry.input)} />
      )}
      {entry.output !== undefined && (
        <DetailBlock label="output" value={formatUnknown(entry.output)} />
      )}
      {entry.error && (
        <DetailBlock label="error" value={entry.error} tone="error" />
      )}
      {entry.input === undefined && entry.output === undefined && !entry.error && (
        <span className="text-text-muted">{i18n.t("chat.noToolDetails")}</span>
      )}
    </div>
  );
}

function DetailBlock({
  label,
  value,
  tone = "default",
}: {
  label: string;
  value: string;
  tone?: "default" | "error";
}) {
  return (
    <div>
      <span className="text-text-muted">{label}:</span>{" "}
      <span className={tone === "error" ? "text-error-text" : ""}>{value}</span>
    </div>
  );
}

function SearchResultList({ results }: { results: SearchResult[] }) {
  return (
    <div className="space-y-1.5">
      {results.map((result, index) => (
        <SearchResultRow key={`${result.url}-${index}`} result={result} />
      ))}
    </div>
  );
}

function SearchResultRow({ result }: { result: SearchResult }) {
  const href = safeWebUrl(result.url);
  const className = "flex items-center gap-2 rounded-lg border border-border-light bg-surface-primary px-2.5 py-2 text-xs";
  const details = (
    <>
      {result.error ? (
        <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-full bg-error-text/10 font-semibold text-error-text" aria-hidden="true">!</span>
      ) : (
        <Favicon src={result.favicon} />
      )}
      <span className="min-w-0 flex-1">
        <span className="block truncate font-medium text-text-primary" title={result.url}>
          {result.title || result.url}
        </span>
        {result.error ? (
          <span className="block wrap-anywhere text-error-text">
            {i18n.t(result.error === "no_content" ? "chat.webNoContent" : "chat.webReadError")}
            {result.http_status && ` · HTTP ${result.http_status}`}
            {result.tag && ` · ${result.tag}`}
          </span>
        ) : (
          <span className="block truncate text-xs text-text-muted">{formatUrl(result.url)}</span>
        )}
      </span>
    </>
  );

  if (!href) return <div className={className}>{details}</div>;
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer"
      className={`${className} transition-colors hover:border-primary-200 hover:bg-info-bg/35`}
    >
      {details}
      <svg
        className="h-3.5 w-3.5 shrink-0 text-text-muted"
        fill="none"
        stroke="currentColor"
        viewBox="0 0 24 24"
        aria-hidden="true"
      >
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M7 17L17 7M8 7h9v9" />
      </svg>
    </a>
  );
}

function SearchEmptyState() {
  return (
    <div className="rounded-lg border border-border-light bg-surface-secondary/50 px-3 py-2 text-xs text-text-muted">
      {i18n.t("chat.searchEmpty")}
    </div>
  );
}

function Favicon({ src }: { src?: string }) {
  const safeSrc = safeWebUrl(src);

  if (!safeSrc) {
    return <DefaultSiteIcon />;
  }

  return (
    <span
      aria-hidden="true"
      className="h-5 w-5 shrink-0 rounded-sm bg-surface-secondary bg-cover bg-center"
      style={{ backgroundImage: `url(${JSON.stringify(safeSrc)})` }}
    />
  );
}

function DefaultSiteIcon() {
  return (
    <span className="flex h-5 w-5 shrink-0 items-center justify-center rounded-sm bg-surface-secondary text-text-muted">
      <svg className="h-3.5 w-3.5" fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 3a9 9 0 100 18 9 9 0 000-18z" />
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M3.6 9h16.8M3.6 15h16.8M12 3c2 2.2 3 5.2 3 9s-1 6.8-3 9M12 3c-2 2.2-3 5.2-3 9s1 6.8 3 9" />
      </svg>
    </span>
  );
}

function getToolDisplayName(entry: ToolCallEntry): string {
  if (entry.name === "shell") return i18n.t("chat.shell.title");
  if (entry.output && typeof entry.output === "object" && "error" in entry.output && entry.output.error === "user_denied") {
    return i18n.t("chat.permission.denied");
  }
  if (isQueryTool(entry.name) && entry.status === "success") {
    return i18n.t("chat.askedQuestion");
  }
  if (similarToolNames.has(entry.name)) {
    return i18n.t("chat.similarPages");
  }
  if (isSearchTool(entry.name)) {
    return i18n.t("chat.webSearch");
  }
  if (isFetchTool(entry.name)) {
    return i18n.t("chat.webRead");
  }
  if (entry.name === "analyze_resume") {
    return i18n.t("chat.analyzeResume");
  }
  if (entry.name === "analyze_job_description") {
    return i18n.t("chat.analyzeJobDescription");
  }
  return entry.name || i18n.t("chat.unknownTool");
}

function getStatusLabel(entry: ToolCallEntry): string {
  if (isQueryTool(entry.name) && entry.status === "running") {
    return i18n.t("chat.waitingDecision");
  }
  if (entry.name === "shell") {
    const error = shellData(entry)?.error;
    if (typeof error === "string" && /^[a-z_]+$/.test(error) && i18n.exists(`chat.shell.${error}`)) {
      return i18n.t(`chat.shell.${error}`);
    }
  }
  const key = statusLabelKeys[entry.status];
  return key ? i18n.t(key) : "";
}

function ToolIcon({ name, className }: { name: string, className?: string }) {
  if (name === "shell") return <Terminal aria-hidden className={className} />;
  if (isQueryTool(name)) {
    return (
      <svg className={className} fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 18h.01" />
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9.09 9a3 3 0 115.82 1c-.7 1.2-1.91 1.63-2.47 2.25-.36.4-.44.82-.44 1.75" />
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M21 12a9 9 0 11-18 0 9 9 0 0118 0z" />
      </svg>
    );
  }
  if (isSearchTool(name)) {
    return (
      <svg className={className} fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M21 21l-6-6m2-5a7 7 0 11-14 0 7 7 0 0114 0z" />
      </svg>
    );
  }
  if (isFetchTool(name)) {
    return (
      <svg className={className} fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M13.828 10.172a4 4 0 00-5.656 0l-4 4a4 4 0 105.656 5.656l1.102-1.101m-.758-4.899a4 4 0 005.656 0l4-4a4 4 0 00-5.656-5.656l-1.1 1.1" />
      </svg>
    );
  }
  if (isAnalysisTool(name)) {
    return (
      <svg className={className} fill="none" stroke="currentColor" viewBox="0 0 24 24">
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 4.5h6M9 7.5h6M7.5 3h9A1.5 1.5 0 0118 4.5v15a1.5 1.5 0 01-1.5 1.5h-9A1.5 1.5 0 016 19.5v-15A1.5 1.5 0 017.5 3z" />
        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 12h6M9 15h4" />
      </svg>
    );
  }
  return (
    <svg className={className} fill="none" stroke="currentColor" viewBox="0 0 24 24">
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z" />
      <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
    </svg>
  );
}

function buildSummary(
  entry: ToolCallEntry,
  searchResults: SearchResult[],
  showSearchEmpty: boolean
): string {
  if (entry.name === "shell") return shellSummary(entry);
  if (isQueryTool(entry.name)) {
    return getQueryQuestion(entry) || i18n.t("chat.waitingUserDecision");
  }
  if (isAnalysisTool(entry.name) && entry.analysis) {
    return entry.error || getAnalysisSummary(entry.analysis);
  }
  if (entry.status === "running") {
    const query = getInputText(entry.input);
    return query
      ? i18n.t("chat.parameter", { value: query })
      : i18n.t("chat.toolWorking");
  }
  const failed = searchResults.filter((result) => result.error).length;
  if (failed) {
    return i18n.t("chat.webReadCounts", { success: searchResults.length - failed, failed });
  }
  if (isWebResultTool(entry.name) && entry.status === "error") {
    return entry.error || i18n.t("chat.webUnavailable");
  }
  if (entry.error) {
    return entry.error;
  }
  if (searchResults.length > 0) {
    return isFetchTool(entry.name)
      ? i18n.t("chat.webResults", {
          count: searchResults.length,
        })
      : i18n.t("chat.searchResults", {
          count: searchResults.length,
        });
  }
  if (showSearchEmpty) {
    return i18n.t("chat.searchEmpty");
  }
  if (entry.output !== undefined) {
    return truncate(formatUnknown(entry.output).replace(/\s+/g, " "), 80);
  }
  return "";
}

function getAnalysisSummary(analysis: AnalysisToolProgress): string {
  if (analysis.error) return analysis.error;
  if (analysis.status === "failed") {
    return analysis.error || analysis.modelError || i18n.t("chat.analysisFailed");
  }
  if (analysis.status === "parsed") {
    return i18n.t("chat.analysisComplete");
  }
  const progress = Math.round(Math.max(0, Math.min(analysis.progress, 1)) * 100);
  return analysis.message
    ? `${analysis.message} · ${progress}%`
    : `${i18n.t("chat.analysisWorking")} · ${progress}%`;
}

function getInputText(input?: Record<string, unknown>): string {
  if (!input) {
    return "";
  }
  const value = input.query ?? input.url ?? input.id;
  if (typeof value === "string") {
    return truncate(value, 80);
  }
  return truncate(formatUnknown(input).replace(/\s+/g, " "), 80);
}

function getSearchResults(toolName: string, output: unknown): SearchResult[] {
  if (!isWebResultTool(toolName)) {
    return [];
  }

  const parsed = parseMaybeJson(output);
  if (typeof parsed === "string") {
    return parseSearchResultText(parsed);
  }
  if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
    const item = parsed as Record<string, unknown>;
    if (Array.isArray(item.results)) {
      return searchResultsFromArray(item.results);
    }
    if (typeof item.url === "string" && item.url) {
      return [
        {
          url: item.url,
          title: typeof item.title === "string" ? item.title : undefined,
          favicon: typeof item.favicon === "string" ? item.favicon : undefined,
        },
      ];
    }
    return parseSearchResultText(extractTextBlocks(parsed));
  }
  if (!Array.isArray(parsed)) {
    return [];
  }

  return searchResultsFromArray(parsed);
}

function searchResultsFromArray(items: unknown[]): SearchResult[] {
  if (!items.some((item) => item && typeof item === "object" && "url" in item)) {
    return parseSearchResultText(extractTextBlocks(items));
  }

  return items.flatMap<SearchResult>((item) => {
    if (!item || typeof item !== "object" || !("url" in item)) {
      return [];
    }
    const url = (item as Record<string, unknown>).url;
    if (typeof url !== "string" || !url) {
      return [];
    }
    const { title, favicon, error, http_status, tag } = item as Record<string, unknown>;
    if (error === "fetch_failed" || error === "no_content") {
      return [{
        url, error,
        http_status: typeof http_status === "number" ? http_status : undefined,
        tag: typeof tag === "string" ? tag : undefined,
      }];
    }
    return [
      {
        url,
        title: typeof title === "string" ? title : undefined,
        favicon: typeof favicon === "string" ? favicon : undefined,
      },
    ];
  });
}

function isSearchTool(name: string): boolean {
  return searchToolNames.has(name);
}

function isFetchTool(name: string): boolean {
  return fetchToolNames.has(name);
}

function isWebResultTool(name: string): boolean {
  return isSearchTool(name) || isFetchTool(name);
}

function isQueryTool(name: string): boolean {
  return name === "query";
}

function isAnalysisTool(name: string): boolean {
  return analysisToolNames.has(name);
}

function hasToolDetails(entry: ToolCallEntry): boolean {
  return (
    entry.input !== undefined ||
    entry.output !== undefined ||
    Boolean(entry.error) ||
    Boolean(entry.analysis)
  );
}

function getQueryQuestion(entry: ToolCallEntry): string {
  const output = parseQueryToolOutput(entry.output);
  if (output?.question) {
    return output.question;
  }
  const question = entry.input?.question;
  return typeof question === "string" ? question : "";
}

function getQueryAnswer(entry: ToolCallEntry): string {
  const output = parseQueryToolOutput(entry.output);
  if (!output) {
    return "";
  }
  if (output.selected_options) {
    const parts = output.selected_options.map((option) => option.label);
    if (output.free_text) parts.push(output.free_text);
    if (output.note) parts.push(i18n.t("chat.note", { note: output.note }));
    return parts.join("\n");
  }
  if (output.choice === "other") {
    return output.note || i18n.t("chat.other");
  }

  const choiceText = getQueryChoiceText(entry.input, output.choice, output);
  if (!output.note) {
    return choiceText || output.choice;
  }
  return `${choiceText || output.choice} ${i18n.t("chat.note", { note: output.note })}`;
}

function getQueryChoiceText(
  input: Record<string, unknown> | undefined,
  choice: string,
  output?: QueryToolOutput | null
): string {
  const outputValue = output?.[choice as keyof QueryToolOutput];
  if (typeof outputValue === "string") {
    return outputValue;
  }
  const value = input?.[choice];
  return typeof value === "string" ? value : "";
}

function parseQueryToolOutput(output: unknown): QueryToolOutput | null {
  const parsed = parseMaybeJson(output);
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return null;
  }

  const item = parsed as Record<string, unknown>;
  if (Array.isArray(item.selected_options)) {
    const selected = item.selected_options.filter(
      (option): option is { id: string; label: string } =>
        Boolean(option) && typeof option === "object" &&
        typeof option.id === "string" && typeof option.label === "string",
    );
    return {
      question: typeof item.question === "string" ? item.question : "",
      choice: "",
      selected_options: selected,
      free_text: typeof item.free_text === "string" ? item.free_text : null,
      note: typeof item.note === "string" ? item.note : null,
    };
  }
  const choice = item.choice;
  if (typeof choice !== "string") {
    return null;
  }

  const question = item.question;
  const note = item.note;
  return {
    question: typeof question === "string" ? question : "",
    choice,
    note: typeof note === "string" ? note : null,
    firstChoice:
      typeof item.firstChoice === "string" ? item.firstChoice : undefined,
    firstChoiceDescription:
      typeof item.firstChoiceDescription === "string"
        ? item.firstChoiceDescription
        : undefined,
    secondChoice:
      typeof item.secondChoice === "string" ? item.secondChoice : undefined,
    secondChoiceDescription:
      typeof item.secondChoiceDescription === "string"
        ? item.secondChoiceDescription
        : undefined,
    thirdChoice:
      typeof item.thirdChoice === "string" ? item.thirdChoice : undefined,
    thirdChoiceDescription:
      typeof item.thirdChoiceDescription === "string"
        ? item.thirdChoiceDescription
        : undefined,
  };
}

function extractTextBlocks(value: unknown): string {
  if (typeof value === "string") {
    return value;
  }
  if (Array.isArray(value)) {
    return value
      .map((item) => extractTextBlocks(item))
      .filter(Boolean)
      .join("\n\n");
  }
  if (value && typeof value === "object") {
    const item = value as Record<string, unknown>;
    if (typeof item.text === "string") {
      return item.text;
    }
    if (item.content !== undefined) {
      return extractTextBlocks(item.content);
    }
  }
  return "";
}

function parseSearchResultText(value: string): SearchResult[] {
  const colonResults = value.split("\n\n").flatMap((block) => {
    const result: Partial<SearchResult> = {};

    for (const line of block.split("\n")) {
      const separatorIndex = line.indexOf(":");
      if (separatorIndex < 0) {
        continue;
      }

      const key = line.slice(0, separatorIndex).trim();
      const rawValue = line.slice(separatorIndex + 1).trim();
      if (!rawValue || rawValue === "None") {
        continue;
      }

      if (key === "URL") {
        result.url = rawValue;
      }
      if (key === "Title") {
        result.title = rawValue;
      }
      if (key === "Favicon") {
        result.favicon = rawValue;
      }
    }

    return result.url ? [result as SearchResult] : [];
  });

  return colonResults.length > 0 ? colonResults : parseReprSearchResultText(value);
}

function parseReprSearchResultText(value: string): SearchResult[] {
  return value.split(/(?=SearchResult\(|Result\()/).flatMap((block) => {
    const result: Partial<SearchResult> = {};
    const matches = block.matchAll(/\b(url|title|favicon)=['"]([^'"]+)['"]/gi);

    for (const match of matches) {
      const key = match[1]?.toLowerCase();
      const rawValue = match[2];
      if (!rawValue || rawValue === "None") {
        continue;
      }
      if (key === "url") {
        result.url = rawValue;
      }
      if (key === "title") {
        result.title = rawValue;
      }
      if (key === "favicon") {
        result.favicon = rawValue;
      }
    }

    return result.url ? [result as SearchResult] : [];
  });
}

function parseMaybeJson(value: unknown): unknown {
  if (typeof value !== "string") {
    return value;
  }

  try {
    return JSON.parse(value);
  } catch {
    return value;
  }
}

function formatUnknown(value: unknown): string {
  if (typeof value === "string") {
    return value;
  }
  if (value == null) {
    return "";
  }
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

function formatUrl(value: string): string {
  try {
    const url = new URL(value);
    return `${url.hostname}${url.pathname === "/" ? "" : url.pathname}`;
  } catch {
    return value;
  }
}

function safeWebUrl(value?: string): string {
  if (!value) {
    return "";
  }
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:" ? value : "";
  } catch {
    return "";
  }
}

function truncate(value: string, limit: number): string {
  return value.length > limit ? `${value.slice(0, limit - 1)}...` : value;
}
