// ─── Provider Enum ───
export type Provider =
  "OpenAI" | "Google" | "Anthropic" | "DeepSeek" | "OpenAI Compatible";

// ─── Resumes ───
export interface ResumeListItem {
  id: number;
  file_path: string | null;
  upload_time: string;
  original_filename: string | null;
  media_type: string | null;
  has_file: boolean;
  preview_url: string | null;
  parse_status: ResumeParseStatus;
  parse_error: string | null;
  parsed_at: string | null;
  summary: string | null;
  section_count: number;
  fact_count: number;
}

export interface ResumeDetail {
  id: number;
  file_path: string | null;
  upload_time: string;
  original_filename: string | null;
  media_type: string | null;
  has_file: boolean;
  preview_url: string | null;
  parse_status: ResumeParseStatus;
  parse_error: string | null;
  parsed_at: string | null;
  summary: string | null;
  section_count: number;
  fact_count: number;
  raw_text: string;
  sections: ResumeSection[];
}

export type ResumeParseStatus = "unparsed" | "processing" | "parsed" | "failed";

export interface ResumeFact {
  fact_type: string;
  text: string;
  evidence: string;
  keywords: string[];
}

export interface ResumeSection {
  title: string;
  content: string;
  facts: ResumeFact[];
}

// ─── Job Descriptions ───
export type JobDescriptionAnalysisStatus = "processing" | "parsed" | "failed";

export interface JobDescriptionAnalysisListItem {
  id: number;
  status: JobDescriptionAnalysisStatus;
  source_url: string | null;
  source_image_file_ids: string[];
  summary: string | null;
  error_message: string | null;
  model_selection_id: number | null;
  job_title: string | null;
  company_name: string | null;
  primary_location: string | null;
  block_count: number;
  fact_count: number;
  created_at: string;
  updated_at: string;
  completed_at: string | null;
}

export interface JobDescriptionAnalysisDetail extends JobDescriptionAnalysisListItem {
  raw_text: string;
  result: JobDescriptionResult | null;
}

export interface JobDescriptionResult {
  raw_text: string;
  source_url: string | null;
  company_name: string | null;
  company_industry: string | null;
  company_size: string | null;
  job_title: string;
  job_level: string | null;
  job_family: string | null;
  primary_location: string | null;
  locations: string[];
  remote_policy_raw: string | null;
  employment_type_raw: string | null;
  experience_raw: string | null;
  years_experience_min: number | null;
  years_experience_max: number | null;
  education_raw: string | null;
  education_min_rank: number | null;
  major_requirement: string | null;
  salary: JobDescriptionSalary | null;
  benefits: string[];
  blocks: JobDescriptionBlock[];
}

export interface JobDescriptionSalary {
  raw: string;
  min_monthly: number | null;
  max_monthly: number | null;
  months_per_year: number | null;
  currency: string | null;
}

export interface JobDescriptionBlock {
  block_type: string;
  title: string;
  content: string;
  facts: JobDescriptionFact[];
}

export interface JobDescriptionFact {
  fact_type: string;
  custom_fact_type: string | null;
  importance: string;
  text: string;
  evidence: string;
  keywords: string[];
}

// ─── Model Providers ───
export interface ModelProviderResponse {
  builtin_provider_id?: string | null;
  catalog_provider_id?: string | null;
  provider: Provider | string;
  name: string;
  base_url: string | null;
  has_api_key: boolean;
}

export interface ModelProviderCreate {
  catalog_provider_id?: string | null;
  provider: Provider;
  name: string;
  base_url?: string | null;
  api_key?: string | null;
}

export interface ModelProviderUpdate {
  catalog_provider_id?: string | null;
  provider?: Provider | null;
  base_url?: string | null;
  api_key?: string | null;
}

export interface CatalogModel {
  id: string;
  name: string;
  release_date?: string | null;
  status: string | null;
  input_modalities: string[] | null;
  output_modalities: string[] | null;
  context: number | null;
  input_limit: number | null;
  output_limit: number | null;
  tool_call: boolean | null;
  reasoning: boolean | null;
  cost: { input: number | null; output: number | null; [key: string]: unknown } | null;
}

export interface CatalogProvider {
  id: string;
  provider: Provider;
  base_url: string;
  models: CatalogModel[];
}

export interface ModelCatalog {
  source: string;
  price_unit: "USD/1M tokens";
  version: string | null;
  fetched_at: string | null;
  checked_at: string | null;
  origin: "bundled" | "cache" | "previous" | "unavailable";
  auto_update: boolean;
  providers: CatalogProvider[];
}

