import { apiRequest } from "./client";
import type {
  ModelSelectionResponse,
  ModelSelectionCreate,
  ModelSelectionUpdate,
} from "./types";

export const capacityOverrideKeys = ["context_window_tokens_override", "max_input_tokens_override", "max_output_tokens_override"] as const;
export const maxCapacityOverride = 2_147_483_647;

export const modelSelectionsApi = {
  list: () => apiRequest<ModelSelectionResponse[]>("/model-selections"),

  get: (id: number) =>
    apiRequest<ModelSelectionResponse>(`/model-selections/${id}`),

  refreshCapacity: (id: number) =>
    apiRequest<ModelSelectionResponse>(`/model-selections/${id}/capacity/refresh`, { method: "POST" }),

  create: (data: ModelSelectionCreate) =>
    apiRequest<ModelSelectionResponse>("/model-selections", {
      method: "POST",
      body: JSON.stringify(data),
    }),

  update: (id: number, data: ModelSelectionUpdate) =>
    apiRequest<ModelSelectionResponse>(`/model-selections/${id}`, {
      method: "PUT",
      body: JSON.stringify(data),
    }),

  delete: (id: number) =>
    apiRequest<void>(`/model-selections/${id}`, { method: "DELETE" }),
};
