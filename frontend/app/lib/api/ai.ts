import { apiRequest, apiUrl } from "./client";
import { openSse, type SseEvent, type SseRequestOptions } from "./sse";
import type {
  ChatRun,
  ChatContextRequest,
  ChatContextResult,
  InputAnswer,
  AIChatHistoryListResponse,
  AIChatHistoryDetailResponse,
  AIChatResponse,
  AIChatStreamRequest,
} from "./types";

export const aiChatApi = {
  estimateContext: (threadId: string, body: ChatContextRequest, signal: AbortSignal) =>
    apiRequest<ChatContextResult>(`/ai/chats/${encodeURIComponent(threadId)}/context`, {
      method: "POST", body: JSON.stringify(body), signal,
    }),
  compact: (threadId: string, body: ChatContextRequest) =>
    apiRequest<ChatContextResult>(`/ai/chats/${encodeURIComponent(threadId)}/compact`, {
      method: "POST", body: JSON.stringify(body),
    }),
  createRun: (body: AIChatStreamRequest | FormData, key: string) =>
    apiRequest<ChatRun>("/ai/chat/runs", {
      method: "POST",
      headers: { "Idempotency-Key": key },
      body: body instanceof FormData ? body : JSON.stringify(body),
    }),
  listRuns: (threadId: string) =>
    apiRequest<ChatRun[]>(
      `/ai/chat/runs?thread_id=${encodeURIComponent(threadId)}`,
    ),
  answerInput: (runId: string, requestId: string, answer: InputAnswer) =>
    apiRequest<ChatRun>(`/ai/chat/runs/${runId}/inputs/${requestId}`, {
      method: "POST",
      body: JSON.stringify({ answer }),
    }),
  cancelRun: (runId: string) =>
    apiRequest<ChatRun>(`/ai/chat/runs/${runId}/cancel`, { method: "POST" }),
  runEvents: (
    runId: string,
    after: number,
    signal: AbortSignal,
    onOpen?: () => void,
  ) =>
    openSse({
      url: apiUrl(`/ai/chat/runs/${runId}/events?after=${after}`),
      method: "GET",
      signal,
      onOpen,
    }),
  listChats: (limit = 20, offset = 0) =>
    apiRequest<AIChatHistoryListResponse>(
      `/ai/chats?limit=${limit}&offset=${offset}`,
    ),

  getHistory: (threadId: string) =>
    apiRequest<AIChatHistoryDetailResponse>(`/ai/chats/${threadId}/history`),

  deleteChat: (threadId: string) =>
    apiRequest<void>(`/ai/chats/${threadId}`, { method: "DELETE" }),

  chat: (selectionId: number, prompt: string, threadId?: string) =>
    apiRequest<AIChatResponse>("/ai/chat", {
      method: "POST",
      body: JSON.stringify({
        selection_id: selectionId,
        prompt,
        thread_id: threadId ?? null,
      }),
    }),

  streamChat: (
    body: AIChatStreamRequest | FormData,
    options: SseRequestOptions = {},
  ): AsyncIterable<SseEvent> => {
    return openSse({
      url: apiUrl("/ai/chat/stream"),
      method: "POST",
      body,
      signal: options.signal,
      onOpen: options.onOpen,
    });
  },
};
