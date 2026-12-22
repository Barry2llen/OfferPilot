import { ArrowUp, FolderOpen, Plus, RotateCcw, Square, TriangleAlert, Upload, X } from "lucide-react";
import { useState, useRef, useEffect, useLayoutEffect, useCallback, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { formatLocaleNumber } from "@/app/lib/i18n";
import { needsPasteAttachment } from "@/app/lib/chat/paste";
import AttachmentViewer from "./attachment-viewer";
import FormDrawer from "@/app/components/ui/form-drawer";
import { useMediaQuery } from "@/app/hooks/use-media-query";
import { useDismiss } from "@/app/hooks/use-dismiss";
import Button from "@/app/components/ui/button";
import { useToast } from "@/app/components/ui/toast";
import ChatAttachmentCard, {
  isAttachmentImage,
} from "@/app/components/chat/chat-attachment-card";
import {
  chatFilesApi,
  CHAT_ATTACHMENT_ACCEPT,
  isSupportedChatAttachment,
  mediaKind,
} from "@/app/lib/api/chat-files";

import type {
  ChatFileListItem,
} from "@/app/lib/api/types";
import type { ChatAttachmentItem } from "@/app/lib/chat/types";

interface ReadyUpload {
  key: string;
  file: File;
  previewUrl?: string;
  /** Undefined for manual uploads, null until a new conversation gets an ID. */
  pasteThread?: string | null;
}

function asDraftAttachment(item: ReadyUpload): ChatAttachmentItem {
  return {
    fileId: null,
    originalFilename: item.file.name,
    mediaType: item.file.type || null,
    injectionMode: item.pasteThread !== undefined ? "paste" : null,
    pending: true,
    previewUrl: item.previewUrl,
    sizeBytes: item.file.size,
  };
}

interface FailedPaste {
  key: string;
  file: null;
  pasteThread: string | null;
  name: string;
  text: string;
}

type LocalUploadItem = ReadyUpload | FailedPaste;

export interface ChatComposerPayload {
  prompt: string;
  localFiles: File[];
  pastedFileIndices: number[];
  fileIds: string[];
  draftAttachments: ChatAttachmentItem[];
}

interface ChatInputProps {
  threadId?: string | null;
  assignedThreadId?: string;
  onSend: (payload: ChatComposerPayload, onAccepted: () => void) => void;
  onStop: () => void;
  onCompact?: () => boolean;
  contextIndicator?: ReactNode;
  isStreaming: boolean;
  disabled: boolean;
  disabledMessage?: string;
  submitting?: boolean;
  warningMessage?: string | null;
  /** Controls rendered before the send button, e.g. the thinking intensity picker. */
  trailing?: ReactNode;
  /** Changing this value clears the draft and attachments and focuses the input (new chat). */
  resetSignal?: number;
}

/** Textarea height (40px) plus slack; anything taller means the draft wrapped. */
const SINGLE_LINE_MAX_HEIGHT = 44;
const TEXTAREA_MAX_HEIGHT = 200;

export default function ChatInput({
  threadId = null,
  assignedThreadId,
  onSend,
  onStop,
  onCompact,
  contextIndicator,
  isStreaming,
  disabled,
  disabledMessage,
  submitting = false,
  warningMessage = null,
  trailing,
  resetSignal = 0,
}: ChatInputProps) {
  const hasTouchInput = useMediaQuery("(pointer: coarse) and (hover: none)");
  const touchShortcuts = hasTouchInput && !window.offerPilotRuntime?.platform;
  const { addToast } = useToast();
  const { t } = useTranslation();
  const [input, setInput] = useState("");
  const [pickerOpen, setPickerOpen] = useState(false);
  const [pickerLoading, setPickerLoading] = useState(false);
  const [pickerError, setPickerError] = useState<string | null>(null);
  const [pickerQuery, setPickerQuery] = useState("");
  const [libraryFiles, setLibraryFiles] = useState<ChatFileListItem[]>([]);
  const [selectedLibraryFiles, setSelectedLibraryFiles] = useState<
    ChatFileListItem[]
  >([]);
  const [uploads, setUploads] = useState<LocalUploadItem[]>([]);
  const localUploads = uploads.filter((item) =>
    item.pasteThread === undefined || item.pasteThread === threadId,
  );
  const [attachmentMenuOpen, setAttachmentMenuOpen] = useState(false);
  const [wrapped, setWrapped] = useState(false);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const attachmentMenuRef = useRef<HTMLDivElement>(null);
  const uploadIdRef = useRef(0);
  const pasteIdRef = useRef(0);
  const previewUrls = useRef(new Set<string>());
  const [preview, setPreview] = useState<File | null>(null);
  const readyUploads = localUploads.filter((item) => item.file !== null);
  const lastResetSignal = useRef(resetSignal);
  const hasDraftAttachments =
    selectedLibraryFiles.length > 0 || localUploads.length > 0;

  const resizeTextarea = useCallback(() => {
    const textarea = textareaRef.current;
    if (!textarea) return;
    textarea.style.height = "auto";
    const height = Math.min(textarea.scrollHeight, TEXTAREA_MAX_HEIGHT);
    textarea.style.height = `${height}px`;
    // Once a draft wraps it keeps the two-row layout until cleared, so the width change cannot flip it back and forth.
    setWrapped((current) => (textarea.value ? current || height > SINGLE_LINE_MAX_HEIGHT : false));
  }, []);

  useLayoutEffect(() => {
    resizeTextarea();
  }, [input, hasDraftAttachments, resizeTextarea]);

  useLayoutEffect(() => {
    const textarea = textareaRef.current;
    if (!textarea) return;
    if (typeof ResizeObserver === "undefined") {
      window.addEventListener("resize", resizeTextarea);
      return () => window.removeEventListener("resize", resizeTextarea);
    }
    let previousWidth: number | undefined;
    const observer = new ResizeObserver(([entry]) => {
      if (!entry || entry.contentRect.width === previousWidth) return;
      previousWidth = entry.contentRect.width;
      resizeTextarea();
    });
    observer.observe(textarea);
    return () => observer.disconnect();
  }, [resizeTextarea]);

  useDismiss(attachmentMenuRef, attachmentMenuOpen, () => setAttachmentMenuOpen(false));

  // Bind pastes added during the first request, even if history was opened meanwhile.
  useLayoutEffect(() => {
    if (assignedThreadId) {
      setUploads((current) => current.map((item) =>
        item.pasteThread === null ? { ...item, pasteThread: assignedThreadId } : item,
      ));
    }
  }, [assignedThreadId]);

  useEffect(() => {
    const urls = previewUrls.current;
    return () => urls.forEach((url) => URL.revokeObjectURL(url));
  }, []);

  useEffect(() => {
    const retained = new Set(uploads.map((item) => item.file && item.previewUrl));
    for (const url of previewUrls.current) {
      if (!retained.has(url)) {
        URL.revokeObjectURL(url);
        previewUrls.current.delete(url);
      }
    }
  }, [uploads]);

  useEffect(() => {
    if (resetSignal === lastResetSignal.current) return;
    lastResetSignal.current = resetSignal;
    setInput("");
    setPreview(null);
    setSelectedLibraryFiles([]);
    setUploads((current) => current.filter((item) => item.pasteThread != null));
    setAttachmentMenuOpen(false);
    textareaRef.current?.focus();
  }, [resetSignal]);

  const buildDraftAttachments = (): ChatAttachmentItem[] => [
    ...selectedLibraryFiles.map((file) => ({
      fileId: file.id,
      originalFilename: file.original_filename,
      mediaType: file.media_type,
      injectionMode: null,
      pending: false,
      rawUrl: chatFilesApi.rawUrl(file.id),
      sizeBytes: file.size_bytes,
    })),
    ...readyUploads.map(asDraftAttachment),
  ];

  const canSend = Boolean(input.trim() || hasDraftAttachments)
    && !disabled && !submitting && readyUploads.length === localUploads.length;

  const handleSend = () => {
    if (!canSend) return;
    const trimmed = input.trim();
    if (trimmed === "/compact") {
      if (onCompact?.()) setInput("");
      return;
    }
    onSend(
      {
        prompt: input,
        localFiles: readyUploads.map((item) => item.file),
        pastedFileIndices: readyUploads.flatMap((item, index) => item.pasteThread !== undefined ? [index] : []),
        fileIds: selectedLibraryFiles.map((file) => file.id),
        draftAttachments: buildDraftAttachments(),
      },
      () => {
        const sentKeys = new Set(readyUploads.map((item) => item.key));
        setUploads((current) => current.filter((item) => !sentKeys.has(item.key)));
        if (lastResetSignal.current !== resetSignal) return;
        setInput((current) => (current === input ? "" : current));
        const sentIds = new Set(selectedLibraryFiles.map((file) => file.id));
        setSelectedLibraryFiles((current) =>
          current.filter((file) => !sentIds.has(file.id)),
        );
      },
    );
  };

  const createPaste = (paste: FailedPaste): LocalUploadItem => {
    try {
      const file = new File([paste.text], paste.name, { type: "text/plain" });
      return { key: paste.key, file, pasteThread: paste.pasteThread };
    } catch {
      addToast(t("attachments.pasteFailed"), "error");
      return paste;
    }
  };

  const handlePaste = (event: React.ClipboardEvent<HTMLTextAreaElement>) => {
    if (disabled) return;
    const text = event.clipboardData.getData("text/plain");
    if (!needsPasteAttachment(text)) return;
    event.preventDefault();
    const index = ++pasteIdRef.current;
    const item = createPaste({
      key: "paste-" + index,
      pasteThread: threadId,
      name: t("attachments.pasteName", { index: formatLocaleNumber(index) }),
      text,
      file: null,
    });
    setUploads((current) => [...current, item]);
  };

  const retryPaste = (paste: FailedPaste) => {
    const replacement = createPaste(paste);
    setUploads((current) => current.map((item) => item.key === paste.key ? replacement : item));
  };

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (
      e.key === "Enter" &&
      !e.nativeEvent.isComposing &&
      e.keyCode !== 229 &&
      !e.shiftKey &&
      (!touchShortcuts || e.ctrlKey || e.metaKey)
    ) {
      e.preventDefault();
      handleSend();
    }
  };

  const loadLibraryFiles = async () => {
    setPickerLoading(true);
    setPickerError(null);
    try {
      const data = await chatFilesApi.list();
      setLibraryFiles(data);
    } catch (error: unknown) {
      setPickerError(
        error instanceof Error ? error.message : t("errors.loadLibraryFailed"),
      );
    } finally {
      setPickerLoading(false);
    }
  };

  const openPicker = async () => {
    setAttachmentMenuOpen(false);
    setPickerOpen(true);
    await loadLibraryFiles();
  };

  const openLocalFileDialog = () => {
    setAttachmentMenuOpen(false);
    fileInputRef.current?.click();
  };

  const [dragging, setDragging] = useState(false);
  const addFiles = useCallback((pickedFiles: File[]) => {
    const supported: LocalUploadItem[] = [];

    for (const file of pickedFiles) {
      if (!isSupportedChatAttachment(file)) {
        addToast(
          t("errors.unsupportedAttachment", { name: file.name }),
          "warning",
        );
        continue;
      }
      if (mediaKind(file.name) && file.size > 512 * 1024 * 1024) {
        addToast(t("attachments.large", { name: file.name }), "warning");
        continue;
      }
      uploadIdRef.current += 1;
      const previewUrl = isAttachmentImage(file.name, file.type) ? URL.createObjectURL(file) : undefined;
      if (previewUrl) previewUrls.current.add(previewUrl);
      supported.push({
        key: `upload-${uploadIdRef.current}`,
        file,
        previewUrl,
      });
    }

    if (supported.length > 0) {
      setUploads((prev) => [...prev, ...supported]);
    }

  }, [addToast, t]);

  useEffect(() => {
    const canDrop = () => !disabled && !document.querySelector("dialog[open]");
    function over(event: DragEvent) {
      if (!event.dataTransfer?.types.includes("Files")) return;
      event.preventDefault();
      const allowed = canDrop();
      event.dataTransfer.dropEffect = allowed ? "copy" : "none";
      setDragging(allowed);
    }
    function leave(event: DragEvent) {
      if (!event.relatedTarget) setDragging(false);
    }
    function drop(event: DragEvent) {
      setDragging(false);
      if (!event.dataTransfer?.files.length) return;
      event.preventDefault();
      if (canDrop()) addFiles(Array.from(event.dataTransfer.files));
    }
    window.addEventListener("dragover", over);
    window.addEventListener("dragleave", leave);
    window.addEventListener("drop", drop);
    return () => {
      window.removeEventListener("dragover", over);
      window.removeEventListener("dragleave", leave);
      window.removeEventListener("drop", drop);
    };
  }, [addFiles, disabled]);

  const removeLibraryFile = (fileId: string) => {
    setSelectedLibraryFiles((prev) =>
      prev.filter((item) => item.id !== fileId),
    );
  };

  const removeLocalUpload = (uploadKey: string) => {
    setUploads((prev) => prev.filter((upload) => upload.key !== uploadKey));
  };

  const filteredLibraryFiles = libraryFiles.filter((file) => {
    const query = pickerQuery.trim().toLowerCase();
    if (!query) {
      return true;
    }
    return (
      file.id.toLowerCase().includes(query) ||
      file.original_filename.toLowerCase().includes(query)
    );
  });

  const selectedLibraryIds = new Set(
    selectedLibraryFiles.map((file) => file.id),
  );

  const multiline = wrapped || hasDraftAttachments || input.includes("\n");

  return (
    <div className="chat-composer shrink-0 px-4 pb-4 pt-3 sm:px-6">
      <input
        ref={fileInputRef}
        type="file"
        multiple
        accept={CHAT_ATTACHMENT_ACCEPT}
        className="hidden"
        onChange={(event) => {
          addFiles(Array.from(event.target.files ?? []));
          event.target.value = "";
        }}
      />

      {dragging && (
        <div className="pointer-events-none fixed inset-3 z-50 flex flex-col items-center justify-center gap-2 rounded-3xl border-2 border-dashed border-primary-500 bg-surface-primary/90 text-text-primary backdrop-blur-sm" role="status">
          <Upload size={32} aria-hidden="true" />
          <strong>{t("attachments.drop")}</strong>
          <span className="text-sm text-text-secondary">{t("attachments.limit")}</span>
        </div>
      )}
      <div className="mx-auto w-full max-w-3xl">
        <div role="status">
          {warningMessage && (
            <div className="mb-2 flex items-start gap-2 rounded-xl bg-warning-bg px-3 py-2 text-xs leading-relaxed text-text-primary">
              <TriangleAlert className="mt-0.5 size-4 shrink-0 text-warning-text" aria-hidden="true" />
              <p className="min-w-0 wrap-anywhere">{warningMessage}</p>
            </div>
          )}
        </div>
        <div className={`composer-surface relative ${multiline ? "is-multiline" : ""}`}>
          {hasDraftAttachments && (
            <div className="composer-attachments max-h-[30dvh] overflow-y-auto">
              {selectedLibraryFiles.map((file) => (
                <ChatAttachmentCard
                  key={file.id}
                  attachment={{
                    fileId: file.id,
                    originalFilename: file.original_filename,
                    mediaType: file.media_type,
                    rawUrl: chatFilesApi.rawUrl(file.id),
                    sizeBytes: file.size_bytes,
                  }}
                  variant="composer"
                  onRemove={() => removeLibraryFile(file.id)}
                />
              ))}
              {localUploads.map((item) => item.file ? (
                <ChatAttachmentCard
                  key={item.key}
                  attachment={asDraftAttachment(item)}
                  variant="composer"
                  onClick={item.pasteThread !== undefined ? () => setPreview(item.file) : undefined}
                  onRemove={() => removeLocalUpload(item.key)}
                />
              ) : (
                <div className="flex min-w-0 items-center gap-2 rounded-2xl bg-error-bg p-3 text-error-text" key={item.key}>
                  <div className="min-w-0 text-xs">
                    <p className="truncate font-semibold">{item.name}</p>
                    <p>{t("attachments.pasteFailed")}</p>
                  </div>
                  <button type="button" className="flex shrink-0 items-center gap-1 rounded-lg px-2 py-1.5 text-xs font-semibold hover:bg-surface-primary" onClick={() => retryPaste(item)}
                    aria-label={t("attachments.retryPaste", { filename: item.name })}>
                    <RotateCcw size={14} /> {t("common.retry")}
                  </button>
                  <button type="button" className="composer-icon-button" onClick={() => removeLocalUpload(item.key)}
                    aria-label={t("attachments.remove", { filename: item.name })}>
                    <X size={16} />
                  </button>
                </div>
              ))}
            </div>
          )}

          <div className="composer-row">
            <div ref={attachmentMenuRef} className="composer-leading">
              <button
                type="button"
                onClick={() => setAttachmentMenuOpen((open) => !open)}
                disabled={disabled}
                className="composer-icon-button"
                title={t("chat.addAttachment")}
                aria-label={t("chat.addAttachment")}
                aria-haspopup="menu"
                aria-expanded={attachmentMenuOpen}
              >
                <Plus size={20} strokeWidth={1.8} aria-hidden="true" />
              </button>

              {attachmentMenuOpen && (
                <div role="menu" className="select-menu absolute bottom-[calc(100%+0.5rem)] left-0 z-40 w-52 rounded-xl border border-border-light bg-surface-primary p-1 shadow-elevated">
                  <button
                    type="button"
                    role="menuitem"
                    onClick={openLocalFileDialog}
                    className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-sm text-text-primary transition hover:bg-surface-secondary"
                  >
                    <Upload size={16} className="text-text-muted" aria-hidden="true" />
                    <span>{t("chat.uploadFile")}</span>
                  </button>
                  <button
                    type="button"
                    role="menuitem"
                    onClick={openPicker}
                    className="flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-sm text-text-primary transition hover:bg-surface-secondary"
                  >
                    <FolderOpen size={16} className="text-text-muted" aria-hidden="true" />
                    <span>{t("chat.chooseFromLibrary")}</span>
                  </button>
                </div>
              )}
            </div>

            <textarea
              ref={textareaRef}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleKeyDown}
              onPaste={handlePaste}
              placeholder={
                disabled
                  ? disabledMessage ?? t("chat.configureModel")
                  : t("chat.promptPlaceholder")
              }
              disabled={disabled}
              rows={1}
              aria-label={t("chat.promptPlaceholder")}
              className="composer-text disabled:opacity-60"
            />

            <div className="composer-trailing relative pointer-coarse:static">
              {contextIndicator}
              {trailing}
              {isStreaming && (
                <button
                  type="button"
                  onClick={onStop}
                  className="composer-icon-button"
                  aria-label={t("chatRuns.stopCurrent")}
                  title={t("chatRuns.stopCurrent")}
                >
                  <Square size={14} fill="currentColor" aria-hidden="true" />
                </button>
              )}
              <button
                type="button"
                onClick={handleSend}
                disabled={!canSend}
                className="composer-send"
                aria-label={t(isStreaming ? "chatRuns.enqueue" : "chatRuns.send")}
                title={t(isStreaming ? "chatRuns.enqueue" : "chatRuns.send")}
              >
                <ArrowUp size={18} strokeWidth={2.2} aria-hidden="true" />
              </button>
            </div>
          </div>
        </div>
        <p className="composer-hint">
          {t(touchShortcuts ? "appearance.mobileKeyboard" : "appearance.keyboard")}
        </p>
      </div>

      {preview && (
        <AttachmentViewer file={preview} name={preview.name} onClose={() => setPreview(null)} />
      )}

      <FormDrawer
        open={pickerOpen}
        title={t("chat.chooseLibraryAttachment")}
        onClose={() => setPickerOpen(false)}
        toolbar={
          <input
            type="search"
            value={pickerQuery}
            onChange={(event) => setPickerQuery(event.target.value)}
            aria-label={t("files.searchPlaceholder")}
            placeholder={t("files.searchPlaceholder")}
            className="h-9 w-full rounded-lg border border-border-light bg-surface-primary px-3 text-sm text-text-primary outline-none transition"
          />
        }
        footer={
          <>
            <span className="text-xs text-text-muted">
              {t("chat.selectedFiles", {
                count: selectedLibraryFiles.length,
              })}
            </span>
            <Button
              variant="primary"
              size="sm"
              onClick={() => setPickerOpen(false)}
            >
              {t("common.done")}
            </Button>
          </>
        }
      >
        {pickerLoading ? (
          <p className="py-8 text-center text-sm text-text-muted">
            {t("chat.loadingLibrary")}
          </p>
        ) : pickerError ? (
          <div className="py-8 text-center">
            <p className="mb-3 text-sm text-error-text">{pickerError}</p>
            <Button
              variant="secondary"
              size="sm"
              onClick={loadLibraryFiles}
            >
              {t("chat.retry")}
            </Button>
          </div>
        ) : filteredLibraryFiles.length === 0 ? (
          <p className="py-8 text-center text-sm text-text-muted">
            {t("chat.noAvailableFiles")}
          </p>
        ) : (
          <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
            {filteredLibraryFiles.map((file) => {
              const selected = selectedLibraryIds.has(file.id);
              return (
                <ChatAttachmentCard
                  key={file.id}
                  onClick={() =>
                    setSelectedLibraryFiles((prev) =>
                      selected
                        ? prev.filter((item) => item.id !== file.id)
                        : [...prev, file],
                    )
                  }
                  selected={selected}
                  variant="picker"
                  attachment={{
                    fileId: file.id,
                    originalFilename: file.original_filename,
                    mediaType: file.media_type,
                    rawUrl: chatFilesApi.rawUrl(file.id),
                    sizeBytes: file.size_bytes,
                    referenceCount: file.reference_count,
                    createdAt: file.created_at,
                  }}
                />
              );
            })}
          </div>
        )}
      </FormDrawer>
    </div>
  );
}
