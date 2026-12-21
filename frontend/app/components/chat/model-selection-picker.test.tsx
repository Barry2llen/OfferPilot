// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import FormDrawer from "@/app/components/ui/form-drawer";
import type { ModelSelectionResponse } from "@/app/lib/api/types";
import i18n from "@/app/lib/i18n";
import ModelSelectionPicker from "./model-selection-picker";

const model: ModelSelectionResponse = {
  id: 1, provider: { provider: "OpenAI", name: "Example", base_url: null, has_api_key: true },
  model_name: "model", supports_image_input: false, context_window_tokens: 128000,
};

beforeAll(() => {
  Object.defineProperties(HTMLDialogElement.prototype, {
    showModal: { configurable: true, value(this: HTMLDialogElement) { this.open = true; } },
    close: { configurable: true, value(this: HTMLDialogElement) { this.open = false; } },
  });
});
afterEach(cleanup);
afterAll(() => {
  Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
  Reflect.deleteProperty(HTMLDialogElement.prototype, "close");
});

describe.each(["en-US", "zh-CN"])("model picker Escape in %s", (locale) => {
  beforeEach(async () => { await i18n.changeLanguage(locale); });

  it("reports image capability independently of the sending preference", () => {
    const metadata = {
      image_input: true, audio_input: null, video_input: null, prices: {}, sources: {},
      reasoning: null, tool_call: null,
    };
    const choices = [
      { ...model, model_name: "enabled-model", supports_image_input: false, metadata },
      { ...model, id: 2, model_name: "unsupported-model", supports_image_input: true, metadata: { ...metadata, image_input: false } },
      { ...model, id: 3, model_name: "unknown-model", supports_image_input: true, metadata: { ...metadata, image_input: null } },
      { ...model, id: 4, model_name: "legacy-model", supports_image_input: true },
    ];
    render(<ModelSelectionPicker models={choices} value={1} loading={false} onChange={vi.fn()} />);
    fireEvent.click(screen.getByRole("button", { name: i18n.t("chat.chooseModel") }));
    const list = within(screen.getByRole("dialog", { name: i18n.t("chat.chooseModel") }));
    const option = (name: string) => within(list.getByText(name).closest("button")!);
    expect(option("enabled-model").getByText(i18n.t("chat.imageInput"))).toBeTruthy();
    expect(option("unsupported-model").getByText(i18n.t("chat.imageInputUnsupported"))).toBeTruthy();
    expect(option("unknown-model").getByText(i18n.t("chat.imageInputUnknown"))).toBeTruthy();
    expect(option("legacy-model").getByText(i18n.t("chat.imageInputUnknown"))).toBeTruthy();
  });

  it("shows the display name and finds a selection by its label or original ID", () => {
    const onChange = vi.fn();
    const named = { ...model, display_name: "My writer", model_name: "Team/GPT:Free" };
    render(<ModelSelectionPicker compact models={[named]} loading={false} value={model.id} onChange={onChange} />);
    const trigger = screen.getByRole("button", { name: i18n.t("chat.chooseModel") });
    expect(trigger.textContent).toBe("My writer");
    fireEvent.click(trigger);
    const input = screen.getByRole("textbox", { name: i18n.t("chat.searchModels") });
    for (const value of ["WRITER", "team/gpt"]) {
      fireEvent.change(input, { target: { value } });
      expect(screen.getByRole("button", { name: /My writer.*Team\/GPT:Free/ })).toBeTruthy();
    }
    fireEvent.click(screen.getByRole("button", { name: /My writer.*Team\/GPT:Free/ }));
    expect(onChange).toHaveBeenCalledWith(model.id);
  });

  it("closes the inline menu without dismissing its containing drawer", () => {
    const onClose = vi.fn();
    render(
      <FormDrawer open title="Upload" onClose={onClose}>
        <ModelSelectionPicker models={[model]} loading={false} value={model.id} onChange={() => {}} />
      </FormDrawer>,
    );
    const drawer = screen.getByRole("dialog", { name: "Upload" }) as HTMLDialogElement;
    const trigger = within(drawer).getByRole("button", { name: i18n.t("chat.chooseModel") });
    fireEvent.click(trigger);
    const search = within(drawer).getByRole("textbox", { name: i18n.t("chat.searchModels") });
    search.focus();
    const event = new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true });
    fireEvent(search, event);

    expect(event.defaultPrevented).toBe(true);
    expect(drawer.open).toBe(true);
    expect(onClose).not.toHaveBeenCalled();
    expect(within(drawer).queryByRole("textbox", { name: i18n.t("chat.searchModels") })).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });
});
