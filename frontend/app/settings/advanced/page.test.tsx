// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, expect, it, vi } from "vitest";
import { ToastProvider } from "@/app/components/ui/toast";
import { contextCompactionSettingsApi as api } from "@/app/lib/api/context-compaction-settings";
import { modelSelectionsApi } from "@/app/lib/api/model-selections";
import { modelCatalogApi } from "@/app/lib/api/model-catalog";
import i18n from "@/app/lib/i18n";
import AdvancedSettingsPage from "./page";

const settings = {
  enabled: true,
  model_selection_id: null,
  historical_tool_results: true,
  historical_attachments: false,
  current_turn: true,
  auto_compact: true,
  summary_repair: true,
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

it("can update the local catalog even if compaction settings are unavailable", async () => {
  await i18n.changeLanguage("zh-CN");
  vi.spyOn(modelSelectionsApi, "list").mockResolvedValue([]);
  vi.spyOn(api, "get").mockRejectedValue(new Error("Compaction unavailable"));
  vi.spyOn(modelCatalogApi, "read").mockRejectedValue(new Error("No snapshot"));
  const refresh = vi.spyOn(modelCatalogApi, "refresh").mockResolvedValue({
    source: "https://models.dev/api.json", version: "new", origin: "cache",
    price_unit: "USD/1M tokens", auto_update: true, checked_at: null, fetched_at: null, providers: [],
  });
  render(<MemoryRouter><ToastProvider><AdvancedSettingsPage /></ToastProvider></MemoryRouter>);
  expect(await screen.findByText("Compaction unavailable")).toBeTruthy();
  fireEvent.click(screen.getByRole("button", { name: i18n.t("catalog.refresh") }));
  expect(await screen.findByText(i18n.t("catalog.cache"))).toBeTruthy();
  expect(refresh).toHaveBeenCalledTimes(1);
});

it("patches only the chosen switch and rolls back failed changes", async () => {
  await i18n.changeLanguage("en-US");
  vi.spyOn(modelSelectionsApi, "list").mockResolvedValue([]);
  vi.spyOn(api, "get").mockResolvedValue(settings);
  const update = vi.spyOn(api, "update")
    .mockResolvedValueOnce({ ...settings, auto_compact: false })
    .mockRejectedValueOnce(new Error("Save failed"));
  render(
    <MemoryRouter>
      <ToastProvider><AdvancedSettingsPage /></ToastProvider>
    </MemoryRouter>,
  );
  const switches = await screen.findAllByRole("switch");
  expect(switches).toHaveLength(5);
  expect(switches[1].getAttribute("aria-checked")).toBe("false");
  fireEvent.click(switches[3]);
  expect(update).toHaveBeenCalledWith({ auto_compact: false });
  await waitFor(() => expect(switches[4].matches(":disabled")).toBe(false));
  fireEvent.click(switches[4]);
  expect(await screen.findByText("Save failed")).toBeTruthy();
  expect(switches[4].getAttribute("aria-checked")).toBe("true");
  expect(switches[3].getAttribute("aria-checked")).toBe("false");
});

it("filters by provider and only saves a complete selection or follow mode", async () => {
  await i18n.changeLanguage("en-US");
  const model = (id: number, name: string, model_name: string) => ({
    id, model_name, supports_image_input: false, context_window_tokens: 128000,
    provider: { name, provider: "openai", base_url: null, has_api_key: true },
  });
  vi.spyOn(modelSelectionsApi, "list").mockResolvedValue([
    model(1, "A", "first"), model(2, "B", "second"), model(3, "B", "third"),
  ]);
  vi.spyOn(api, "get").mockResolvedValue({ ...settings, model_selection_id: 1 });
  const update = vi.spyOn(api, "update")
    .mockRejectedValueOnce(new Error("Save failed"))
    .mockResolvedValueOnce({ ...settings, model_selection_id: 3 })
    .mockResolvedValueOnce(settings);
  render(
    <MemoryRouter>
      <ToastProvider><AdvancedSettingsPage /></ToastProvider>
    </MemoryRouter>,
  );
  const provider = await screen.findByRole("combobox", { name: "Provider" });
  const picker = screen.getByRole("combobox", { name: "Model" });
  const choose = (name: string) => fireEvent.click(screen.getByRole("option", { name }));
  expect(provider.textContent).toBe("A");
  expect(picker.textContent).toBe("first");
  for (const attempt of [1, 2]) {
    fireEvent.click(provider);
    choose("B");
    expect(update).toHaveBeenCalledTimes(attempt - 1);
    fireEvent.click(picker);
    expect(screen.getAllByRole("option").map((o) => o.textContent)).toEqual(["second", "third"]);
    choose("third");
    expect(update).toHaveBeenLastCalledWith({ model_selection_id: 3 });
    await waitFor(() => expect(provider.matches(":disabled")).toBe(false));
    expect(provider.textContent).toBe(attempt === 1 ? "A" : "B");
    expect(picker.textContent).toBe(attempt === 1 ? "first" : "third");
  }
  fireEvent.click(provider);
  choose("Follow current chat");
  await waitFor(() => expect(provider.matches(":disabled")).toBe(false));
  expect(update).toHaveBeenLastCalledWith({ model_selection_id: null });
  expect(picker.matches(":disabled")).toBe(true);
});
