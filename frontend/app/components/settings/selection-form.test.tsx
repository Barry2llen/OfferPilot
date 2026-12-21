// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { ModelCapacity, ModelProviderResponse, ModelSelectionResponse, ThinkingSettings } from "@/app/lib/api/types";
import i18n, { formatLocaleNumber } from "@/app/lib/i18n";
import { maxCapacityOverride } from "@/app/lib/api/model-selections";
import SelectionForm from "./selection-form";

/** Opens a custom Select and picks the option whose label matches exactly. */
function chooseOption(combobox: HTMLElement, label: string) {
  fireEvent.click(combobox);
  fireEvent.click(screen.getByText(label, { selector: '[role="option"] span' }));
}

const providers: ModelProviderResponse[] = [
  "OpenAI", "OpenAI Compatible", "Google", "DeepSeek", "Anthropic",
].map((provider) => ({ provider, name: provider, base_url: null, has_api_key: false }));

function renderForm(provider: string, initial?: ModelSelectionResponse, options?: {
  selections?: ModelSelectionResponse[];
  onRefreshCapacity?: (id: number) => Promise<ModelSelectionResponse>;
}) {
  const onSubmit = vi.fn().mockResolvedValue(undefined);
  const submitLabel = i18n.t(initial ? "settings.save" : "common.create");
  const { container } = render(
    <>
      <SelectionForm id="selection" providers={providers} defaultProviderName={provider} initial={initial}
        onSubmit={onSubmit} submitting={false} {...options} />
      <button type="submit" form="selection">{submitLabel}</button>
    </>,
  );
  if (!initial) {
    fireEvent.change(screen.getByPlaceholderText(i18n.t("settings.modelIdPlaceholder")), {
      target: { value: "model" },
    });
  }
  return {
    onSubmit,
    form: container.querySelector("form")!,
    save: screen.getByRole("button", { name: submitLabel }),
    async submit() {
      const previousCalls = onSubmit.mock.calls.length;
      fireEvent.click(screen.getByRole("button", { name: submitLabel }));
      await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(previousCalls + 1));
      return onSubmit.mock.lastCall![0];
    },
  };
}

function selection(provider: string, thinking?: ThinkingSettings | null): ModelSelectionResponse {
  return {
    id: 1,
    provider: providers.find((item) => item.provider === provider)!,
    model_name: "model",
    supports_image_input: false,
    context_window_tokens: 128000,
    api_mode: "auto",
    thinking,
    extra_params: {},
  };
}

afterEach(cleanup);

function capacity(values: Partial<ModelCapacity> = {}): ModelCapacity {
  return {
    context_window_tokens: 80_000,
    max_input_tokens: null,
    max_output_tokens: 16_384,
    budget_semantics: "shared",
    sources: { context_window_tokens: { kind: "override", updated_at: null } },
    discovery_status: "available",
    last_checked_at: "2026-12-02T01:00:00Z",
    uses_stale_cache: false,
    fallback_context_window_tokens: null,
    available_input_tokens: 50_000,
    budget_error: null,
    ...values,
  };
}