// ─── Model Selections ───
export type ThinkingType = "effort" | "level" | "budget" | "deepseek" | "adaptive";
export interface ThinkingSettings {
  type: ThinkingType;
  value: string | number | null;
  max_tokens?: number | null;
}
export type ApiMode = "auto" | "responses" | "chat_completions";
export interface CatalogLink {
  provider_id: string;
  model_id: string;
}

export interface DiscoveryRequest {
  extra_params: Record<string, unknown>;
}

export interface DiscoveryResult {
  status: "complete" | "partial" | "unsupported" | "unavailable";
  models: {
    id: string;
    name: string | null;
    context_window_tokens?: number;
    features?: Omit<ModelMetadata, "sources">;
  }[];
}

export interface ModelMetadata {
  image_input: boolean | null;
  audio_input: boolean | null;
  video_input: boolean | null;
  reasoning: boolean | null;
  tool_call: boolean | null;
  prices: Record<string, { value: unknown; unit: string }>;
  sources: Record<string, { kind: "provider" | "catalog"; updated_at: string | null }>;
}

export interface ModelCapacityOverrides {
  context_window_tokens_override?: number | null;
  max_input_tokens_override?: number | null;
  max_output_tokens_override?: number | null;
}
export type CapacityOverrideKey = keyof ModelCapacityOverrides;

export type ModelCapacityField = "context_window_tokens" | "max_input_tokens" | "max_output_tokens";
export interface ModelCapacity {
  context_window_tokens: number | null;
  max_input_tokens: number | null;
  max_output_tokens: number | null;
  budget_semantics: "shared" | "separate" | "unknown";
  sources: Partial<Record<ModelCapacityField | "budget_semantics", {
    kind: "override" | "legacy" | "provider" | "catalog";
    updated_at: string | null;
  }>>;
  discovery_status: "not_checked" | "unsupported" | "available" | "id_only" | "unavailable";
  last_checked_at: string | null;
  uses_stale_cache: boolean;
  fallback_context_window_tokens: number | null;
  available_input_tokens: number | null;
  trigger_input_tokens?: number | null;
  budget_error: string | null;
}

export interface ModelSelectionResponse extends ModelCapacityOverrides {
  catalog_model?: CatalogLink | null;
  id: number;
  provider: ModelProviderResponse;
  model_name: string;
  display_name?: string | null;
  /** Legacy response field. Input capabilities come from metadata. */
  supports_image_input?: boolean;
  context_window_tokens: number;
  capacity?: ModelCapacity;
  metadata?: ModelMetadata;
  api_mode?: ApiMode;
  thinking?: ThinkingSettings | null;
  extra_params?: Record<string, unknown>;
}

export interface ModelSelectionCreate extends ModelCapacityOverrides {
  catalog_model?: CatalogLink | null;
  provider_name: string;
  model_name: string;
  display_name?: string | null;
  api_mode?: ApiMode;
  thinking?: ThinkingSettings | null;
  extra_params?: Record<string, unknown>;
}

export interface ModelSelectionUpdate extends ModelCapacityOverrides {
  catalog_model?: CatalogLink | null;
  provider_name?: string | null;
  model_name?: string | null;
  display_name?: string | null;
  api_mode?: ApiMode;
  thinking?: ThinkingSettings | null;
  extra_params?: Record<string, unknown>;
}

// ─── Context Compaction Settings ───
export interface ContextCompactionSettingsResponse {
  enabled: boolean;
  historical_tool_results: boolean;
  historical_attachments: boolean;
  current_turn: boolean;
  auto_compact: boolean;
  summary_repair: boolean;
  model_selection_id: number | null;
}

export type ContextCompactionSettingsUpdate = Partial<
  Omit<ContextCompactionSettingsResponse, "enabled">
>;

// ─── Chat Files ───
export interface ChatAttachmentRef {
  file_id: string;
  original_filename: string;
  media_type: string | null;
  injection_mode: string;
}

export interface ChatFileListItem {
  id: string;
  original_filename: string;
  media_type: string | null;
  size_bytes: number;
  created_at: string;
  reference_count: number;
  raw_url: string;
}

export type ChatFileDetail = ChatFileListItem;

export interface ChatTextPreview {
  text: string;
}

// ─── AI Chat ───
export type AnalysisResourceType = "resume" | "job_description";

export interface AnalysisToolResult {
  resource_type?: AnalysisResourceType;
  resource_id?: number;
  job_id?: string;
  status: "processing" | "parsed" | "failed";
  error?: string;
  detail?: ResumeDetail | JobDescriptionAnalysisDetail;
}

