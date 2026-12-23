// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ToastProvider } from "@/app/components/ui/toast";
import { useContextUsage } from "@/app/hooks/use-context-usage";
import { aiChatApi } from "@/app/lib/api/ai";
import { ApiError } from "@/app/lib/api/client";
import type { ChatContextResult, ModelSelectionResponse } from "@/app/lib/api/types";
import i18n from "@/app/lib/i18n";
import ContextUsage from "./context-usage";

const result: ChatContextResult = {
  thread_id: "one", changed: true, revision: 1, available_input_tokens: 10000,
  trigger_input_tokens: 9000, before_tokens: 8000, after_tokens: 2000,
};
const model = { id: 1, capacity: { trigger_input_tokens: 9000 } } as ModelSelectionResponse;

function Indicator({ thread = "one", busy = false }) {
  const context = useContextUsage(thread, model, undefined, busy, 2, aiChatApi.compact);
  return <ContextUsage {...context} key={thread} automatic="idle" budget={10000} trigger={9000} />;
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.useRealTimers();
});

it("shows only a ring until hover or focus and restores focus with Escape", async () => {
  await i18n.changeLanguage("en-US");
  vi.spyOn(aiChatApi, "estimateContext").mockResolvedValue(result);
  render(<ToastProvider><Indicator /></ToastProvider>);
  const ring = await screen.findByRole("button", { name: "Context usage 20%" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(ring.textContent).toBe("");
  fireEvent.pointerEnter(ring, { pointerType: "mouse" });
  expect(screen.getByRole("dialog").textContent).toContain("Auto-compact at 9,000 tokens");
  for (const value of ["20%", "2,000", "10,000", "9,000"]) {
    expect(screen.getByText(value).classList).toContain("font-mono");
  }
  const action = screen.getByRole("button", { name: "Compact now" });
  act(() => action.focus());
  fireEvent.keyDown(document, { key: "Escape" });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(ring);
});

it("keeps an error retryable and displays measured savings without double submission", async () => {
  await i18n.changeLanguage("zh-CN");
  vi.spyOn(aiChatApi, "estimateContext").mockResolvedValue({ ...result, after_tokens: 8000 });
  const pending = Promise.withResolvers<ChatContextResult>();
  const compact = vi.spyOn(aiChatApi, "compact").mockRejectedValueOnce(new ApiError(503, "请重试"))
    .mockReturnValueOnce(pending.promise);
  render(<ToastProvider><Indicator /></ToastProvider>);
  const ring = await screen.findByRole("button", { name: "上下文占用 80%" });
  fireEvent.click(ring);
  const action = screen.getByRole("button", { name: "立即压缩" });
  fireEvent.click(action);
  expect(await screen.findByText("请重试")).toBeTruthy();
  fireEvent.click(action);
  fireEvent.click(action);
  expect(action.getAttribute("aria-busy")).toBe("true");
  expect(compact).toHaveBeenCalledTimes(2);
  await act(async () => pending.resolve(result));
  expect(screen.getByRole("status").textContent).toBe("8,000 → 2,000 Token，释放 75%");
  fireEvent.pointerDown(document.body);
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("keeps late compaction and stale estimates out of the new conversation", async () => {
  await i18n.changeLanguage("en-US");
  const pending = Promise.withResolvers<ChatContextResult>();
  vi.spyOn(aiChatApi, "estimateContext").mockResolvedValueOnce({ ...result, after_tokens: 8000 })
    .mockResolvedValue({ ...result, thread_id: "two", after_tokens: 7000 });
  vi.spyOn(aiChatApi, "compact").mockReturnValue(pending.promise);
  const { rerender } = render(<ToastProvider><Indicator /></ToastProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "Context usage 80%" }));
  fireEvent.click(screen.getByRole("button", { name: "Compact now" }));
  rerender(<ToastProvider><Indicator thread="two" /></ToastProvider>);
  await act(async () => pending.resolve(result));
  await waitFor(() => expect(screen.getByRole("button", { name: "Context usage 70%" })).toBeTruthy());
  expect(screen.queryByRole("dialog")).toBeNull();
});
