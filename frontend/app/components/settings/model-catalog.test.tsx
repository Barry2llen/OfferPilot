// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { ToastProvider } from "@/app/components/ui/toast";
import { modelProvidersApi } from "@/app/lib/api/model-providers";
import { modelCatalogApi } from "@/app/lib/api/model-catalog";
import type { CatalogModel, ModelCatalog, ModelProviderResponse } from "@/app/lib/api/types";
import i18n from "@/app/lib/i18n";
import { CatalogStatus } from "./model-catalog";
import ProviderForm from "./provider-form";
import SelectionForm from "./selection-form";

const model: CatalogModel = {
  id: "Vendor/Chat:free", name: "Example Assistant", context: 64000, input_limit: null,
  output_limit: 2048, input_modalities: ["text", "image"], output_modalities: ["text"],
  tool_call: false, reasoning: null, status: null, cost: { input: 0, output: 0.00005 },
};
const catalog: ModelCatalog = {
  version: "test", source: "https://models.dev/api.json", price_unit: "USD/1M tokens",
  origin: "bundled", auto_update: true, fetched_at: null, checked_at: null,
  providers: [
    { id: "openrouter", provider: "OpenAI Compatible", base_url: "https://openrouter.ai/api/v1", models: [model] },
    { id: "deepseek", provider: "DeepSeek", base_url: "https://api.deepseek.com/v1", models: [{ ...model, id: "alt", name: "Different" }] },
  ],
};
const provider: ModelProviderResponse = {
  name: "Custom", provider: "OpenAI Compatible", has_api_key: true,
  base_url: "https://gateway.example/v1", catalog_provider_id: "openrouter",
};

beforeEach(async () => { await i18n.changeLanguage("en-US"); });
afterEach(() => { cleanup(); vi.restoreAllMocks(); vi.unstubAllGlobals(); });

function mockDialog(title: string) {
  const dialog = screen.getByRole("heading", { name: title, hidden: true }).closest("dialog")!;
  dialog.showModal = () => { dialog.open = true; };
  dialog.close = () => { dialog.open = false; };
  return dialog;
}

function choose(label: string, option: RegExp) {
  fireEvent.click(screen.getByRole("combobox", { name: label }));
  fireEvent.click(screen.getByRole("option", { name: option }));
}

it.each(["zh-CN", "en-US"])("browses sorted providers and selects a search result without submitting the form (%s)", async (lang) => {
  await i18n.changeLanguage(lang);
  vi.stubGlobal("matchMedia", () => ({ matches: true }));
  const save = vi.fn();
  const directory: ModelCatalog = {
    ...catalog,
    providers: [...catalog.providers, {
      id: "alibaba-cn", provider: "OpenAI Compatible",
      base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", models: [],
    }],
  };
  render(<ProviderForm catalog={directory} onSubmit={save} onCancel={vi.fn()} submitting={false} />);
  const name = screen.getByRole("textbox", { name: i18n.t("settings.configName") });
  fireEvent.change(name, { target: { value: "Draft" } });
  const dialog = document.querySelector("dialog")!;
  dialog.showModal = () => { dialog.open = true; };
  dialog.close = () => { dialog.open = false; };
  const expand = screen.getByRole("button", { name: i18n.t("catalog.expand") });
  fireEvent.click(expand);
  const picker = within(screen.getByRole("dialog", { name: i18n.t("catalog.pickerTitle") }));
  const input = picker.getByRole("combobox", { name: i18n.t("catalog.searchProviders") });
  expect(document.activeElement).toBe(input);
  const labels = () => picker.queryAllByRole("option").map((option) => option.getAttribute("aria-label"));
  const alibaba = i18n.t("catalog.platforms.alibaba-cn");
  expect(labels().slice(0, 3)).toEqual([alibaba, "DeepSeek", "OpenRouter"]);
  for (const query of ["百炼", "Alibaba Cloud", "QWEN", "dashscope.aliyuncs.com"]) {
    fireEvent.change(input, { target: { value: query } });
    expect(labels()).toEqual([alibaba]);
  }
  fireEvent.change(input, { target: { value: "not-a-provider" } });
  expect(picker.getByText(i18n.t("catalog.noProvidersFound"))).toBeTruthy();
  fireEvent.click(picker.getByRole("button", { name: i18n.t("catalog.clearSearch") }));
  expect(labels()).toHaveLength(8);
  fireEvent.keyDown(input, { key: "ArrowDown" });
  fireEvent.keyDown(input, { key: "Enter" });
  await waitFor(() => expect(dialog.open).toBe(false));
  expect(save).not.toHaveBeenCalled();
  expect(screen.getByRole<HTMLInputElement>("textbox", { name: "Base URL" }).value).toBe(directory.providers[2].base_url);
  fireEvent.click(screen.getByRole("button", { name: i18n.t("common.create") }));
  expect(save).toHaveBeenCalledWith({
    name: "Draft", provider: "OpenAI Compatible", base_url: directory.providers[2].base_url, catalog_provider_id: "alibaba-cn",
  });
});

