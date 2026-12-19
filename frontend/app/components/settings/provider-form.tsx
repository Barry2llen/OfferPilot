import { ChevronDown } from "lucide-react";
import { useId, useState } from "react";
import { useTranslation } from "react-i18next";
import Button from "@/app/components/ui/button";
import { customProtocols, findBuiltInProvider } from "@/app/lib/provider-preset";
import { CatalogSelect } from "./model-catalog";
import ProviderPicker from "./provider-picker";
import type {
  ModelCatalog,
  ModelProviderCreate,
  ModelProviderResponse,
  ModelProviderUpdate,
} from "@/app/lib/api/types";

interface ProviderFormProps {
  catalog?: ModelCatalog | null;
  initial?: ModelProviderResponse;
  onSubmit: (data: ModelProviderCreate | ModelProviderUpdate) => Promise<void>;
  onCancel: () => void;
  submitting: boolean;
}

export default function ProviderForm({
  catalog,
  initial,
  onSubmit,
  onCancel,
  submitting,
}: ProviderFormProps) {
  const { t } = useTranslation();
  const [choice, setChoice] = useState<string>();
  const preset = catalog?.providers.find((entry) => entry.id === choice);
  const provider = preset?.provider ?? customProtocols.find((protocol) => protocol === (choice ?? initial?.provider));
  const [name, setName] = useState(initial?.name || "");
  const [baseUrl, setBaseUrl] = useState(initial?.base_url || "");
  const sameRoute = initial && provider === initial.provider && baseUrl === (initial.base_url ?? "");
  const builtIn = provider && findBuiltInProvider(
    sameRoute && !choice ? initial : { provider, base_url: baseUrl }, catalog
  );
  const selected = builtIn?.id ?? provider ?? "";
  const [apiKey, setApiKey] = useState("");
  const [clearKey, setClearKey] = useState(false);
  const [catalogId, setCatalogId] = useState(initial?.catalog_provider_id ?? "");
  const providerId = useId();
  const apiKeyHintId = useId();
  const showOpenAIKeyHint = provider === "OpenAI" || provider === "OpenAI Compatible";

  const isEdit = !!initial;
  const switchingService = initial?.has_api_key && !sameRoute;
  const needsKeyDecision = switchingService && !apiKey && !clearKey;

  const chooseProvider = (value: string) => {
    const next = catalog?.providers.find((entry) => entry.id === value);
    setChoice(value);
    setCatalogId(next?.id ?? "");
    setApiKey("");
    setClearKey(false);
    if (!isEdit && (!name || name === preset?.id)) setName(next?.id ?? "");
    if (next) setBaseUrl(next.base_url);
    else if (builtIn) setBaseUrl("");
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!provider || submitting || needsKeyDecision) return;

    const data: ModelProviderCreate | ModelProviderUpdate = isEdit
      ? {
          provider,
          base_url: baseUrl || null,
        }
      : {
          provider,
          name,
        };

    const preferredCatalog = sameRoute && !choice ? catalogId : builtIn?.id ?? catalogId;
    if (preferredCatalog !== (initial?.catalog_provider_id ?? "")) {
      data.catalog_provider_id = preferredCatalog || null;
    }

    if (!isEdit && baseUrl) {
      data.base_url = baseUrl;
    }

    if (isEdit) {
      if (clearKey) {
        data.api_key = null;
      } else if (apiKey) {
        data.api_key = apiKey;
      }
    } else if (apiKey) {
      data.api_key = apiKey;
    }

    await onSubmit(data);
  };

  return (
    <form onSubmit={handleSubmit} className="space-y-5">
      <div>
        <label htmlFor={providerId} className="block text-sm font-medium text-text-primary mb-1.5">
          {t("settings.provider")}
        </label>
        <ProviderPicker
          id={providerId}
          catalog={catalog}
          disabled={submitting}
          value={selected}
          onChange={chooseProvider}
        />
        {builtIn && (
          <p className="mt-1.5 text-xs text-text-muted">{t("catalog.presetHelp", { protocol: builtIn.provider })}</p>
        )}
        {initial && provider !== initial.provider && (
          <p className="mt-1.5 text-xs text-text-muted">{t("settings.providerTypeCompatibility")}</p>
        )}
      </div>

      <div>
        <label className="block text-sm font-medium text-text-primary mb-1.5">
          {t("settings.configName")}
        </label>
        <input
          type="text"
          aria-label={t("settings.configName")}
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={t("settings.configNamePlaceholder")}
          disabled={submitting || isEdit}
          required
          className="w-full rounded-xl border border-border-default px-3.5 py-2.5 text-sm bg-surface-primary disabled:opacity-50 disabled:bg-surface-secondary"
        />
        <p className="text-xs text-text-muted mt-1">
          {t("settings.configNameDescription")}
        </p>
      </div>

      <div>
        <label className="block text-sm font-medium text-text-primary mb-1.5">
          {t("settings.baseUrl")}
          <span className="text-text-muted font-normal ml-1">({t("settings.baseUrlOptional")})</span>
        </label>
        <input
          type="url"
          aria-label={t("settings.baseUrl")}
          disabled={submitting}
          value={baseUrl}
          onChange={(e) => {
            if (builtIn) setCatalogId(builtIn.id);
            setBaseUrl(e.target.value);
            setApiKey("");
          }}
          placeholder="https://api.example.com/v1"
          className="w-full rounded-xl border border-border-default px-3.5 py-2.5 text-sm bg-surface-primary"
        />
        <p className="text-xs text-text-muted mt-1">
          {t("settings.baseUrlDescription")}
        </p>
      </div>

      <div>
        <label className="block text-sm font-medium text-text-primary mb-1.5">
          {t("settings.apiKey")}
          <span className="text-text-muted font-normal ml-1">
            ({isEdit && !switchingService ? t("settings.apiKeyKeep") : t("settings.apiKeyOptional")})
          </span>
        </label>
        <input
          type="password"
          aria-label={t("settings.apiKey")}
          aria-describedby={showOpenAIKeyHint ? apiKeyHintId : undefined}
          disabled={submitting}
          value={apiKey}
          onChange={(e) => {
            setApiKey(e.target.value);
            if (e.target.value) {
              setClearKey(false);
            }
          }}
          placeholder={isEdit && !switchingService ? t("settings.apiKeyPlaceholder") : t("settings.apiKeyNewPlaceholder")}
          autoComplete="off"
          className="w-full rounded-xl border border-border-default px-3.5 py-2.5 text-sm bg-surface-primary"
        />
        {showOpenAIKeyHint && (
          <p id={apiKeyHintId} className="mt-1 text-xs text-text-muted">
            {t("settings.openaiApiKeyHint")}
          </p>
        )}
        {needsKeyDecision && (
          <p role="status" className="mt-2 text-xs text-warning-text">{t("catalog.switchKey")}</p>
        )}
        {isEdit && (
          <label className="flex items-center gap-2 mt-2 cursor-pointer">
            <input
              type="checkbox"
              checked={clearKey}
              onChange={(e) => setClearKey(e.target.checked)}
              disabled={!!apiKey}
              className="rounded"
            />
            <span className="text-xs text-text-muted">{t("settings.clearApiKey")}</span>
          </label>
        )}
      </div>

      {isEdit && catalog && !builtIn && (
        <details className="group rounded-xl border border-border-default px-3.5">
          <summary className="flex cursor-pointer list-none items-center gap-2 py-3 text-sm">
            <span className="shrink-0 font-medium">{t("catalog.default")}</span>
            <span className="ml-auto truncate text-text-secondary">
              {catalogId ? t(`catalog.platforms.${catalogId}`, { defaultValue: catalogId }) : t("catalog.none")}
            </span>
            <ChevronDown aria-hidden size={16} className="shrink-0 text-text-muted group-open:rotate-180" />
          </summary>
          <CatalogSelect catalog={catalog} value={catalogId} disabled={submitting}
            mode="default" onChange={setCatalogId} />
          <p className="my-2.5 text-xs leading-relaxed text-text-muted">{t("catalog.editHelp")}</p>
        </details>
      )}

      <div className="flex gap-3 pt-2">
        <Button type="submit" disabled={submitting || !name || !provider || needsKeyDecision} className="flex-1">
          {submitting ? t("common.saving") : isEdit ? t("settings.save") : t("common.create")}
        </Button>
        <Button
          type="button"
          variant="secondary"
          onClick={onCancel}
          disabled={submitting}
          className="flex-1"
        >
          {t("common.cancel")}
        </Button>
      </div>
    </form>
  );
}
