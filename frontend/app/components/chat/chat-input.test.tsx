// @vitest-environment jsdom
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import ChatInput from "./chat-input";
import { ToastProvider } from "@/app/components/ui/toast";
import i18n from "@/app/lib/i18n";

afterEach(cleanup);

it.each(["en-US", "zh-CN"])("shows image delivery and context notices together once in %s", async (locale) => {
  await i18n.changeLanguage(locale);
  const image = i18n.t("chat.threadImageSendingDisabled");
  const capacity = i18n.t("chat.modelContextWindowWarning");
  render(
    <ToastProvider>
      <ChatInput onSend={vi.fn()} onStop={vi.fn()} isStreaming={false} disabled={false}
        noticeMessage={image} warningMessage={capacity} />
    </ToastProvider>,
  );
  const status = screen.getByText(image).closest('[role="status"]');
  expect(status).toBeTruthy();
  expect(screen.getByText(capacity).closest('[role="status"]')).toBe(status);
});

it.each(["en-US", "zh-CN"])("announces a model capacity warning without a context indicator in %s", async (locale) => {
  await i18n.changeLanguage(locale);
  const warning = i18n.t("chat.modelContextWindowWarning");
  const composer = (warningMessage?: string) => (
    <ToastProvider>
      <ChatInput
        onSend={() => {}}
        onStop={() => {}}
        isStreaming={false}
        disabled={false}
        warningMessage={warningMessage}
      />
    </ToastProvider>
  );
  const { rerender } = render(composer());
  rerender(composer(warning));
  expect(screen.getByText(warning).closest('[role="status"]')).toBeTruthy();
});

