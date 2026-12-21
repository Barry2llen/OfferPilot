import { describe, expect, it } from "vitest";
import { shouldWarnForSmallerContextWindow, threadImageWarningKey } from "./model-context-warning";

describe("threadImageWarningKey", () => {
  const metadata = {
    image_input: true, audio_input: null, video_input: null, prices: {}, sources: {},
    reasoning: null, tool_call: null,
  };

  it("only reports unsupported input when the metadata rules it out", () => {
    for (const enabled of [true, false]) {
      const selected = { supports_image_input: enabled, metadata: { ...metadata, image_input: false } };
      expect(threadImageWarningKey(true, selected)).toBe("chat.threadImageUnsupported");
      expect(threadImageWarningKey(false, selected)).toBeNull();
    }
    expect(threadImageWarningKey(true, undefined)).toBeNull();
  });

  it("distinguishes disabled sending from unknown or supported image input", () => {
    for (const features of [metadata, { ...metadata, image_input: null }, undefined]) {
      const selected = { supports_image_input: false, metadata: features };
      expect(threadImageWarningKey(true, selected)).toBe("chat.threadImageSendingDisabled");
      expect(threadImageWarningKey(false, selected)).toBeNull();
      expect(threadImageWarningKey(true, { ...selected, supports_image_input: true })).toBeNull();
    }
  });
});

function model(context_window_tokens: number) {
  return { context_window_tokens };
}

describe("shouldWarnForSmallerContextWindow", () => {
  it("warns only when an existing thread switches to a smaller window", () => {
    expect(
      shouldWarnForSmallerContextWindow(true, model(128_000), model(32_000)),
    ).toBe(true);
  });

  it("does not warn without an existing thread or when the window is not smaller", () => {
    expect(
      shouldWarnForSmallerContextWindow(false, model(128_000), model(32_000)),
    ).toBe(false);
    expect(
      shouldWarnForSmallerContextWindow(true, model(32_000), model(128_000)),
    ).toBe(false);
    expect(
      shouldWarnForSmallerContextWindow(true, model(32_000), model(32_000)),
    ).toBe(false);
  });

  it("uses the input budget when the compatibility windows are identical", () => {
    const current = { ...model(128_000), capacity: { available_input_tokens: 110_000 } };
    const smaller = { ...model(128_000), capacity: { available_input_tokens: 31_000 } };
    const invalid = { ...model(32_000), capacity: { available_input_tokens: null } };
    expect(shouldWarnForSmallerContextWindow(true, current, smaller)).toBe(true);
    expect(shouldWarnForSmallerContextWindow(true, current, invalid)).toBe(false);
  });
});
