import type { ReactNode, RefObject } from "react";
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import ChatMessage from "@/app/components/chat/chat-message";
import AttachmentViewer from "./attachment-viewer";
import ChatWelcome from "@/app/components/chat/chat-welcome";
import Spinner from "@/app/components/ui/spinner";
import type {
  ChatAttachmentItem,
  ChatMessage as ChatMessageType,
} from "@/app/lib/chat/types";

const AUTO_SCROLL_THRESHOLD_PX = 48;
const SHOW_SCROLL_BUTTON_THRESHOLD_PX = 240;

interface ChatAreaProps {
  children?: ReactNode;
  activityKey?: string;
  pendingInputRef?: RefObject<HTMLDivElement | null>;
  messages: ChatMessageType[];
  liveMessages: ChatMessageType[];
  isStreaming: boolean;
  historyLoading: boolean;
  streamError: string | null;
  hasNoModel: boolean;
  hasConfiguredModels?: boolean;
  onPrompt: (prompt: string) => void;
}

export default function ChatArea({
  children,
  activityKey,
  pendingInputRef,
  messages,
  liveMessages,
  isStreaming,
  historyLoading,
  streamError,
  hasNoModel,
  hasConfiguredModels,
  onPrompt,
}: ChatAreaProps) {
  const { t } = useTranslation();
  const [preview, setPreview] = useState<ChatAttachmentItem | null>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const containerRef = useRef<HTMLDivElement>(null);
  const [isAutoScrollEnabled, setIsAutoScrollEnabled] = useState(true);
  const [showScrollToBottom, setShowScrollToBottom] = useState(false);
  const [visiblePendingKey, setVisiblePendingKey] = useState<string | null>(null);

  useEffect(() => {
    const target = pendingInputRef?.current;
    const root = containerRef.current;
    if (!activityKey || !target || !root || typeof IntersectionObserver === "undefined") return;
    const observer = new IntersectionObserver(([entry]) => {
      setVisiblePendingKey(entry?.isIntersecting ? activityKey : null);
    }, { root });
    // A long form can intersect the viewport while its question is offscreen.
    observer.observe(target.querySelector("[data-pending-start]") ?? target);
    return () => observer.disconnect();
  }, [activityKey, pendingInputRef]);

  const hasAnyMessages =
    messages.length > 0 ||
    liveMessages.length > 0 ||
    isStreaming;

  useEffect(() => {
    if (isAutoScrollEnabled) {
      messagesEndRef.current?.scrollIntoView({
        behavior: isStreaming || matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
      });
    }
  }, [
    activityKey,
    messages,
    liveMessages,
    isStreaming,
    streamError,
    isAutoScrollEnabled,
  ]);

  // A draft, attachment or line wrap can resize the composer without
  // changing the message list. Keep the bottom anchored only for readers there.
  useEffect(() => {
    const container = containerRef.current;
    if (!container || !isAutoScrollEnabled || typeof ResizeObserver === "undefined") return;
    let previousHeight = container.clientHeight;
    const observer = new ResizeObserver(() => {
      if (container.clientHeight !== previousHeight) {
        previousHeight = container.clientHeight;
        container.scrollTop = container.scrollHeight;
      }
    });
    observer.observe(container);
    return () => observer.disconnect();
  }, [isAutoScrollEnabled]);

  const handleScroll = () => {
    if (!containerRef.current) return;
    const { scrollTop, scrollHeight, clientHeight } = containerRef.current;
    const distanceFromBottom = scrollHeight - scrollTop - clientHeight;
    setIsAutoScrollEnabled(distanceFromBottom <= AUTO_SCROLL_THRESHOLD_PX);
    setShowScrollToBottom(
      distanceFromBottom >= SHOW_SCROLL_BUTTON_THRESHOLD_PX,
    );
  };

  const scrollToBottom = () => {
    setIsAutoScrollEnabled(true);
    setShowScrollToBottom(false);
    messagesEndRef.current?.scrollIntoView({ behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
  };

  const scrollToPendingInput = () => {
    const target = pendingInputRef?.current;
    target?.scrollIntoView({
      behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth",
      block: "start",
    });
    target?.focus({ preventScroll: true });
  };

  const showPendingInputJump = Boolean(activityKey && pendingInputRef && visiblePendingKey !== activityKey);
  const showJump = showPendingInputJump || (showScrollToBottom && hasAnyMessages);
  const jumpLabel = t(showPendingInputJump ? "chat.viewPendingInput" : "chat.returnToLatest");

  return (
    <div className="relative flex min-h-0 flex-1 flex-col">
      <div
        className="chat-scroll min-h-0 flex-1 overflow-y-auto px-4 py-4 sm:px-6"
        ref={containerRef}
        onScroll={handleScroll}
      >
      <div className="mx-auto flex min-h-full w-full max-w-3xl flex-col">
        {historyLoading ? (
          <div className="flex items-center justify-center py-20">
            <Spinner size="lg" />
          </div>
        ) : !hasAnyMessages ? (
          <div className="flex flex-1 flex-col">
            <ChatWelcome
              hasNoModel={hasNoModel}
              hasConfiguredModels={hasConfiguredModels}
              onPrompt={onPrompt}
            />
          </div>
        ) : (
          <div>
            {messages.map((msg, index) => (
              <ChatMessage key={getMessageKey(msg, index)} message={msg} onPreview={setPreview} />
            ))}

            {liveMessages.map((msg, index) => (
              <ChatMessage
                key={getMessageKey(msg, index)}
                message={msg}
                onPreview={setPreview}
                streaming={
                  msg.role === "assistant" &&
                  isStreaming &&
                  index === liveMessages.length - 1
                }
              />
            ))}

            {isStreaming && !activityKey && liveMessages.length === 0 && (
              <ChatMessage
                key="live-waiting"
                message={{ id: "live-waiting", role: "assistant", content: "" }}
                streaming
              />
            )}
          </div>
        )}

        {streamError && (
          <div className="flex justify-center py-3">
            <div className="rounded-full bg-error-bg px-4 py-2 text-xs text-error-text">
              {streamError}
            </div>
          </div>
        )}

        {children}
        {preview?.rawUrl && preview.fileId && (
          <AttachmentViewer
            url={preview.rawUrl}
            fileId={preview.fileId}
            pasted={preview.injectionMode === "paste"}
            name={preview.originalFilename}
            onClose={() => setPreview(null)}
          />
        )}
        <div ref={messagesEndRef} />
      </div>

      </div>
      <div className="pointer-events-none absolute inset-x-0 bottom-3 z-10 flex justify-center" aria-live="polite">
        {showJump && (
          <button
            type="button"
            onClick={showPendingInputJump ? scrollToPendingInput : scrollToBottom}
            className={`pointer-events-auto flex h-10 items-center justify-center gap-2 rounded-full bg-surface-primary shadow-card border border-border-default text-text-secondary hover:text-primary-600 hover:border-primary-200 hover:bg-primary-50 transition-all ${showPendingInputJump ? "px-4 text-sm font-medium" : "w-10"}`}
            aria-label={jumpLabel}
            title={jumpLabel}
          >
            <svg
              className="w-4 h-4"
              fill="none"
              stroke="currentColor"
              viewBox="0 0 24 24"
              aria-hidden="true"
            >
              <path
                strokeLinecap="round"
                strokeLinejoin="round"
                strokeWidth={2}
                d="M19 14l-7 7m0 0l-7-7m7 7V3"
              />
            </svg>
            {showPendingInputJump && <span>{jumpLabel}</span>}
          </button>
        )}
      </div>
    </div>
  );
}

function getMessageKey(message: ChatMessageType, index: number): string {
  return message.id || message.toolCallId || `${message.role}-${index}`;
}
