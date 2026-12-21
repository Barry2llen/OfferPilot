import { Check } from "lucide-react";
import { Fragment, useMemo } from "react";
import { useTranslation } from "react-i18next";
import CatalogBrowser from "./catalog-browser";
import Select, { type SelectOption } from "@/app/components/ui/select";
import type { ModelCatalog } from "@/app/lib/api/types";
import { customProtocols } from "@/app/lib/provider-preset";
import ProviderIcon from "./provider-icon";

interface ProviderPickerProps {
  id: string;
  catalog?: ModelCatalog | null;
  value: string;
  onChange: (value: string) => void;
  disabled: boolean;
}

interface ProviderOption extends SelectOption {
  sortName: string;
  keywords: string;
  domain?: string;
}

const aliases: Record<string, string> = {
  openai: "ChatGPT GPT",
  anthropic: "Claude",
  google: "谷歌",
  deepseek: "深度求索",
  alibaba: "Qwen 通义千问 阿里云 百炼 Bailian DashScope",
  moonshotai: "Kimi 月之暗面",
  zhipuai: "GLM Z.AI",
  zai: "GLM 智谱 Zhipu",
  siliconflow: "硅基流动",
};

function normalize(value: string) {
  return value.normalize("NFKC").toLowerCase().replace(/[\s._-]+/g, "");
}

export default function ProviderPicker({ id, catalog, value, onChange, disabled }: ProviderPickerProps) {
  const { t } = useTranslation();
  const options = useMemo<ProviderOption[]>(() => [
    ...(catalog?.providers ?? []).map((entry) => {
      const key = `catalog.platforms.${entry.id}`;
      const english = t(key, { lng: "en-US", defaultValue: entry.id });
      const chinese = t(key, { lng: "zh-CN", defaultValue: entry.id });
      const domain = new URL(entry.base_url).hostname;
      return {
        value: entry.id,
        label: t(key, { defaultValue: entry.id }),
        group: t("catalog.builtIn"),
        icon: <ProviderIcon id={entry.id} size={20} />,
        domain,
        sortName: english,
        keywords: [entry.id, english, chinese, domain, aliases[entry.id.replace(/-cn$/, "")] ?? ""]
          .map(normalize).join(" "),
      };
    }),
    ...customProtocols.map((protocol) => ({
      value: protocol,
      label: t("catalog.customProtocol", { protocol }),
      group: t("catalog.custom"),
      icon: <ProviderIcon size={20} />,
      sortName: protocol,
      keywords: normalize(`Custom 自定义 ${protocol}`),
    })),
  ], [catalog, t]);

  function search(query: string) {
    const filter = normalize(query);
    return options.filter((option) => option.keywords.includes(filter))
      .sort((a, b) => Number(!a.domain) - Number(!b.domain) || a.sortName.localeCompare(b.sortName, "en"));
  }

  return (
    <div className="flex items-center gap-2">
      <Select
        id={id}
        placeholder={t("catalog.choose")}
        disabled={disabled}
        value={value}
        onChange={onChange}
        className="flex-1"
        triggerClassName="h-10 rounded-xl px-3.5"
        menuClassName="!w-full !max-w-full !max-h-[clamp(12rem,100dvh-14rem,36.5rem)]"
        options={options}
      />
      <CatalogBrowser
        kind="providers"
        search={search}
        disabled={disabled}
        onSelect={(option) => { if (option.value !== value) onChange(option.value); }}
      >
        {(results, optionProps) => results.map((option, index) => {
          const previous = results[index - 1];
          const letter = option.sortName[0].toUpperCase();
          const first = option.group !== previous?.group;
          const selected = value === option.value;
          return (
            <Fragment key={option.value}>
              {first && (
                <div role="presentation" className="mb-2 flex items-center justify-between text-xs font-semibold text-text-muted not-first:mt-4 not-first:border-t not-first:border-border-light not-first:pt-4">
                  <span>{option.group}</span>
                  <span>{t("catalog.alphabetical")}</span>
                </div>
              )}
              <div
                {...optionProps(index)}
                aria-label={option.label}
                aria-selected={selected}
                className="flex min-h-12 cursor-pointer items-center gap-3 rounded-xl py-2 pr-2 text-sm transition-colors hover:bg-surface-secondary data-[active=true]:bg-surface-secondary"
              >
                <span aria-hidden className="w-5 shrink-0 text-center text-xs font-semibold text-text-muted">
                  {(first || previous.sortName[0].toUpperCase() !== letter) && letter}
                </span>
                {option.icon}
                <span className="min-w-0 flex-1 sm:flex sm:items-center sm:justify-between sm:gap-2">
                  <span className="block font-medium wrap-anywhere">{option.label}</span>
                  {option.domain && <span className="block truncate text-xs text-text-muted">{option.domain}</span>}
                </span>
                <Check size={16} aria-hidden className={`shrink-0 ${selected ? "" : "invisible"}`} />
              </div>
            </Fragment>
          );
        })}
      </CatalogBrowser>
    </div>
  );
}