it("keeps the new draft editable and preserves it after the previous submission is accepted", async () => {
  await i18n.changeLanguage("en-US");
  let accept = () => {};
  const onSend = vi.fn((_payload, accepted: () => void) => {
    accept = accepted;
  });
  const { rerender } = render(
    <ToastProvider>
      <ChatInput
        onSend={onSend}
        onStop={() => {}}
        isStreaming={false}
        disabled={false}
      />
    </ToastProvider>,
  );
  const input = screen.getByRole("textbox");
  const placeholder = input.getAttribute("placeholder");
  const original = "  First line\n  `a & b`\n ";
  fireEvent.change(input, { target: { value: original } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(onSend.mock.calls[0]?.[0]).toMatchObject({ prompt: original });
  rerender(
    <ToastProvider>
      <ChatInput
        onSend={onSend}
        onStop={() => {}}
        isStreaming={false}
        disabled={false}
        submitting
      />
    </ToastProvider>,
  );
  expect(input.getAttribute("placeholder")).toBe(placeholder);
  expect((input as HTMLTextAreaElement).disabled).toBe(false);
  fireEvent.change(input, { target: { value: "next draft" } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(onSend).toHaveBeenCalledTimes(1);
  act(() => accept());
  expect((input as HTMLTextAreaElement).value).toBe("next draft");
});

it("removes only sent attachments when a new attachment is added before acceptance", async () => {
  await i18n.changeLanguage("en-US");
  let accept = () => {};
  const onSend = vi.fn((_payload, accepted: () => void) => {
    accept = accepted;
  });
  const { container } = render(
    <ToastProvider>
      <ChatInput
        onSend={onSend}
        onStop={() => {}}
        isStreaming={false}
        disabled={false}
      />
    </ToastProvider>,
  );
  const fileInput = container.querySelector('input[type="file"]')!;
  fireEvent.change(fileInput, {
    target: {
      files: [new File(["first"], "first.txt", { type: "text/plain" })],
    },
  });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  fireEvent.change(fileInput, {
    target: { files: [new File(["next"], "next.txt", { type: "text/plain" })] },
  });
  act(() => accept());
  expect(screen.queryByText("first.txt")).toBeNull();
  expect(screen.getByText("next.txt")).toBeTruthy();
});

it("keeps a wrapping draft visible after its last attachment is removed", async () => {
  await i18n.changeLanguage("en-US");
  const { container } = render(
    <ToastProvider><ChatInput onSend={() => {}} onStop={() => {}} isStreaming={false} disabled={false} /></ToastProvider>,
  );
  const input = screen.getByRole("textbox") as HTMLTextAreaElement;
  const composer = input.closest(".composer-surface")!;
  // JSDOM has no layout; the draft fits with attachments but wraps in the narrower single-row layout.
  Object.defineProperty(input, "scrollHeight", {
    configurable: true,
    get: () => composer.classList.contains("is-multiline") ? 40 : 62,
  });
  fireEvent.change(container.querySelector('input[type="file"]')!, {
    target: { files: [new File(["notes"], "notes.txt", { type: "text/plain" })] },
  });
  fireEvent.change(input, { target: { value: "A draft that wraps only in the narrower layout" } });
  fireEvent.click(screen.getByRole("button", { name: "Remove notes.txt" }));

  expect(input.value).toBe("A draft that wraps only in the narrower layout");
  expect(composer.classList.contains("is-multiline")).toBe(true);
  expect(input.style.height).toBe("62px");
});

it("remeasures the draft when the input width changes", async () => {
  await i18n.changeLanguage("en-US");
  let notifyResize: ResizeObserverCallback | undefined;
  class Observer {
    constructor(callback: ResizeObserverCallback) { notifyResize = callback; }
    observe() {}
    disconnect() {}
  }
  vi.stubGlobal("ResizeObserver", Observer);
  try {
    render(<ToastProvider><ChatInput onSend={() => {}} onStop={() => {}} isStreaming={false} disabled={false} /></ToastProvider>);
    const input = screen.getByRole("textbox") as HTMLTextAreaElement;
    let height = 40;
    Object.defineProperty(input, "scrollHeight", { configurable: true, get: () => height });
    fireEvent.change(input, { target: { value: "A draft" } });
    expect(input.closest(".composer-surface")?.classList.contains("is-multiline")).toBe(false);

    height = 62;
    act(() => notifyResize?.([{ contentRect: { width: 320 } } as ResizeObserverEntry], {} as ResizeObserver));
    expect(input.closest(".composer-surface")?.classList.contains("is-multiline")).toBe(true);
    expect(input.style.height).toBe("62px");
    expect(input.value).toBe("A draft");
  } finally {
    cleanup();
    vi.unstubAllGlobals();
  }
});


it("does not send while an IME composition is being confirmed", async () => {
  await i18n.changeLanguage("en-US");
  const onSend = vi.fn();
  render(<ToastProvider><ChatInput onSend={onSend} onStop={() => {}} isStreaming={false} disabled={false} /></ToastProvider>);
  const input = screen.getByRole("textbox");
  fireEvent.change(input, { target: { value: "优化项目经历" } });
  fireEvent.keyDown(input, { key: "Enter", isComposing: true });
  fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
  expect(onSend).not.toHaveBeenCalled();
  fireEvent.keyDown(input, { key: "Enter" });
  expect(onSend).toHaveBeenCalledTimes(1);
});

it.each([
  { device: "a phone in portrait", narrow: true, touch: true, electron: false, sends: false },
  { device: "a phone in landscape", narrow: false, touch: true, electron: false, sends: false },
  { device: "a narrow desktop browser", narrow: true, touch: false, electron: false, sends: true },
  { device: "a narrow Electron window on a touchscreen", narrow: true, touch: true, electron: true, sends: true },
])("uses the expected Enter shortcut on $device", async ({ narrow, touch, electron, sends }) => {
  await i18n.changeLanguage("en-US");
  const originalMatchMedia = window.matchMedia;
  const originalRuntime = window.offerPilotRuntime;
  window.offerPilotRuntime = electron ? { platform: "win32" } : undefined;
  window.matchMedia = vi.fn().mockImplementation((query: string) => ({
    matches: (narrow && query === "(max-width: 767px)") || (touch && query === "(pointer: coarse) and (hover: none)"),
    media: query,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  }));
  try {
    const onSend = vi.fn();
    render(<ToastProvider><ChatInput onSend={onSend} onStop={() => {}} isStreaming={false} disabled={false} /></ToastProvider>);
    const input = screen.getByRole("textbox");
    fireEvent.change(input, { target: { value: "next step" } });
    expect(fireEvent.keyDown(input, { key: "Enter", shiftKey: true })).toBe(true);
    expect(fireEvent.keyDown(input, { key: "Enter" })).toBe(!sends);
    expect(onSend).toHaveBeenCalledTimes(sends ? 1 : 0);
    if (!sends) fireEvent.keyDown(input, { key: "Enter", ctrlKey: true });
    expect(onSend).toHaveBeenCalledTimes(1);
  } finally {
    cleanup();
    window.matchMedia = originalMatchMedia;
    window.offerPilotRuntime = originalRuntime;
  }
});

it("renders trailing controls inside the composer and offers stop and enqueue while streaming", async () => {
  await i18n.changeLanguage("en-US");
  const onStop = vi.fn();
  render(
    <ToastProvider>
      <ChatInput
        onSend={() => {}}
        onStop={onStop}
        isStreaming
        disabled={false}
        trailing={<button type="button">Thinking picker</button>}
      />
    </ToastProvider>,
  );
  expect(screen.getByRole("button", { name: "Thinking picker" })).toBeTruthy();
  expect(screen.getByRole("button", { name: i18n.t("chatRuns.enqueue") })).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: i18n.t("chatRuns.stopCurrent") }));
  expect(onStop).toHaveBeenCalledTimes(1);
});

it("clears the draft and attachments and focuses the input when the reset signal changes", async () => {
  await i18n.changeLanguage("en-US");
  const view = (resetSignal: number) => (
    <ToastProvider>
      <ChatInput onSend={() => {}} onStop={() => {}} isStreaming={false} disabled={false} resetSignal={resetSignal} />
    </ToastProvider>
  );
  const { container, rerender } = render(view(0));
  const input = screen.getByRole("textbox") as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: "unsent draft" } });
  fireEvent.change(container.querySelector('input[type="file"]')!, {
    target: { files: [new File(["notes"], "notes.txt", { type: "text/plain" })] },
  });
  expect(screen.getByText("notes.txt")).toBeTruthy();

  rerender(view(0));
  expect(input.value).toBe("unsent draft");

  rerender(view(1));
  expect(input.value).toBe("");
  expect(screen.queryByText("notes.txt")).toBeNull();
  expect(document.activeElement).toBe(input);
});

it("intercepts only /compact, retaining pending files and longer prompts", async () => {
  await i18n.changeLanguage("en-US");
  const onCompact = vi.fn(() => true);
  const onSend = vi.fn();
  const { container } = render(
    <ToastProvider><ChatInput onCompact={onCompact} onSend={onSend} onStop={() => {}} isStreaming={false} disabled={false} /></ToastProvider>,
  );
  const file = new File(["content"], "pending.txt", { type: "text/plain" });
  fireEvent.change(container.querySelector('input[type="file"]')!, { target: { files: [file] } });
  const input = screen.getByRole("textbox") as HTMLTextAreaElement;
  fireEvent.change(input, { target: { value: " /compact  " } });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(onCompact).toHaveBeenCalledTimes(1);
  expect(onSend).not.toHaveBeenCalled();
  expect(input.value).toBe("");
  expect(screen.getByText("pending.txt")).toBeTruthy();
  fireEvent.change(input, { target: { value: "/compact please explain" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(onSend.mock.calls[0][0]).toMatchObject({ prompt: "/compact please explain", localFiles: [file] });
});
