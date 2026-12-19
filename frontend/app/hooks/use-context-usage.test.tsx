// @vitest-environment jsdom
import { act, cleanup, renderHook, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ToastProvider } from "@/app/components/ui/toast";
import { aiChatApi } from "@/app/lib/api/ai";
import type { ChatContextResult, ModelSelectionResponse } from "@/app/lib/api/types";
import "@/app/lib/i18n";
import { useContextUsage } from "./use-context-usage";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("keeps compaction pending for its thread across model and thread changes", async () => {
  const context: ChatContextResult = {
    thread_id: "one",
    changed: true,
    revision: 1,
    available_input_tokens: 10000,
    trigger_input_tokens: 8500,
    before_tokens: 8000,
    after_tokens: 2000,
  };
  const estimate = vi.spyOn(aiChatApi, "estimateContext")
    .mockImplementation(async (threadId) => ({ ...context, thread_id: threadId }));
  const write = Promise.withResolvers<ChatContextResult>();
  const compact = vi.fn<typeof aiChatApi.compact>().mockReturnValue(write.promise);
  const firstModel = { id: 1, capacity: { trigger_input_tokens: 8500 } } as ModelSelectionResponse;
  const secondModel = { ...firstModel, id: 2 };
  const { result, rerender } = renderHook(
    ({ threadId, model }) => useContextUsage(threadId, model, undefined, false, 2, compact),
    { initialProps: { threadId: "one", model: firstModel }, wrapper: ToastProvider },
  );

  await waitFor(() => expect(result.current.usage?.status).toBe("ready"));
  act(() => { result.current.compact(false); });
  expect(result.current.running).toBe(true);

  rerender({ threadId: "one", model: secondModel });
  expect(result.current.running).toBe(true);
  rerender({ threadId: "two", model: secondModel });
  await waitFor(() => expect(result.current.usage?.result?.thread_id).toBe("two"));
  expect(result.current.running).toBe(false);
  rerender({ threadId: "one", model: secondModel });
  expect(result.current.running).toBe(true);
  expect(estimate).toHaveBeenCalledTimes(2);

  await act(async () => write.resolve(context));
  expect(result.current.running).toBe(false);
  expect(estimate).toHaveBeenLastCalledWith("one", { selection_id: 2 }, expect.any(AbortSignal));
});