it("pre-fills editable connection details and clears a key on preset changes", () => {
  const save = vi.fn();
  render(<ProviderForm catalog={catalog} onSubmit={save} onCancel={vi.fn()} submitting={false} />);
  expect(screen.getAllByRole("combobox")).toHaveLength(1);
  choose("Provider", /^DeepSeek$/);
  expect(screen.getByRole("combobox").querySelector("img")?.getAttribute("src")).toBe("/provider-icons/deepseek-color.svg");
  const key = screen.getByPlaceholderText("sk-...") as HTMLInputElement;
  fireEvent.change(key, { target: { value: "discard" } });
  choose("Provider", /^OpenRouter$/);
  expect(key.value).toBe("");
  const url = screen.getByRole<HTMLInputElement>("textbox", { name: "Base URL" });
  expect(url.value).toBe(catalog.providers[0].base_url);
  fireEvent.change(url, { target: { value: provider.base_url } });
  fireEvent.click(screen.getByRole("button", { name: "Create" }));
  expect(save).toHaveBeenCalledWith({
    name: "openrouter", provider: "OpenAI Compatible",
    base_url: provider.base_url, catalog_provider_id: "openrouter",
  });
});

it("allows all five custom protocols when the catalog cannot be loaded", () => {
  const save = vi.fn();
  render(<ProviderForm catalog={null} onSubmit={save} onCancel={vi.fn()} submitting={false} />);
  fireEvent.click(screen.getByRole("combobox", { name: "Provider" }));
  expect(screen.getAllByRole("option")).toHaveLength(5);
  fireEvent.click(screen.getByRole("option", { name: "Custom · Anthropic" }));
  fireEvent.change(screen.getByRole("textbox", { name: i18n.t("settings.configName") }), { target: { value: "local" } });
  fireEvent.click(screen.getByRole("button", { name: "Create" }));
  expect(save).toHaveBeenCalledWith({ name: "local", provider: "Anthropic" });
});

it("never forwards the saved credential to a newly selected service", () => {
  const save = vi.fn();
  render(<ProviderForm catalog={catalog} initial={provider} onSubmit={save} onCancel={vi.fn()} submitting={false} />);
  choose("Provider", /^DeepSeek$/);
  const submit = screen.getByRole<HTMLButtonElement>("button", { name: "Save changes" });
  expect(submit.disabled).toBe(true);
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(submit);
  expect(save).toHaveBeenCalledWith({
    provider: "DeepSeek", base_url: "https://api.deepseek.com/v1", catalog_provider_id: "deepseek", api_key: null,
  });
});