export interface AnalysisToolProgressEvent {
  tool_call_id: string;
  tool_name: "analyze_resume" | "analyze_job_description";
  resource_type: AnalysisResourceType;
  resource_id: number;
  job_id: string;
  event_id: number;
  event: string;
  progress?: number;
  message?: string;
  detail?: string;
}

export interface AIChatHistorySummary {
  thread_id: string;
  title: string;
  last_message_preview: string;
  message_count: number;
  attachment_count: number;
  requires_image_input: boolean;
  context_compacted: boolean;
  updated_at: string;
}

export interface AIChatHistoryListResponse {
  items: AIChatHistorySummary[];
  limit: number;
  offset: number;
}

/** Web tool summaries shared by live events and chat history. */
export interface WebSource {
  url: string;
  title?: string;
  favicon?: string;
  error?: "fetch_failed" | "no_content";
  http_status?: number;
  tag?: string;
}

export interface AIChatHistoryMessage {
  id?: string | null;
  role: string;
  type: string;
  content: string | unknown;
  attachments?: ChatAttachmentRef[] | null;
  reasoning?: string | null;
  reasoning_duration_ms?: number | null;
  name?: string | null;
  tool_call_id?: string | null;
  status?: string | null;
}

export interface AIChatHistoryDetailResponse {
  thread_id: string;
  title: string;
  last_message_preview: string;
  message_count: number;
  attachment_count: number;
  requires_image_input: boolean;
  context_compacted: boolean;
  updated_at: string;
  messages: AIChatHistoryMessage[];
}

export interface AIChatRequest {
  selection_id: number;
  prompt?: string | null;
  thread_id?: string | null;
  file_ids?: string[];
}

export interface AIChatResponse {
  thread_id: string;
  content: string | unknown[];
}

export type AIChatCommandType = "prompt" | "continue" | "retry" | "query";
export type QueryChoice =
  "firstChoice" | "secondChoice" | "thirdChoice" | "other";

export interface AIChatCommand {
  type: AIChatCommandType;
  prompt?: string | null;
  choice?: QueryChoice | null;
  note?: string | null;
}

export interface ChatContextResult {
  thread_id: string;
  changed: boolean;
  available_input_tokens: number;
  trigger_input_tokens: number;
  auto_compact_enabled?: boolean;
  before_tokens: number;
  after_tokens: number;
  revision: number;
}

export type ChatContextRequest = Pick<AIChatStreamRequest, "selection_id" | "thinking_override">;

export interface AIChatStreamRequest {
  selection_id: number;
  prompt?: string | null;
  thread_id?: string | null;
  file_ids?: string[];
  command?: AIChatCommand | null;
  thinking_override?: { value: string | number | null } | null;
}

// ─── Agent Status ───
export type AgentStatus =
  | "idle"
  | "generating"
  | "compacting"
  | "tool_calling"
  | "waiting_input"
  | "interrupted"
  | "error";

// ─── Validation Error ───
export interface ValidationError {
  loc: (string | number)[];
  msg: string;
  type: string;
}
export type ChatRunStatus =
  | "queued"
  | "running"
  | "waiting_input"
  | "completed"
  | "failed"
  | "cancelled"
  | "interrupted";
export interface QueryOption {
  id: string;
  label: string;
  description: string;
}
export type QuerySelectionMode = "single" | "multiple";
export interface QueryAnswer {
  selected_option_ids: string[];
  free_text?: string | null;
  note?: string | null;
}
interface PendingInputIdentity {
  request_id: string;
  run_id: string;
  thread_id: string;
  tool_call_id: string | null;
  source?: string;
}
export interface PendingErrorInput extends PendingInputIdentity {
  type: "error";
  message?: string | null;
}
export interface PendingQueryInput extends PendingInputIdentity {
  type: "query";
  question: string;
  selection_mode: QuerySelectionMode;
  options: QueryOption[];
}
export interface PendingPermissionInput extends PendingInputIdentity {
  type: "permission";
  tool_call_id: string;
  tool_name: string;
  reason: string;
  parameters: Record<string, unknown>;
}
export type PendingInput = PendingQueryInput | PendingErrorInput | PendingPermissionInput;
export interface ChatRun {
  run_id: string;
  thread_id: string;
  status: ChatRunStatus;
  sequence: number;
  prompt: string;
  selection_id: number;
  message_id: string;
  detail: string | null;
  pending_inputs: PendingInput[];
  last_event_id: number;
  requires_image_input: boolean;
  resolved_attachments: ChatAttachmentRef[];
}

export type ConnectionState = "connected" | "reconnecting" | "idle";
export type InputAnswer =
  | QueryAnswer
  | { type: "permission"; decision: "approve" | "deny" }
  | { type: "retry" };
