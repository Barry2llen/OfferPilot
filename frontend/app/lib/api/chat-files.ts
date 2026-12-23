import { apiRequest, apiUrl, localeHeaders } from "./client";
import type { ChatFileDetail, ChatFileListItem, ChatTextPreview } from "./types";

export const chatFilesApi = {
  list: () => apiRequest<ChatFileListItem[]>("/ai/files"),

  get: (fileId: string) => apiRequest<ChatFileDetail>(`/ai/files/${fileId}`),

  threadRawUrl: (threadId: string | null) => (fileId: string, mode: string) => {
    const url = chatFilesApi.rawUrl(fileId);
    return mode === "paste" && threadId
      ? url + "?thread_id=" + encodeURIComponent(threadId)
      : url;
  },

  async readPastedText(url: string, signal: AbortSignal) {
    const response = await fetch(url, { signal, headers: localeHeaders(), cache: "no-store" });
    if (!response.ok) throw new Error(response.statusText);
    return response.text();
  },

  async readLibraryText(fileId: string, signal: AbortSignal) {
    const preview = await apiRequest<ChatTextPreview>(
      `/ai/files/${encodeURIComponent(fileId)}/text`,
      { signal },
    );
    return preview.text;
  },

  rawUrl: (fileId: string) => apiUrl(`/ai/files/${fileId}/raw`),
};

export const CHAT_TEXT_EXTENSIONS = [
  ".txt",
  ".md",
  ".json",
  ".csv",
  ".yaml",
  ".yml",
  ".xml",
  ".html",
  ".htm",
  ".log",
  ".ini",
  ".conf",
  ".py",
  ".js",
  ".ts",
  ".tsx",
  ".jsx",
  ".java",
  ".go",
  ".rs",
  ".sh",
  ".sql",
];

export const CHAT_BINARY_EXTENSIONS = [
  ".pdf",
  ".docx",
  ".png",
  ".jpg",
  ".jpeg",
];

export const CHAT_AUDIO = [".mp3", ".wav", ".m4a", ".ogg", ".flac"];
export const CHAT_VIDEO = [".mp4", ".webm", ".mov", ".mkv"];

export function mediaKind(name: string) {
  const ext = "." + name.split(".").pop()?.toLowerCase();
  if (CHAT_AUDIO.includes(ext)) return "audio";
  if (CHAT_VIDEO.includes(ext)) return "video";
  return null;
}

export const CHAT_ATTACHMENT_EXTENSIONS = [
  ...CHAT_TEXT_EXTENSIONS,
  ...CHAT_BINARY_EXTENSIONS,
  ...CHAT_AUDIO,
  ...CHAT_VIDEO,
];

export const CHAT_ATTACHMENT_ACCEPT = CHAT_ATTACHMENT_EXTENSIONS.join(",");

export function isChatTextAttachment(filename: string): boolean {
  return CHAT_TEXT_EXTENSIONS.includes("." + filename.split(".").pop()?.toLowerCase());
}

export function isSupportedChatAttachment(file: File): boolean {
  const ext = `.${file.name.split(".").pop()?.toLowerCase() ?? ""}`;
  return CHAT_ATTACHMENT_EXTENSIONS.includes(ext);
}