it.each(["dropdown", "dialog"])("applies an explicit preset over a gateway's saved catalog via the %s", async (via) => {
  vi.stubGlobal("matchMedia", () => ({ matches: true }));
  const save = vi.fn();
  render(<ProviderForm catalog={catalog} initial={{ ...provider, builtin_provider_id: null }}
    onSubmit={save} onCancel={vi.fn()} submitting={false} />);
  const picker = screen.getByRole("combobox", { name: "Provider" });
  const url = screen.getByRole<HTMLInputElement>("textbox", { name: "Base URL" });
  const key = screen.getByLabelText("API Key") as HTMLInputElement;
  const submit = screen.getByRole<HTMLButtonElement>("button", { name: "Save changes" });
  expect(picker.textContent).toBe("Custom · OpenAI Compatible");
  expect(url.value).toBe(provider.base_url);
  fireEvent.change(key, { target: { value: "gateway-only" } });
  if (via === "dialog") {
    const dialog = document.querySelector("dialog")!;
    dialog.showModal = () => { dialog.open = true; };
    dialog.close = () => { dialog.open = false; };
    fireEvent.click(screen.getByRole("button", { name: "Expand provider list" }));
    const option = within(dialog).getByRole("option", { name: "OpenRouter" });
    expect(option.getAttribute("aria-selected")).toBe("false");
    fireEvent.click(option);
    await waitFor(() => expect(dialog.open).toBe(false));
  } else {
    choose("Provider", /^OpenRouter$/);
  }
  expect(picker.textContent).toBe("OpenRouter");
  expect(url.value).toBe(catalog.providers[0].base_url);
  expect(key.value).toBe("");
  expect(submit.disabled).toBe(true);
  fireEvent.submit(key.form!);
  expect(save).not.toHaveBeenCalled();
  fireEvent.change(key, { target: { value: "new-preset-key" } });
  fireEvent.click(submit);
  expect(save).toHaveBeenCalledWith({
    provider: provider.provider, base_url: catalog.providers[0].base_url, api_key: "new-preset-key",
  });
});

it("lets a preset restore its URL after a manual change in the same form", () => {
  const save = vi.fn();
  render(<ProviderForm catalog={catalog} onSubmit={save} onCancel={vi.fn()} submitting={false} />);
  choose("Provider", /^OpenRouter$/);
  const url = screen.getByRole<HTMLInputElement>("textbox", { name: "Base URL" });
  const key = screen.getByLabelText("API Key") as HTMLInputElement;
  fireEvent.change(key, { target: { value: "official-key" } });
  fireEvent.change(url, { target: { value: provider.base_url } });
  expect(key.value).toBe("");
  expect(screen.getByRole("combobox", { name: "Provider" }).textContent).toBe("Custom · OpenAI Compatible");
  choose("Provider", /^OpenRouter$/);
  expect(url.value).toBe(catalog.providers[0].base_url);
});

it("keeps a hand-written name and removes the preset endpoint when switching to a custom protocol", () => {
  const save = vi.fn();
  render(<ProviderForm catalog={catalog} onSubmit={save} onCancel={vi.fn()} submitting={false} />);
  choose("Provider", /^OpenRouter$/);
  fireEvent.change(screen.getByRole("textbox", { name: i18n.t("settings.configName") }), { target: { value: "gateway" } });
  choose("Provider", /^Custom · OpenAI Compatible$/);
  fireEvent.click(screen.getByRole("button", { name: "Create" }));
  expect(save).toHaveBeenCalledWith({ name: "gateway", provider: "OpenAI Compatible" });
});

it("can switch or clear a saved preference without applying the new provider's endpoint", () => {
  const save = vi.fn();
  render(<ProviderForm catalog={catalog} initial={provider} onSubmit={save} onCancel={vi.fn()} submitting={false} />);
  fireEvent.click(screen.getByText("Default model catalog"));
  choose("Default model catalog", /DeepSeek/);
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  expect(save.mock.calls[0][0]).toEqual({
    provider: provider.provider, base_url: provider.base_url, catalog_provider_id: "deepseek",
  });
  choose("Default model catalog", /Manual entry/);
  fireEvent.click(screen.getByRole("button", { name: "Save changes" }));
  expect(save.mock.calls[1][0].catalog_provider_id).toBeNull();
  expect(save.mock.calls[1][0].api_key).toBeUndefined();
});

