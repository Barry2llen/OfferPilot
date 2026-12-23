// @vitest-environment jsdom
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import ChatInput, { type ChatComposerPayload } from "./chat-input";
import { ToastProvider } from "@/app/components/ui/toast";
import { buildStreamBody } from "@/app/lib/chat/adapter";
import i18n from "@/app/lib/i18n";

afterEach(cleanup);

function paste(text: string) {
  return fireEvent.paste(screen.getByRole("textbox"), {
    clipboardData: { getData: (format: string) => format === "text/plain" ? text : "" },
  });
}

it("keeps unsent pastes in their own chat and preserves the ordinary draft and uploads when switching history", async () => {
  await i18n.changeLanguage("en-US");
  const onSend = vi.fn<(payload: ChatComposerPayload, accepted: () => void) => void>();
  const view = (threadId: string) => (
    <ToastProvider>
      <ChatInput threadId={threadId} onSend={onSend} onStop={vi.fn()} isStreaming={false} disabled={false} />
    </ToastProvider>
  );
  const { rerender } = render(view("a"));
  const first = "first".repeat(2_000);
  const second = "second".repeat(2_000);
  const manual = new File(["manual"], "manual.txt");
  const textbox = screen.getByRole<HTMLTextAreaElement>("textbox");
  const send = screen.getByRole("button", { name: "Send" });
  fireEvent.change(textbox, { target: { value: "draft" } });
  paste(first);
  fireEvent.drop(window, { dataTransfer: { files: [manual] } });
  fireEvent.click(send);
  // No acceptance callback: the failed submission must be retryable in A only.
  rerender(view("b"));
  expect(screen.queryByText("Pasted text 1.txt")).toBeNull();
  expect(textbox.value).toBe("draft");
  expect(screen.getByText("manual.txt")).toBeTruthy();
  paste(second);
  fireEvent.click(send);
  const [payload, acceptB] = onSend.mock.calls[1];
  expect(payload.pastedFileIndices).toEqual([1]);
  expect(await Promise.all(payload.localFiles.map((file) => file.text()))).toEqual(["manual", second]);
  rerender(view("a"));
  act(() => acceptB());
  fireEvent.click(send);
  const [retry] = onSend.mock.calls[2];
  expect(retry.pastedFileIndices).toEqual([0]);
  expect(await retry.localFiles[0].text()).toBe(first);
  expect(screen.queryByText("Pasted text 2.txt")).toBeNull();
});

it("binds later pastes to the newly assigned thread but clears an unassigned paste on explicit reset", async () => {
  await i18n.changeLanguage("en-US");
  const onSend = vi.fn();
  const view = (threadId: string | null, assignedThreadId?: string, resetSignal = 0) => (
    <ToastProvider>
      <ChatInput threadId={threadId} assignedThreadId={assignedThreadId} resetSignal={resetSignal}
        onSend={onSend} onStop={vi.fn()} isStreaming={false} disabled={false} />
    </ToastProvider>
  );
  const { rerender } = render(view(null));
  paste("x".repeat(8_001));
  fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
  paste("y".repeat(8_001));
  act(() => onSend.mock.calls[0][1]());
  rerender(view("a", "a"));
  expect(screen.queryByText("Pasted text 1.txt")).toBeNull();
  expect(screen.getByText("Pasted text 2.txt")).toBeTruthy();
  rerender(view(null, "a", 1));
  expect(screen.queryByText("Pasted text 2.txt")).toBeNull();
  paste("z".repeat(8_001));
  rerender(view(null, "a", 2));
  expect(screen.queryByText("Pasted text 3.txt")).toBeNull();
  rerender(view("a", "a", 2));
  expect(screen.getByText("Pasted text 2.txt")).toBeTruthy();
});

it("blocks file drops through an open dialog and releases pending image URLs on removal and unmount", async () => {
  await i18n.changeLanguage("en-US");
  const revoke = vi.fn();
  vi.stubGlobal("URL", class extends URL {
    static createObjectURL = vi.fn().mockReturnValueOnce("blob:one").mockReturnValueOnce("blob:two");
    static revokeObjectURL = revoke;
  });
  try {
    const { unmount, rerender } = render(<>
      <ToastProvider><ChatInput onSend={vi.fn()} onStop={vi.fn()} isStreaming={false} disabled={false} /></ToastProvider>
      <dialog open><p>Preview</p></dialog>
    </>);
    const target = screen.getByText("Preview");
    const dataTransfer = { types: ["Files"], files: [new File(["image"], "image.png")] };
    expect(fireEvent.dragOver(target, { dataTransfer })).toBe(false);
    expect(screen.queryByText(i18n.t("attachments.drop"))).toBeNull();
    expect(fireEvent.drop(target, { dataTransfer })).toBe(false);
    expect(screen.queryByText("image.png")).toBeNull();
    rerender(<ToastProvider><ChatInput onSend={vi.fn()} onStop={vi.fn()} isStreaming={false} disabled={false} /></ToastProvider>);
    fireEvent.drop(window, { dataTransfer });
    fireEvent.click(screen.getByRole("button", { name: "Remove image.png" }));
    expect(revoke.mock.calls).toEqual([["blob:one"]]);
    fireEvent.drop(window, { dataTransfer });
    unmount();
    expect(revoke.mock.calls).toEqual([["blob:one"], ["blob:two"]]);
  } finally {
    vi.unstubAllGlobals();
  }
});

