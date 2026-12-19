import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useToast } from "@/app/components/ui/toast";
import { aiChatApi } from "@/app/lib/api/ai";
import { formatLocaleNumber, getCurrentLocale } from "@/app/lib/i18n";
import { ApiError } from "@/app/lib/api/client";
import type { ChatContextRequest, ChatContextResult, ModelSelectionResponse } from "@/app/lib/api/types";

interface Usage {
  key: string;
  result?: ChatContextResult;
  status: "ready" | "running" | "done" | "failed" | "unavailable";
  error?: string;
  feedback?: string;
}

export function useContextUsage(
  threadId: string | null,
  model: ModelSelectionResponse | undefined,
  thinking: ChatContextRequest["thinking_override"],
  busy: boolean,
  messageCount: number,
  compactContext: typeof aiChatApi.compact,
) {
  const { t } = useTranslation();
  const { addToast } = useToast();
  const [usage, setUsage] = useState<Usage>();
  const [compactingThreads, setCompactingThreads] = useState<string[]>([]);
  const sequence = useRef(0);
  const pending = useRef(new Map<string, Promise<ChatContextResult>>());
  const enabled = Boolean(model?.capacity?.trigger_input_tokens);
  const selectionId = model?.id;
  const key = JSON.stringify([threadId, selectionId, thinking, messageCount]);

  useEffect(() => {
    const generation = ++sequence.current;
    if (!threadId || !enabled || !selectionId || busy || !messageCount) return;
    const controller = new AbortController();
    const load = async () => {
      // Reopening a conversation must wait for its in-flight write before recounting.
      const write = pending.current.get(threadId);
      if (write) await write.catch(() => undefined);
      if (controller.signal.aborted || generation !== sequence.current) return;
      const result = await aiChatApi.estimateContext(threadId, {
        selection_id: selectionId, thinking_override: thinking,
      }, controller.signal);
      if (!controller.signal.aborted && generation === sequence.current && result.thread_id === threadId) {
        setUsage({ key, result, status: "ready" });
      }
    };
    void load().catch(() => {
      if (!controller.signal.aborted && generation === sequence.current) setUsage({ key, status: "unavailable" });
    });
    return () => {
      controller.abort();
    };
  }, [busy, enabled, key, messageCount, selectionId, thinking, threadId]);

  const current = usage?.key === key ? usage : undefined;
  const compact = (command = true) => {
    if (!threadId || !messageCount) {
      addToast(t("chat.compactEmpty"));
      return true;
    }
    if (!selectionId || !enabled || busy || pending.current.has(threadId)) {
      addToast(t(enabled ? "chat.contextBusy" : "chat.contextDisabled"), "error");
      return false;
    }
    const generation = ++sequence.current;
    const write = compactContext(threadId, { selection_id: selectionId, thinking_override: thinking });
    pending.current.set(threadId, write);
    setCompactingThreads((threads) => [...threads, threadId]);
    setUsage({ key, result: current?.result, status: "running" });
    void write
      .then((result) => {
        if (generation === sequence.current && result.thread_id === threadId) {
          const feedback = result.changed
            ? t("chat.compactResult", {
                before: formatLocaleNumber(result.before_tokens),
                after: formatLocaleNumber(result.after_tokens),
                percent: new Intl.NumberFormat(getCurrentLocale(), {
                  style: "percent", maximumFractionDigits: 1,
                }).format(1 - result.after_tokens / Math.max(1, result.before_tokens)),
              })
            : t("chat.compactUnchanged");
          setUsage({ key, result, status: "done", feedback });
          if (command) addToast(feedback, result.changed ? "success" : "info");
        }
      })
      .catch((error: unknown) => {
        if (generation === sequence.current) {
          const detail = error instanceof ApiError ? error.message : t("chat.contextCompactionFailed");
          setUsage({ key, result: current?.result, status: "failed", error: detail });
          if (command) addToast(detail, "error");
        }
      })
      .finally(() => {
        pending.current.delete(threadId);
        setCompactingThreads((threads) => threads.filter((thread) => thread !== threadId));
      });
    return true;
  };
  return {
    visible: enabled,
    empty: !threadId || !messageCount,
    usage: current,
    running: threadId !== null && compactingThreads.includes(threadId),
    busy,
    compact,
  };
}