it("locks a built-in endpoint to its own catalog and allows changing it after entering a gateway URL", () => {
  const builtIn = { ...provider, base_url: catalog.providers[0].base_url };
  const save = vi.fn();
  render(<ProviderForm catalog={catalog} initial={builtIn} onSubmit={save} onCancel={vi.fn()} submitting={false} />);
  expect(screen.queryByText("Default model catalog")).toBeNull();
  fireEvent.change(screen.getByRole("textbox", { name: "Base URL" }), { target: { value: provider.base_url } });
  fireEvent.click(screen.getByText("Default model catalog"));
  expect(screen.getByRole("combobox", { name: "Default model catalog" }).textContent).toBe("OpenRouter");
  choose("Default model catalog", /DeepSeek/);
  const submit = screen.getByRole<HTMLButtonElement>("button", { name: "Save changes" });
  expect(submit.disabled).toBe(true);
  fireEvent.click(screen.getByRole("checkbox"));
  fireEvent.click(submit);
  expect(save.mock.calls[0][0]).toMatchObject({ base_url: provider.base_url, catalog_provider_id: "deepseek", api_key: null });
});

it("uses the backend route for empty addresses and recognizes the DeepSeek root URL", () => {
  const deepseek = { ...provider, provider: "DeepSeek", base_url: "https://api.deepseek.com" };
  const gateway = { ...deepseek, base_url: null, builtin_provider_id: null };
  const props = { id: "selection", catalog, defaultProviderName: provider.name, submitting: false, onSubmit: vi.fn() };
  const form = render(<SelectionForm {...props} providers={[deepseek]} />);
  expect(screen.queryByText("Search catalog")).toBeNull();
  fireEvent.click(screen.getByRole("combobox", { name: "Model ID" }));
  expect(screen.getByRole("option").textContent).toContain("Different");
  form.rerender(<SelectionForm {...props} providers={[gateway]} />);
  expect(screen.getByRole("combobox", { name: "Search catalog" }).textContent).toBe("OpenRouter");
  choose("Search catalog", /Manual entry/);
  expect(screen.queryByRole("button", { name: "Expand model list" })).toBeNull();
  form.rerender(<SelectionForm {...props} providers={[{ ...gateway, builtin_provider_id: "deepseek" }]} />);
  expect(screen.queryByText("Search catalog")).toBeNull();
});

