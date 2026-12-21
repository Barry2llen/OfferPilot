// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { ToastProvider } from "@/app/components/ui/toast";
import { modelCatalogApi } from "@/app/lib/api/model-catalog";
import { modelProvidersApi } from "@/app/lib/api/model-providers";
import { modelSelectionsApi } from "@/app/lib/api/model-selections";
import type { ModelSelectionResponse } from "@/app/lib/api/types";
import i18n from "@/app/lib/i18n";
import ProvidersPage from "./page";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  Reflect.deleteProperty(HTMLDialogElement.prototype, "showModal");
});

it("shows the saved model ID and display name under the provider chosen in the drawer", async () => {
  await i18n.changeLanguage("zh-CN");
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", {
    configurable: true,
    value(this: HTMLDialogElement) { this.open = true; },
  });
  const first = { provider: "OpenAI", name: "First", base_url: null, has_api_key: true };
  const target = { ...first, name: "Target" };
  const saved = {
    id: 3, provider: target, model_name: "Team/Chat:Free", display_name: "写作助手",
    supports_image_input: false, context_window_tokens: 128_000,
  };
  vi.spyOn(modelCatalogApi, "read").mockRejectedValue(new Error("offline"));
  vi.spyOn(modelProvidersApi, "list").mockResolvedValue([first, target]);
  vi.spyOn(modelSelectionsApi, "list").mockResolvedValueOnce([]).mockResolvedValue([saved]);
  const create = vi.spyOn(modelSelectionsApi, "create").mockResolvedValue(saved);
  render(<ToastProvider><ProvidersPage /></ToastProvider>);
  fireEvent.click(await screen.findByRole("button", { name: "添加模型" }));
  fireEvent.click(screen.getByRole("combobox", { name: "模型供应商" }));
  fireEvent.click(screen.getByRole("option", { name: /Target/ }));
  fireEvent.change(screen.getByRole("textbox", { name: "模型 ID" }), { target: { value: saved.model_name } });
  fireEvent.change(screen.getByRole("textbox", { name: "显示名称" }), { target: { value: saved.display_name } });
  fireEvent.click(screen.getByRole("button", { name: "创建" }));
  expect(await screen.findByText(saved.display_name)).toBeTruthy();
  expect(screen.getByText(saved.model_name)).toBeTruthy();
  expect(screen.getByText("模型 ID", { selector: ".model-table-head span" })).toBeTruthy();
  expect(screen.getByRole("button", { name: /Target/ }).getAttribute("aria-pressed")).toBe("true");
  expect(create).toHaveBeenCalledWith(expect.objectContaining({
    provider_name: target.name, display_name: saved.display_name, model_name: saved.model_name,
  }));
});

it("keeps unsaved model changes when a capacity refresh succeeds but list reload fails", async () => {
  await i18n.changeLanguage("en-US");
  Object.defineProperty(HTMLDialogElement.prototype, "showModal", {
    configurable: true,
    value(this: HTMLDialogElement) { this.open = true; },
  });
  const provider = { provider: "OpenAI", name: "Test provider", base_url: null, has_api_key: true };
  const capacity = {
    context_window_tokens: 128_000,
    max_input_tokens: null,
    max_output_tokens: 16_384,
    budget_semantics: "shared" as const,
    sources: {},
    discovery_status: "available" as const,
    last_checked_at: null,
    uses_stale_cache: false,
    fallback_context_window_tokens: null,
    available_input_tokens: 50_000,
    budget_error: null,
  };
  const selection: ModelSelectionResponse = {
    id: 1,
    provider,
    model_name: "model",
    supports_image_input: false,
    context_window_tokens: 128_000,
    capacity,
  };
  vi.spyOn(modelProvidersApi, "list").mockResolvedValue([provider]);
  const list = vi.spyOn(modelSelectionsApi, "list")
    .mockResolvedValueOnce([selection])
    .mockRejectedValueOnce(new Error("Could not reload models"));
  const refresh = vi.spyOn(modelSelectionsApi, "refreshCapacity")
    .mockResolvedValue({ ...selection, capacity: { ...capacity, available_input_tokens: 56_000 } });

  render(<ToastProvider><ProvidersPage /></ToastProvider>);
  fireEvent.click(await screen.findByRole("button", { name: i18n.t("common.edit") }));
  expect(screen.queryByRole("button", { name: i18n.t("catalog.refresh") })).toBeNull();
  const editor = screen.getByRole<HTMLDialogElement>("dialog", { name: i18n.t("settings.editSelection") });
  const fields = within(editor);
  fireEvent.click(fields.getByText(i18n.t("settings.capacityOverrides")));
  const override = fields.getByRole<HTMLInputElement>("textbox", { name: i18n.t("settings.capacityWindowOverride") });
  fireEvent.change(override, { target: { value: "73000" } });
  fireEvent.click(fields.getByText(i18n.t("settings.advancedRequestSettings")));
  const advanced = fields.getByRole<HTMLTextAreaElement>("textbox", { name: i18n.t("settings.advancedParams") });
  fireEvent.change(advanced, { target: { value: '{"temperature":0.5}' } });

  fireEvent.click(fields.getByRole("button", { name: i18n.t("settings.capacityRefresh") }));

  const errorToast = await screen.findByText("Could not reload models");
  expect(errorToast.closest('[role="status"]')).toBeTruthy();
  expect(refresh).toHaveBeenCalledWith(selection.id);
  expect(list).toHaveBeenCalledTimes(2);
  expect(screen.getByRole("dialog", { name: i18n.t("settings.editSelection") })).toBe(editor);
  expect(editor.open).toBe(true);
  expect(fields.getByText("56,000")).toBeTruthy();
  expect(override.value).toBe("73000");
  expect(advanced.value).toBe('{"temperature":0.5}');
});
