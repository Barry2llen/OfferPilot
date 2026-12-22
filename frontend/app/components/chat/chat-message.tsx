import { useEffect, useState } from "react";
import { Check, Copy } from "lucide-react";
import { useTranslation } from "react-i18next";
import type {
  ChatAttachmentItem,
  ChatMessage as ChatMessageType,
  ToolCallEntry,
} from "@/app/lib/chat/types";
import AttachmentViewer from "./attachment-viewer";
import ChatAttachmentCard from "@/app/components/chat/chat-attachment-card";
import MarkdownContent from "@/app/components/chat/markdown-content";
import ToolCallCard from "@/app/components/chat/tool-call-card";

interface Props {
  message: ChatMessageType;
  streaming?: boolean;
}

const CHAT_CONTENT_CLASS = "mx-auto w-full max-w-3xl";

export default function ChatMessage({ message, streaming = false }: Props) {
  const { t } = useTranslation();
  const [preview, setPreview] = useState<ChatAttachmentItem | null>(null);
  const isUser = message.role === "user";
  const isTool = message.role === "tool";
  const hasContent = Boolean(message.content.trim());
  const hasReasoning = Boolean(message.reasoning?.trim());
  const hasAttachments = Boolean(message.attachments?.length);

  if (!isUser && !isTool && !hasContent && !hasReasoning && !streaming) {
    return null;
  }

  if (isTool) {
    const failed = message.toolStatus === "error";
    const structuredFailure = failed && message.toolOutput != null && typeof message.toolOutput === "object";
    return (
      <ToolCallCard
        entry={{
          name: message.toolName || "unknown_tool",
          toolCallId: message.toolCallId,
          input: message.toolInput,
          output: failed && !structuredFailure ? undefined : message.toolOutput ?? message.content,
          error: failed
            ? message.toolError ?? message.toolAnalysis?.error ?? (structuredFailure ? undefined : message.content)
            : undefined,
          analysis: message.toolAnalysis,
          status: normalizeToolStatus(message.toolStatus),
        }}
      />
    );
  }

  return (
    <div
      className="chat-message-enter group relative py-2"
    >
      <div
        className={`${CHAT_CONTENT_CLASS} flex ${isUser ? "justify-end" : "justify-start"}`}
      >
        <div
          className={`relative flex min-w-0 flex-col ${
            isUser
              ? "max-w-[min(80%,36rem)] items-end"
              : "w-full items-stretch"
          }`}
        >
          {(hasContent || !isUser) && (
            <div
              className={`max-w-full text-sm leading-relaxed ${
                isUser
                  ? "w-fit rounded-2xl rounded-br-md bg-text-charcoal px-4 py-2.5 text-on-accent"
                  : "w-full text-text-primary"
              }`}
            >
              {!isUser && hasReasoning && message.reasoning && (
                <ReasoningDisclosure
                  content={message.reasoning}
                  durationMs={message.reasoningDurationMs}
                  active={streaming}
                  hasFollowingContent={hasContent}
                />
              )}
              {isUser ? (
                <MarkdownContent content={message.content} inverse={isUser} className="chat-prose" />
              ) : hasContent ? (
                <div className="flex items-end gap-1">
                  <MarkdownContent content={message.content} className="chat-prose min-w-0 flex-1" />
                  {streaming && (
                    <span className="mb-1 inline-block h-4 w-1.5 shrink-0 animate-pulse bg-primary-500 align-middle" />
                  )}
                </div>
              ) : streaming ? (
                <WaitingIndicator label={hasReasoning ? t("chat.waitingReply") : t("chat.thinking")} />
              ) : null}
            </div>
          )}

          {hasAttachments && message.attachments && (
            <div
              className={`mt-2 flex max-w-full flex-wrap gap-2 ${
                isUser ? "justify-end" : "justify-start"
              }`}
            >
              {message.attachments.map((attachment, index) => (
                <ChatAttachmentCard
                  key={`${attachment.fileId ?? "pending"}-${attachment.originalFilename}-${index}`}
                  attachment={attachment}
                  variant="message"
                  onClick={attachment.rawUrl && !attachment.pending ? () => setPreview(attachment) : undefined}
                />
              ))}
            </div>
          )}

          {preview?.rawUrl && (
            <AttachmentViewer url={preview.rawUrl} name={preview.originalFilename} onClose={() => setPreview(null)} />
          )}

          {hasContent && isUser && (
            <CopyMessageButton
              content={message.content}
              className="absolute right-full top-1 mr-2 opacity-0 focus-visible:opacity-100 group-hover:opacity-100 [@media(hover:none)]:hidden"
            />
          )}

          {hasContent && !isUser && (
            <div className="mt-1.5 flex justify-start">
              <CopyMessageButton content={message.content} />
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

function CopyMessageButton({
  content,
  className = "",
}: {
  content: string;
  className?: string;
}) {
  const { t } = useTranslation();
  const [copied, setCopied] = useState(false);
  const label = copied ? t("common.copySuccess") : t("chat.copyText");

  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(false), 1600);
    return () => window.clearTimeout(timer);
  }, [copied]);

  return (
    <button
      type="button"
      onClick={() => {
        void navigator.clipboard
          .writeText(content)
          .then(() => setCopied(true))
          .catch(() => setCopied(false));
      }}
      className={`flex h-7 w-7 items-center justify-center rounded-md border border-border-light bg-surface-primary text-text-muted transition-colors hover:bg-surface-secondary hover:text-text-primary ${className}`}
      title={label}
      aria-label={label}
    >
      {copied ? (
        <Check className="h-3.5 w-3.5 text-success-text" strokeWidth={2.2} aria-hidden="true" />
      ) : (
        <Copy className="h-3.5 w-3.5" strokeWidth={2} aria-hidden="true" />
      )}
    </button>
  );
}

function normalizeToolStatus(status?: string): ToolCallEntry["status"] {
  if (status === "success" || status === "error" || status === "running") {
    return status;
  }
  return "success";
}

function ReasoningDisclosure({
  content,
  durationMs,
  active = false,
  hasFollowingContent = false,
}: {
  content: string;
  durationMs?: number;
  active?: boolean;
  hasFollowingContent?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const { t } = useTranslation();
  const label = formatReasoningLabel(durationMs, active, t);

  return (
    <div className={`${hasFollowingContent ? "mb-2" : "mb-0"} text-text-secondary`}>
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        className="flex items-center gap-1.5 py-1 text-left text-sm font-medium transition-colors hover:text-text-primary"
        aria-expanded={open}
      >
        <svg
          className={`h-3.5 w-3.5 shrink-0 transition-transform ${open ? "rotate-90" : ""}`}
          fill="none"
          stroke="currentColor"
          viewBox="0 0 24 24"
        >
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M9 5l7 7-7 7" />
        </svg>
        <span>{label}</span>
      </button>
      {open && (
        <div className="mt-2 border-l border-border-default pl-4 text-sm leading-relaxed text-text-secondary">
          <MarkdownContent content={content} className="text-sm text-text-secondary" />
        </div>
      )}
    </div>
  );
}

function formatReasoningLabel(
  durationMs: number | undefined,
  active: boolean,
  translate: (key: string, options?: Record<string, unknown>) => string,
): string {
  if (typeof durationMs === "number" && Number.isFinite(durationMs)) {
    if (durationMs < 1000) {
      return translate("chat.thinkingLessThanSecond");
    }
    const seconds = Math.round(durationMs / 1000);
    return translate("chat.thinkingSeconds", { count: seconds, seconds });
  }

  return active ? translate("chat.thinking") : translate("chat.reasoning");
}

function WaitingIndicator({
  label,
  compact = false,
}: {
  label: string;
  compact?: boolean;
}) {
  return (
    <div
      className={`inline-flex items-center gap-2 text-text-secondary ${
        compact ? "text-xs" : "text-sm"
      }`}
    >
      <span>{label}</span>
      <span className="inline-flex items-center gap-1" aria-hidden="true">
        {[0, 1, 2].map((item) => (
          <span
            key={item}
            className="h-1.5 w-1.5 rounded-full bg-primary-500 animate-bounce"
            style={{ animationDelay: `${item * 120}ms` }}
          />
        ))}
      </span>
    </div>
  );
}