it.each(["zh-CN", "en-US"])("limits both model pickers to the active built-in provider and keeps manual IDs (%s)", async (lang) => {
  await i18n.changeLanguage(lang);
  vi.stubGlobal("matchMedia", () => ({ matches: true }));
  const save = vi.fn();
  const builtIn = { ...provider, base_url: catalog.providers[0].base_url + "/", catalog_provider_id: "deepseek" };
  const native = { name: "Native", provider: "DeepSeek", base_url: null, has_api_key: false, builtin_provider_id: "deepseek" };
  const legacy = { ...model, id: "Legacy", name: "Older model", cost: null, status: "deprecated" };
  const directory = { ...catalog, providers: [
    { ...catalog.providers[0], models: [legacy, model] }, catalog.providers[1],
  ] };
  render(<SelectionForm id="selection" catalog={directory} providers={[builtIn, native]}
    defaultProviderName={builtIn.name} onSubmit={save} submitting={false} />);
  const dialog = mockDialog(i18n.t("catalog.modelsTitle"));
  const idField = () => screen.getByRole<HTMLInputElement>("combobox", { name: i18n.t("catalog.modelId") });
  const display = screen.getByRole("textbox", { name: i18n.t("settings.displayName") });
  expect(screen.queryByText(i18n.t("catalog.browse"))).toBeNull();
  fireEvent.change(display, { target: { value: "  Writer  " } });
  fireEvent.click(idField());
  const options = screen.getAllByRole("option");
  expect(options).toHaveLength(2);
  expect(options[0].textContent).toContain(model.id);
  fireEvent.click(options[0]);
  expect(idField().value).toBe(model.id);
  fireEvent.click(screen.getByRole("button", { name: i18n.t("catalog.expandModels") }));
  const picker = within(screen.getByRole("dialog", { name: i18n.t("catalog.modelsTitle") }));
  const search = picker.getByRole("combobox", { name: i18n.t("catalog.searchModels") });
  expect(document.activeElement).toBe(search);
  expect(picker.getAllByRole("option")).toHaveLength(2);
  expect(picker.getByText(i18n.t("catalog.deprecated"))).toBeTruthy();
  expect(picker.getByText(i18n.t("catalog.priceUnit"))).toBeTruthy();
  const selected = within(picker.getByRole("option", { selected: true }));
  expect(selected.getByText("0")).toBeTruthy();
  expect(selected.getByText("0.00005")).toBeTruthy();
  expect(selected.getByText(/64,000/)).toBeTruthy();
  expect(selected.getByText(new RegExp(i18n.t("catalog.tools"))).textContent).toContain(i18n.t("catalog.no"));
  expect(selected.getByText(new RegExp(i18n.t("catalog.reasoning"))).textContent).toContain(i18n.t("common.unknown"));
  fireEvent.change(search, { target: { value: "Different" } });
  expect(picker.getByText(i18n.t("catalog.noModelsFound"))).toBeTruthy();
  fireEvent.keyDown(search, { key: "Enter" });
  expect(save).not.toHaveBeenCalled();
  for (const query of ["older", "LEGACY"]) {
    fireEvent.change(search, { target: { value: query } });
    expect(picker.getByRole("option").textContent).toContain(legacy.id);
  }
  fireEvent.keyDown(search, { key: "ArrowDown" });
  fireEvent.keyDown(search, { key: "Enter", isComposing: true });
  expect(idField().value).toBe(model.id);
  fireEvent.keyDown(search, { key: "Enter" });
  await waitFor(() => expect(dialog.open).toBe(false));
  expect(save).not.toHaveBeenCalled();
  expect(idField().value).toBe(legacy.id);
  choose(i18n.t("settings.modelProvider"), /Native/);
  expect(idField().value).toBe("");
  fireEvent.click(idField());
  expect(screen.getByRole("option").textContent).toContain("Different");
  fireEvent.change(idField(), { target: { value: "Team/Chat:Free" } });
  expect(screen.getByText(i18n.t("catalog.noResults"))).toBeTruthy();
  fireEvent.submit(idField().form!);
  expect(save.mock.calls[0][0]).toMatchObject({
    provider_name: "Native", model_name: "Team/Chat:Free", display_name: "Writer",
  });
  choose(i18n.t("settings.modelProvider"), /Custom/);
  expect(idField().value).toBe("Team/Chat:Free");
});

