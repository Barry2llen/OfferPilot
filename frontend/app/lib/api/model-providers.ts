import { apiRequest } from "./client";
import type {
  ApiMode,
  DiscoveryRequest,
  DiscoveryResult,
  ModelProviderResponse,
  ModelProviderCreate,
  ModelProviderUpdate,
} from "./types";

export const modelProvidersApi = {
  list: () => apiRequest<ModelProviderResponse[]>("/model-providers"),

  discover: (name: string, mode: ApiMode, signal: AbortSignal, data: DiscoveryRequest) => {
    const query = new URLSearchParams({ provider_name: name, api_mode: mode });
    return apiRequest<DiscoveryResult>(`/model-providers/discover?${query}`, {
      method: "POST",
      signal,
      body: JSON.stringify(data),
    });
  },

  get: (name: string) =>
    apiRequest<ModelProviderResponse>(`/model-providers/${name}`),

  create: (data: ModelProviderCreate) =>
    apiRequest<ModelProviderResponse>("/model-providers", {
      method: "POST",
      body: JSON.stringify(data),
    }),

  update: (name: string, data: ModelProviderUpdate) =>
    apiRequest<ModelProviderResponse>(`/model-providers/${name}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),

  delete: (name: string) =>
    apiRequest<void>(`/model-providers/${name}`, { method: "DELETE" }),
};