it("intercepts only an individual paste above 2,000 estimated tokens and preserves mixed file order", async () => {
  await i18n.changeLanguage("en-US");
  const onSend = vi.fn<(payload: ChatComposerPayload) => void>();
  const { container } = render(<ToastProvider><ChatInput onSend={onSend} onStop={vi.fn()} isStreaming={false} disabled={false} /></ToastProvider>);
  const draft = "  keep my draft  ";
  const textbox = screen.getByRole<HTMLTextAreaElement>("textbox");
  fireEvent.change(textbox, { target: { value: draft } });
  expect(paste("a".repeat(7_999))).toBe(true);
  expect(paste("a".repeat(8_000))).toBe(true);
  expect(paste("🙂".repeat(2_000))).toBe(true);

  const selected = new File(["manual"], "Pasted text 1.txt", { type: "text/plain" });
  const dropped = new File(["dropped"], "log.txt");
  const first = "a".repeat(8_001);
  const second = "  <code>\r\n" + "行".repeat(2_001) + "\n\t ";
  fireEvent.change(container.querySelector('input[type="file"]')!, { target: { files: [selected] } });
  expect(paste(first)).toBe(false);
  fireEvent.drop(window, { dataTransfer: { files: [dropped] } });
  expect(paste(second)).toBe(false);
  expect(textbox.value).toBe(draft);
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  const payload = onSend.mock.calls[0][0];
  const body = buildStreamBody(1, payload.prompt, null, undefined, { ...payload, fileIds: ["library"] }) as FormData;
  expect(JSON.parse(String(body.get("command"))).prompt).toBe(draft);
  expect(body.getAll("file_ids")).toEqual(["library"]);
  expect(body.getAll("pasted_file_indices")).toEqual(["1", "3"]);
  expect(await Promise.all((body.getAll("files") as File[]).map((file) => file.text()))).toEqual([
    "manual", first, "dropped", second,
  ]);
});

it.each(["en-US", "zh-CN"])("previews, removes and sends a paste on its own in %s", async (locale) => {
  await i18n.changeLanguage(locale);
  const onSend = vi.fn();
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", {
    configurable: true,
    value(this: HTMLDialogElement) { this.open = true; },
  });
  try {
    render(<ToastProvider><ChatInput onSend={onSend} onStop={vi.fn()} isStreaming={false} disabled={false} /></ToastProvider>);
    const filename = i18n.t("attachments.pasteName", { index: "1" });
    const text = "<b>literal markup</b>\r\n" + "行".repeat(2_001) + "\n ";
    paste(text);
    fireEvent.click(screen.getByRole("button", { name: i18n.t("attachments.preview", { filename }) }));
    const dialog = screen.getByRole("dialog");
    await waitFor(() => expect(dialog.querySelector("pre")?.textContent).toBe(text));
    expect(dialog.querySelector("b")).toBeNull();
    fireEvent(dialog, new Event("close"));
    fireEvent.click(screen.getByRole("button", { name: i18n.t("attachments.remove", { filename }) }));
    const send = screen.getByRole<HTMLButtonElement>("button", { name: i18n.t("chatRuns.send") });
    expect(send.disabled).toBe(true);
    paste(text);
    fireEvent.click(send);
    expect(onSend.mock.calls[0][0]).toMatchObject({ prompt: "", pastedFileIndices: [0] });
    expect(await onSend.mock.calls[0][0].localFiles[0].text()).toBe(text);
    act(() => onSend.mock.calls[0][1]());
    expect(send.disabled).toBe(true);
  } finally {
    Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
  }
});

it("retains failed paste text for retry in its original position without allowing a partial send", async () => {
  await i18n.changeLanguage("en-US");
  const onSend = vi.fn();
  render(<ToastProvider><ChatInput onSend={onSend} onStop={vi.fn()} isStreaming={false} disabled={false} /></ToastProvider>);
  const first = "one\n".repeat(2_001);
  const second = "two\n".repeat(2_001);
  vi.stubGlobal("File", class { constructor() { throw new Error("allocation failure"); } });
  try {
    paste(first);
  } finally {
    vi.unstubAllGlobals();
  }
  paste(second);
  fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
  expect(onSend).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Retry creating Pasted text 1.txt" }));
  fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
  const files: File[] = onSend.mock.calls[0][0].localFiles;
  expect(await Promise.all(files.map((file) => file.text()))).toEqual([first, second]);
});

it("accepts dropped media and selected files, rejects oversize media and sends without text", async () => {
  await i18n.changeLanguage("en-US");
  const onSend = vi.fn();
  const { container } = render(<ToastProvider><ChatInput onSend={onSend} onStop={() => {}} isStreaming={false} disabled={false} /></ToastProvider>);
  const input = container.querySelector('input[type="file"]')!;
  const video = new File(["video"], "clip.MOV");
  const audio = new File(["audio"], "voice.ogg");
  const large = new File(["large"], "big.mp4");
  Object.defineProperty(large, "size", { value: 512 * 1024 ** 2 + 1 });
  fireEvent.drop(window, { dataTransfer: { files: [video, large] } });
  fireEvent.change(input, { target: { files: [audio] } });
  expect(screen.getByText(/big.mp4 exceeds/)).toBeTruthy();
  fireEvent.keyDown(screen.getByRole("textbox"), { key: "Enter" });
  expect(onSend.mock.calls[0][0].localFiles).toEqual([video, audio]);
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
