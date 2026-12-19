import type { ModelCatalog, ModelProviderResponse, Provider } from "./api/types";

export const customProtocols: Provider[] = ["OpenAI Compatible", "OpenAI", "Google", "Anthropic", "DeepSeek"];

// Only a built-in endpoint (including a native protocol's default) fixes the
// catalog. A gateway can retain the preset's icon and still change catalogs.
export function findBuiltInProvider(
  connection: Pick<ModelProviderResponse, "provider" | "base_url">,
  catalog?: ModelCatalog | null,
) {
  const address = connection.base_url?.trim().replace(/\/+$/, "");
  return catalog?.providers.find((entry) => entry.provider === connection.provider && (
    address ? entry.base_url.replace(/\/+$/, "") === address : connection.provider !== "OpenAI Compatible"
  ));
}

export function findProviderPreset(connection: ModelProviderResponse, catalog?: ModelCatalog | null) {
  return findBuiltInProvider(connection, catalog) ?? catalog?.providers.find((entry) =>
    entry.provider === connection.provider && entry.id === connection.catalog_provider_id
  );
}