it.each(["zh-CN", "en-US"])("orders both model lists and filtered matches by release date (%s)", async (lang) => {
  await i18n.changeLanguage(lang);
  vi.stubGlobal("matchMedia", () => ({ matches: true }));
  const models = [
    { ...model, id: "a", name: "Chat 100", release_date: "2024-11-12" },
    { ...model, id: "b", name: "Chat preview", release_date: null },
    { ...model, id: "c", name: "Chat retiring", release_date: "2026-02-01", status: "deprecated" },
    { ...model, id: "d", name: "Chat 9", release_date: "2026-02" },
    { ...model, id: "e", name: "Image", release_date: "2026-04-18" },
    { ...model, id: "f", name: "Chat 10", release_date: "2026-02-01" },
  ];
  const source = { ...catalog, providers: [{ ...catalog.providers[0], models }] };
  render(<SelectionForm id="sorted" catalog={source} providers={[provider]} defaultProviderName={provider.name}
    onSubmit={vi.fn()} submitting={false} />);
  const dialog = mockDialog(i18n.t("catalog.modelsTitle"));
  const input = screen.getByRole<HTMLInputElement>("combobox", { name: i18n.t("catalog.modelId") });
  const all = ["Image", "Chat 10", "Chat retiring", "Chat 9", "Chat 100", "Chat preview"];
  function checkOrder(expected: string[]) {
    const rows = screen.getAllByRole("option");
    expect(rows).toHaveLength(expected.length);
    rows.forEach((row, index) => expect(within(row).getByText(expected[index])).toBeTruthy());
  }
  fireEvent.click(input);
  checkOrder(all);
  fireEvent.change(input, { target: { value: "Chat" } });
  checkOrder(all.slice(1));
  fireEvent.keyDown(input, { key: "ArrowDown" });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(input.value).toBe("f");
  fireEvent.click(screen.getByRole("button", { name: i18n.t("catalog.expandModels") }));
  checkOrder(all);
  const search = within(dialog).getByRole("combobox");
  fireEvent.change(search, { target: { value: "CHAT" } });
  checkOrder(all.slice(1));
  expect(dialog.querySelector('time[datetime="2026-02"]')?.textContent)
    .toBe(lang === "zh-CN" ? "发布于 2026年2月" : "Released Feb 2026");
  fireEvent.keyDown(search, { key: "Enter" });
  await waitFor(() => expect(dialog.open).toBe(false));
  expect(input.value).toBe("f");
  expect(models.map((entry) => entry.id)).toEqual(["a", "b", "c", "d", "e", "f"]);
});

it.each(["zh-CN", "en-US"])("searches by display name, preserves raw IDs and never applies stale reference data (%s)", async (lang) => {
  await i18n.changeLanguage(lang);
  const save = vi.fn();
  const props = {
    id: "form", providers: [provider], defaultProviderName: provider.name, onSubmit: save, submitting: false,
  };
  const page = render(<SelectionForm {...props} catalog={catalog} />);
  const input = screen.getByRole<HTMLInputElement>("combobox", { name: i18n.t("catalog.modelId") });
  fireEvent.change(input, { target: { value: "ASSIST" } });
  expect(screen.getByRole("option").textContent).toContain(model.id);
  fireEvent.keyDown(input, { key: "ArrowDown" });
  fireEvent.keyDown(input, { key: "Enter" });
  expect(input.value).toBe(model.id);
  const details = within(screen.getByRole("region", { name: i18n.t("catalog.reference") }));
  expect(details.getByText(i18n.t("catalog.no"))).toBeTruthy();
  expect(details.getByText(i18n.t("common.unknown"))).toBeTruthy();
  expect(details.getByText(/0.00005/)).toBeTruthy();
  expect(screen.queryByRole("switch")).toBeNull();
  choose(i18n.t("catalog.browse"), /DeepSeek/);
  expect(screen.queryByText(i18n.t("catalog.reference"))).toBeNull();
  const newInput = screen.getByRole<HTMLInputElement>("combobox", { name: i18n.t("catalog.modelId") });
  expect(newInput.value).toBe(model.id);
  fireEvent.change(newInput, { target: { value: "gateway-custom" } });
  expect(screen.getByText(i18n.t("catalog.noResults"))).toBeTruthy();
  fireEvent.keyDown(newInput, { key: "Escape" });
  expect(screen.queryByRole("listbox")).toBeNull();
  page.rerender(<SelectionForm {...props} catalog={null} />);
  const manual = screen.getByRole<HTMLInputElement>("textbox", { name: i18n.t("catalog.modelId") });
  expect(screen.queryByRole("button", { name: i18n.t("catalog.expandModels") })).toBeNull();
  expect(manual.value).toBe("gateway-custom");
  fireEvent.submit(manual.form!);
  expect(save.mock.calls[0][0]).toMatchObject({
    provider_name: "Custom", model_name: "gateway-custom",
  });
  expect(save.mock.calls[0][0]).not.toHaveProperty("supports_image_input");
  expect(save.mock.calls[0][0]).not.toHaveProperty("catalog_provider_id");
});