describe.each(["en-US", "zh-CN"])("capacity settings in %s", (locale) => {
  beforeEach(async () => { await i18n.changeLanguage(locale); });

  it("keeps all three capability states independent of the image delivery switch", async () => {
    const { submit } = renderForm("OpenAI Compatible", {
      ...selection("OpenAI Compatible"),
      metadata: {
        image_input: true, audio_input: false, video_input: null, reasoning: null,
        tool_call: null, prices: {}, sources: { image_input: { kind: "provider", updated_at: null } },
      },
      capacity: capacity({ discovery_status: "id_only" }),
    });
    expect(screen.getByText(i18n.t("discovery.idOnly"))).toBeTruthy();
    expect(screen.queryByText(i18n.t("settings.capacityUnavailable"))).toBeNull();
    for (const [type, state] of [["image", "catalog.yes"], ["audio", "catalog.no"], ["video", "common.unknown"]]) {
      expect(screen.getByRole("img", { name: new RegExp(i18n.t(`catalog.types.${type}`) + " · " + i18n.t(state)) })).toBeTruthy();
    }
    expect(screen.getByRole<HTMLInputElement>("switch").checked).toBe(false);
    const payload = await submit();
    expect(payload.supports_image_input).toBe(false);
    expect(payload.metadata).toBeUndefined();
  });

  it("shows Models.dev and provider limits without saving them as overrides", async () => {
    const { submit } = renderForm("Google", {
      ...selection("Google"),
      capacity: capacity({
        sources: {
          context_window_tokens: { kind: "catalog", updated_at: "2026-12-19T09:12:59Z" },
          max_output_tokens: { kind: "provider", updated_at: "2026-12-20T09:00:00Z" },
        },
      }),
    });
    fireEvent.click(screen.getByText(i18n.t("settings.capacityDetails")));
    expect(screen.getByText(/Models\.dev/).closest("dd")?.textContent).toContain("80,000");
    expect(screen.getByText(i18n.t("settings.capacitySource_provider")).closest("dd")?.textContent).toContain("16,384");
    const saved = await submit();
    expect(saved.context_window_tokens_override).toBeUndefined();
    expect(saved.max_input_tokens_override).toBeUndefined();
  });

  it("edits and clears a display name independently of the model ID", async () => {
    const initial = { ...selection("OpenAI"), display_name: "Writer", model_name: "Team/Chat:Free" };
    const { submit } = renderForm("OpenAI", initial);
    const label = screen.getByRole<HTMLInputElement>("textbox", { name: i18n.t("settings.displayName") });
    expect(label.value).toBe("Writer");
    fireEvent.change(label, { target: { value: " Editor " } });
    expect(await submit()).toMatchObject({ display_name: "Editor", model_name: initial.model_name });
    fireEvent.change(label, { target: { value: "  " } });
    expect(await submit()).toMatchObject({ display_name: null, model_name: initial.model_name });
  });

  it("explains and submits the Chat Completions limit field for compatible models", async () => {
    const { submit } = renderForm("OpenAI Compatible");
    fireEvent.click(screen.getByText(i18n.t("settings.advancedRequestSettings")));
    expect(screen.getByText(i18n.t("settings.advancedCompatibleHelp"))).toBeTruthy();
    const extraParams = { chat_completions_output_limit_field: "max_tokens" };
    fireEvent.change(screen.getByRole("textbox", { name: i18n.t("settings.advancedParams") }), {
      target: { value: JSON.stringify(extraParams) },
    });
    expect((await submit()).extra_params).toEqual(extraParams);
  });

  it("keeps untouched fields omitted and sends null after clearing an override", async () => {
    const initial = {
      ...selection("OpenAI"),
      capacity: capacity(),
      context_window_tokens_override: 80_000,
    };
    const { submit } = renderForm("OpenAI", initial);
    const overrides = screen.getByText(i18n.t("settings.capacityOverrides"));
    expect(overrides.closest("details")?.open).toBe(false);
    fireEvent.click(overrides);
    const label = i18n.t("settings.capacityWindowOverride");
    const windowInput = screen.getByRole<HTMLInputElement>("textbox", { name: label });
    expect(windowInput.value).toBe("80000");
    expect((await submit()).context_window_tokens_override).toBeUndefined();
    fireEvent.click(screen.getByRole("button", { name: i18n.t("settings.capacityResetField", { field: label }) }));
    expect(windowInput.value).toBe("");
    expect(document.activeElement).toBe(windowInput);
    expect(screen.getByText(i18n.t("settings.capacityUnsaved"))).toBeTruthy();
    expect((await submit()).context_window_tokens_override).toBeNull();
    expect(screen.getByText("50,000")).toBeTruthy();
  });

  it("changes the displayed model immediately and ignores a late refresh for the prior identity", async () => {
    const initial = {
      ...selection("OpenAI"),
      capacity: capacity(),
      context_window_tokens_override: 80_000,
    };
    const other = {
      ...selection("Google"),
      id: 2,
      capacity: capacity({
        budget_semantics: "separate",
        context_window_tokens: null,
        max_input_tokens: 76_000,
        available_input_tokens: 66_000,
      }),
    };
    let resolveRefresh!: (response: ModelSelectionResponse) => void;
    const onRefreshCapacity = vi.fn(() => new Promise<ModelSelectionResponse>((resolve) => {
      resolveRefresh = resolve;
    }));
    const { submit } = renderForm("OpenAI", initial, { onRefreshCapacity, selections: [initial, other] });
    fireEvent.click(screen.getByRole("button", { name: i18n.t("settings.capacityRefresh") }));
    expect(onRefreshCapacity).toHaveBeenCalledWith(initial.id);
    chooseOption(screen.getByRole("combobox", { name: i18n.t("settings.modelProvider") }), "Google");
    fireEvent.click(screen.getByText(i18n.t("settings.capacityOverrides")));
    const independent = screen.getByRole("textbox", { name: i18n.t("settings.capacityInputOverride") });
    fireEvent.change(independent, { target: { value: "73000" } });
    expect(screen.getByText("66,000")).toBeTruthy();
    resolveRefresh({ ...initial, capacity: capacity({ available_input_tokens: 56_000 }) });
    await waitFor(() => {
      expect(screen.getByRole("button", { name: i18n.t("settings.capacityRefresh") })).toBeTruthy();
    });
    expect(screen.queryByText("56,000")).toBeNull();
    const saved = await submit();
    expect(saved.max_input_tokens_override).toBe(73_000);
    expect(saved.context_window_tokens_override).toBeUndefined();
    fireEvent.change(screen.getByRole("textbox", { name: i18n.t("catalog.modelId") }), { target: { value: "unsaved" } });
    expect(screen.queryByText("66,000")).toBeNull();
    expect(screen.getByText(i18n.t("settings.capacityAfterSave"))).toBeTruthy();
    expect((await submit()).max_input_tokens_override).toBeUndefined();
  });

  it("reveals and focuses invalid overrides on submission", async () => {
    const { submit, save, onSubmit } = renderForm("OpenAI");
    const overrides = screen.getByText(i18n.t("settings.capacityOverrides"));
    const disclosure = overrides.closest("details");
    fireEvent.click(overrides);
    const input = screen.getByRole<HTMLInputElement>("textbox", { name: i18n.t("settings.capacityWindowOverride") });
    fireEvent.change(input, { target: { value: "1e3" } });
    fireEvent.click(overrides);
    expect(disclosure?.open).toBe(false);
    fireEvent.click(save);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(disclosure?.open).toBe(true);
    expect(document.activeElement).toBe(input);
    expect(input.getAttribute("aria-invalid")).toBe("true");
    expect(screen.getByRole("alert").textContent).toBe(
      i18n.t("settings.capacityInvalidOverride", { max: formatLocaleNumber(maxCapacityOverride) }),
    );
    fireEvent.change(input, { target: { value: "1000" } });
    expect((await submit()).context_window_tokens_override).toBe(1000);
  });
});

