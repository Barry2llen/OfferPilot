import type { ModelCatalog, ModelProviderResponse, Provider } from "./api/types";

export const customProtocols: Provider[] = ["OpenAI Compatible", "OpenAI", "Google", "Anthropic", "DeepSeek"];

// The server resolves saved routes, including environment overrides. Only
// match an explicit address locally for drafts and older API responses.
export function findBuiltInProvider(
  connection: Pick<ModelProviderResponse, "provider" | "base_url" | "builtin_provider_id">,
  catalog?: ModelCatalog | null,
) {
  if (connection.builtin_provider_id !== undefined) {
    return catalog?.providers.find((entry) =>
      entry.provider === connection.provider && entry.id === connection.builtin_provider_id
    );
  }
  const address = connection.base_url?.trim().replace(/\/+$/, "");
  if (!address) return undefined;
  return catalog?.providers.find((entry) => entry.provider === connection.provider && (
    entry.base_url.replace(/\/+$/, "") === address ||
    (entry.id === "deepseek" && entry.base_url === `${address}/v1`)
  ));
}

// A gateway's search preference can supply an icon, never the selected route.
export function providerIconId(connection: ModelProviderResponse, catalog?: ModelCatalog | null) {
  return findBuiltInProvider(connection, catalog)?.id ?? catalog?.providers.find((entry) =>
    entry.provider === connection.provider && entry.id === connection.catalog_provider_id
  )?.id ?? connection.provider;
}