it("keeps the existing snapshot on a failed refresh and allows a retry", async () => {
  const update = vi.fn();
  vi.spyOn(modelCatalogApi, "refresh").mockRejectedValueOnce(new Error("offline")).mockResolvedValueOnce(catalog);
  render(<ToastProvider><CatalogStatus catalog={catalog} loading={false} onUpdate={update} /></ToastProvider>);
  fireEvent.click(screen.getByRole("button", { name: "Update catalog" }));
  expect(await screen.findByText(i18n.t("catalog.failed"))).toBeTruthy();
  expect(update).not.toHaveBeenCalled();
  fireEvent.click(screen.getByRole("button", { name: "Update catalog" }));
  expect(await screen.findByText(i18n.t("catalog.current"))).toBeTruthy();
  expect(update).toHaveBeenCalledWith(catalog);
});

it.each(["zh-CN", "en-US"])("selects an online ID independently of a confirmed source and output override (%s)", async (lang) => {
  await i18n.changeLanguage(lang);
  vi.stubGlobal("matchMedia", () => ({ matches: true }));
  const response = {
    status: "partial", models: [{ id: "x", name: null }, { id: model.id, name: "Preferred" }],
  };
  const list = vi.fn().mockResolvedValue(new Response(JSON.stringify(response)));
  vi.stubGlobal("fetch", list);
  const save = vi.fn();
  render(<SelectionForm id="link" catalog={catalog} providers={[provider]} defaultProviderName={provider.name}
    onSubmit={save} submitting={false} />);
  expect(list).not.toHaveBeenCalled();
  fireEvent.click(screen.getByText(i18n.t("settings.advancedRequestSettings")));
  const extra = screen.getByRole("textbox", { name: i18n.t("settings.advancedParams") });
  const protocolOptions = { previous_response_id: null, reasoning: { summary: "auto" } };
  const advancedOptions = { ...protocolOptions, temperature: 0.2 };
  fireEvent.change(extra, { target: { value: JSON.stringify(advancedOptions) } });
  const modal = mockDialog(i18n.t("discovery.title"));
  fireEvent.click(screen.getByRole("button", { name: i18n.t("discovery.fetch") }));
  expect(list).toHaveBeenCalledWith("/model-providers/discover?provider_name=Custom&api_mode=auto", expect.objectContaining({
    method: "POST",
    signal: expect.any(AbortSignal),
    headers: expect.objectContaining({ "Accept-Language": lang }),
    body: JSON.stringify({ extra_params: protocolOptions }),
  }));
  expect(await within(modal).findByText(i18n.t("discovery.partial"))).toBeTruthy();
  const search = within(modal).getByRole("combobox");
  fireEvent.change(search, { target: { value: "preferred" } });
  fireEvent.keyDown(search, { key: "ArrowDown" });
  fireEvent.keyDown(search, { key: "Enter" });
  await waitFor(() => expect(modal.open).toBe(false));
  const input = screen.getByRole<HTMLInputElement>("combobox", { name: i18n.t("catalog.modelId") });
  expect(input.value).toBe(model.id);
  fireEvent.submit(input.form!);
  expect(save.mock.calls[0][0].catalog_model).toBeUndefined();
  expect(save.mock.calls[0][0].extra_params).toEqual(advancedOptions);
  fireEvent.click(screen.getByRole("button", { name: i18n.t("discovery.confirm") }));
  fireEvent.click(screen.getByText(i18n.t("settings.capacityOverrides")));
  const output = screen.getByRole("textbox", { name: i18n.t("settings.capacityOutputOverride") });
  fireEvent.change(output, { target: { value: "4096" } });
  fireEvent.submit(input.form!);
  expect(save.mock.calls[1][0]).toMatchObject({
    model_name: model.id, catalog_model: { provider_id: "openrouter", model_id: model.id },
    max_output_tokens_override: 4096,
  });
  const chooseSource = mockDialog(i18n.t("discovery.choose"));
  fireEvent.click(screen.getByRole("button", { name: i18n.t("discovery.change") }));
  fireEvent.click(within(chooseSource).getByText("Different"));
  await waitFor(() => expect(chooseSource.open).toBe(false));
  fireEvent.submit(input.form!);
  expect(save.mock.calls[2][0]).toMatchObject({
    model_name: model.id, catalog_model: { provider_id: "deepseek", model_id: "alt" },
  });
  fireEvent.click(screen.getByRole("button", { name: i18n.t("discovery.unlink") }));
  fireEvent.change(output, { target: { value: "" } });
  fireEvent.submit(input.form!);
  expect(save.mock.calls[3][0]).toMatchObject({ catalog_model: null, model_name: model.id, max_output_tokens_override: null });
});