describe.each(["en-US", "zh-CN"])("nullable thinking settings in %s", (locale) => {
  beforeEach(async () => { await i18n.changeLanguage(locale); });

  it.each(providers)("creates $provider models with no thinking settings by default", async ({ provider }) => {
    const { submit } = renderForm(provider);
    expect((await submit()).thinking).toBeNull();
  });

  const emptySettings: (ThinkingSettings | null | undefined)[] = [
    null, undefined, { type: "adaptive", value: null },
  ];
  it.each(emptySettings)("saves an existing empty setting %j as null", async (thinking) => {
    const { submit } = renderForm("Anthropic", selection("Anthropic", thinking));
    expect((await submit()).thinking).toBeNull();
  });

  it("saves a selected effort and clears it when returning to the provider default", async () => {
    const { submit } = renderForm("OpenAI");
    fireEvent.click(screen.getByText(i18n.t("settings.advancedRequestSettings")));
    const input = screen.getByRole("combobox", { name: i18n.t("settings.thinkingValue") });
    chooseOption(input, i18n.t("settings.thinkingValue_high"));
    expect((await submit()).thinking).toEqual({ type: "effort", value: "high" });
    chooseOption(input, i18n.t("settings.providerDefault"));
    expect((await submit()).thinking).toBeNull();
  });

  it.each([
    { provider: "OpenAI", type: "effort" as const, value: "none" },
    { provider: "DeepSeek", type: "deepseek" as const, value: "disabled" },
  ])("preserves the explicit $value setting for $provider", async ({ provider, type, value }) => {
    const thinking = { type, value };
    const { submit } = renderForm(provider, selection(provider, thinking));
    expect((await submit()).thinking).toEqual(thinking);
  });

  it("clears provider-specific thinking and API mode when changing providers", async () => {
    const initial = selection("OpenAI", { type: "effort", value: "high" });
    initial.api_mode = "responses";
    const { submit } = renderForm("OpenAI", initial);
    chooseOption(screen.getAllByRole("combobox")[0], "Anthropic");
    expect((await submit())).toMatchObject({ provider_name: "Anthropic", api_mode: "auto", thinking: null });
  });

  it("keeps the budget draft visible without requiring max tokens until a budget is entered", async () => {
    const { submit, form } = renderForm("Anthropic");
    fireEvent.click(screen.getByText(i18n.t("settings.advancedRequestSettings")));
    chooseOption(screen.getByRole("combobox", { name: i18n.t("settings.thinking") }), i18n.t("settings.thinkingType_budget"));
    const budget = screen.getByRole("spinbutton", { name: i18n.t("settings.thinkingBudget") });
    const maxTokens = screen.getByRole("spinbutton", { name: i18n.t("settings.maxTokens") }) as HTMLInputElement;
    expect(maxTokens.required).toBe(false);
    expect(form.checkValidity()).toBe(true);
    expect((await submit()).thinking).toBeNull();
    fireEvent.change(budget, { target: { value: "1024" } });
    expect(maxTokens.required).toBe(true);
    expect(form.checkValidity()).toBe(false);
    fireEvent.change(maxTokens, { target: { value: "4096" } });
    expect(form.checkValidity()).toBe(true);
    expect((await submit()).thinking).toEqual({ type: "budget", value: 1024, max_tokens: 4096 });
  });

  it.each([
    {
      provider: "Anthropic", budget: "2048", maxTokens: "",
      invalidLabel: "settings.maxTokens", correctedValue: "4096",
      expected: { type: "budget", value: 2048, max_tokens: 4096 },
    },
    {
      provider: "Google", budget: "-2", maxTokens: undefined,
      invalidLabel: "settings.thinkingBudget", correctedValue: "0",
      expected: { type: "budget", value: 0 },
    },
  ])("reveals invalid $provider settings after the advanced section is collapsed", async ({
    provider, budget, maxTokens, invalidLabel, correctedValue, expected,
  }) => {
    const { submit, onSubmit } = renderForm(provider);
    const summary = screen.getByText(i18n.t("settings.advancedRequestSettings"));
    fireEvent.click(summary);
    chooseOption(screen.getByRole("combobox", { name: i18n.t("settings.thinking") }), i18n.t("settings.thinkingType_budget"));
    fireEvent.change(screen.getByRole("spinbutton", { name: i18n.t("settings.thinkingBudget") }), {
      target: { value: budget },
    });
    if (maxTokens !== undefined) {
      fireEvent.change(screen.getByRole("spinbutton", { name: i18n.t("settings.maxTokens") }), {
        target: { value: maxTokens },
      });
    }
    const invalidInput = screen.getByRole("spinbutton", { name: i18n.t(invalidLabel) }) as HTMLInputElement;
    const advanced = summary.closest("details")!;
    fireEvent.click(summary);
    expect(advanced.open).toBe(false);

    fireEvent.click(screen.getByRole("button", { name: i18n.t("common.create") }));

    expect(advanced.open).toBe(true);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(invalidInput.validity.valid).toBe(false);
    fireEvent.change(invalidInput, { target: { value: correctedValue } });
    expect((await submit()).thinking).toEqual(expected);
  });

  it.each([0, -1, 1024])("preserves the Google budget %s", async (value) => {
    const { submit } = renderForm("Google");
    fireEvent.click(screen.getByText(i18n.t("settings.advancedRequestSettings")));
    chooseOption(screen.getByRole("combobox", { name: i18n.t("settings.thinking") }), i18n.t("settings.thinkingType_budget"));
    fireEvent.change(screen.getByRole("spinbutton", { name: i18n.t("settings.thinkingBudget") }), {
      target: { value: String(value) },
    });
    expect((await submit()).thinking).toEqual({ type: "budget", value });
  });

  it.each(["Google", "Anthropic"])("clears an existing %s budget", async (provider) => {
    const thinking: ThinkingSettings = { type: "budget", value: 1024 };
    if (provider === "Anthropic") thinking.max_tokens = 4096;
    const { submit, form } = renderForm(provider, selection(provider, thinking));
    fireEvent.click(screen.getByText(i18n.t("settings.advancedRequestSettings")));
    fireEvent.change(screen.getByRole("spinbutton", { name: i18n.t("settings.thinkingBudget") }), {
      target: { value: "" },
    });
    if (provider === "Anthropic") {
      const maxTokens = screen.getByRole("spinbutton", { name: i18n.t("settings.maxTokens") }) as HTMLInputElement;
      fireEvent.change(maxTokens, { target: { value: "" } });
      expect(maxTokens.required).toBe(false);
    }
    expect(form.checkValidity()).toBe(true);
    expect((await submit()).thinking).toBeNull();
  });
});
