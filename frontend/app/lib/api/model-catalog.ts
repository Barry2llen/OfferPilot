import { apiRequest } from "./client";
import type { ModelCatalog } from "./types";

export const modelCatalogApi = {
  read: () => apiRequest<ModelCatalog>("/model-catalog"),
  refresh: () => apiRequest<ModelCatalog>("/model-catalog/refresh", { method: "POST" }),
};