it("keeps manual IDs and ignores late results after closing online discovery", async () => {
  vi.stubGlobal("matchMedia", () => ({ matches: true }));
  const list = vi.spyOn(modelProvidersApi, "discover")
    .mockRejectedValueOnce(new Error("offline"))
    .mockImplementationOnce(() => new Promise(() => {}));
  const save = vi.fn();
  render(<SelectionForm id="offline" providers={[provider]} defaultProviderName={provider.name}
    onSubmit={save} submitting={false} />);
  const input = screen.getByRole<HTMLInputElement>("textbox", { name: "Model ID" });
  fireEvent.change(input, { target: { value: "Team/Custom:abc" } });
  const modal = mockDialog(i18n.t("discovery.title"));
  fireEvent.click(screen.getByRole("button", { name: i18n.t("discovery.fetch") }));
  fireEvent.click(await within(modal).findByRole("button", { name: i18n.t("common.retry") }));
  expect(list.mock.calls[1][2].aborted).toBe(false);
  fireEvent.click(within(modal).getByRole("button", { name: i18n.t("common.close") }));
  expect(list.mock.calls[1][2].aborted).toBe(true);
  expect(input.value).toBe("Team/Custom:abc");
  fireEvent.submit(input.form!);
  expect(save.mock.calls[0][0].model_name).toBe("Team/Custom:abc");
});

it("searches the whole gateway list without mounting all rows", async () => {
  vi.stubGlobal("matchMedia", () => ({ matches: true }));
  const models = Array.from({ length: 350 }, (_, i) => ({ id: "model/" + i, name: null }));
  vi.spyOn(modelProvidersApi, "discover").mockResolvedValue({ status: "complete", models });
  render(<SelectionForm id="many" providers={[provider]} defaultProviderName={provider.name}
    onSubmit={vi.fn()} submitting={false} />);
  const modal = mockDialog(i18n.t("discovery.title"));
  fireEvent.click(screen.getByRole("button", { name: i18n.t("discovery.fetch") }));
  const picker = within(modal);
  expect(await picker.findAllByRole("option")).toHaveLength(100);
  const search = picker.getByRole("combobox");
  fireEvent.keyDown(search, { key: "ArrowUp" });
  expect(picker.getAllByRole("option")).toHaveLength(100);
  expect(search.getAttribute("aria-activedescendant")).toBe(picker.getByRole("option", { name: "model/99" }).id);
  fireEvent.keyDown(search, { key: "ArrowDown" });
  expect(picker.getAllByRole("option")).toHaveLength(200);
  expect(search.getAttribute("aria-activedescendant")).toBe(picker.getByRole("option", { name: "model/100" }).id);
  fireEvent.click(picker.getByRole("button", { name: i18n.t("discovery.more", { count: 100 }) }));
  expect(picker.getAllByRole("option")).toHaveLength(300);
  fireEvent.change(search, { target: { value: "model/349" } });
  fireEvent.keyDown(search, { key: "Enter" });
  expect(screen.getByRole<HTMLInputElement>("textbox", { name: "Model ID" }).value).toBe("model/349");
});
