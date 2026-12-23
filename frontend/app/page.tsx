import { createPortal } from "react-dom";
import { useHistorySlot } from "@/app/lib/context/layout-context";
import { useMediaQuery } from "@/app/hooks/use-media-query";
import FormDrawer from "@/app/components/ui/form-drawer";
import { useState, useCallback, useEffect, useMemo, useRef } from "react";
import { useTranslation } from "react-i18next";
import { modelSelectionsApi } from "@/app/lib/api/model-selections";
import { useAppContext, useAppActions } from "@/app/lib/context/app-context";
import { useChatStream } from "@/app/hooks/use-chat-stream";
import { useContextUsage } from "@/app/hooks/use-context-usage";
import ContextUsage from "@/app/components/chat/context-usage";
import ChatArea from "@/app/components/chat/chat-area";
import ChatHeader from "@/app/components/chat/chat-header";
import ChatInput, {
  type ChatComposerPayload,
} from "@/app/components/chat/chat-input";
import ChatRunPanel from "@/app/components/chat/chat-run-panel";
import ThinkingPicker, { type ThinkingOverride } from "@/app/components/chat/thinking-picker";
import ChatSidebar from "@/app/components/chat/chat-sidebar";
import type { ModelSelectionResponse } from "@/app/lib/api/types";
import { shouldWarnForSmallerContextWindow } from "@/app/lib/chat/model-context-warning";
import { plainPreview } from "@/app/lib/chat/preview";

export default function Home() {
  const { t } = useTranslation();
  const { state } = useAppContext();
  const {
    initializeModelSelection,
    setThreadId,
    setModelSelection,
    setAgentStatus,
  } = useAppActions();

  // A user-initiated reset is distinct from receiving the first run's thread ID.
  const [composerResetSignal, setComposerResetSignal] = useState(0);
  const {
    messages,
    assignedThreadId,
    liveMessages,
    streamError,
    isStreaming,
    contextCompactionStatus,
    startChat,
    compactContext,
    stopStream,
    runs,
    pendingInputs,
    connectionState,
    submitting,
    historyLoading,
    answerInput,
    cancelRun,
    cancelQueued,
    clearMessages,
  } = useChatStream(composerResetSignal);

  const [sidebarOpen, setSidebarOpen] = useState(false);
  const desktop = useMediaQuery("(min-width: 1200px)");
  const historySlot = useHistorySlot();
  const historyInSidebar = desktop && historySlot !== null;
  const [models, setModels] = useState<ModelSelectionResponse[]>([]);
  const [modelsLoading, setModelsLoading] = useState(true);
  const [modelsLoaded, setModelsLoaded] = useState(false);
  const [modelContextWindowWarning, setModelContextWindowWarning] =
    useState(false);
  const [thinkingOverride, setThinkingOverride] = useState<ThinkingOverride>();
  const pendingInputRef = useRef<HTMLDivElement>(null);
  const resetAfterHistoryClose = useRef(false);

  const currentModel = models.find(
    (model) => model.id === state.currentModelSelection,
  );
  const context = useContextUsage(
    state.currentThreadId, currentModel, thinkingOverride,
    isStreaming || historyLoading || submitting || pendingInputs.length > 0,
    messages.length, compactContext,
  );
  const modelContextWindowWarningMessage = modelContextWindowWarning
    ? t("chat.modelContextWindowWarning")
    : null;

  useEffect(() => {
    let mounted = true;

    modelSelectionsApi
      .list()
      .then((data) => {
        if (!mounted) return;
        setModels(data);
        if (data.length > 0) initializeModelSelection(data[0].id);
        setModelsLoaded(true);
      })
      .catch(() => {
        if (!mounted) return;
        setModels([]);
      })
      .finally(() => {
        if (!mounted) return;
        setModelsLoading(false);
      });

    return () => {
      mounted = false;
    };
  }, [initializeModelSelection]);

  useEffect(() => {
    if (
      modelsLoaded &&
      state.currentModelSelection !== null &&
      !models.some((model) => model.id === state.currentModelSelection)
    )
      setModelSelection(null);
  }, [modelsLoaded, models, state.currentModelSelection, setModelSelection]);

  const handleSend = useCallback(
    (payload: ChatComposerPayload, onAccepted: () => void) => {
      if (!state.currentModelSelection) return;
      if (!state.currentThreadId) {
        clearMessages();
      }
      const { prompt, ...attachments } = payload;
      startChat(
        state.currentModelSelection,
        prompt,
        state.currentThreadId,
        undefined,
        {
          ...attachments,
          onAccepted,
          thinkingOverride,
        },
      );
    },
    [
      clearMessages,
      startChat,
      state.currentModelSelection,
      state.currentThreadId,
      thinkingOverride,
    ],
  );

  const handleSelectThread = useCallback(
    (threadId: string) => {
      setSidebarOpen(false);
      if (threadId === state.currentThreadId) return;
      setThinkingOverride(undefined);
      setModelContextWindowWarning(false);
      setThreadId(threadId || null);
    },
    [setThreadId, state.currentThreadId],
  );

  const resetComposer = useCallback(() => {
    setComposerResetSignal((signal) => signal + 1);
  }, []);

  const handleNewChat = useCallback(() => {
    if (sidebarOpen && !historyInSidebar) {
      resetAfterHistoryClose.current = true;
    } else {
      resetComposer();
    }
    setSidebarOpen(false);
    setModelContextWindowWarning(false);
    setThinkingOverride(undefined);
    clearMessages();
    setThreadId(null);
    setAgentStatus("idle");
  }, [
    sidebarOpen,
    historyInSidebar,
    resetComposer,
    clearMessages,
    setAgentStatus,
    setThreadId,
  ]);

  const handleCloseSidebar = useCallback(() => {
    setSidebarOpen(false);
  }, []);

  const handleHistoryClosed = () => {
    if (!resetAfterHistoryClose.current) return;
    resetAfterHistoryClose.current = false;
    resetComposer();
  };

  const handleToggleSidebar = useCallback(() => {
    setSidebarOpen((open) => !open);
  }, []);

  const handleModelChange = useCallback(
    (id: number | null) => {
      const previousModel = models.find(
        (model) => model.id === state.currentModelSelection,
      );
      const nextModel = models.find((model) => model.id === id);
      if (id !== state.currentModelSelection) setThinkingOverride(undefined);
      setModelSelection(id);
      setModelContextWindowWarning(
        shouldWarnForSmallerContextWindow(
          Boolean(state.currentThreadId && messages.length > 0),
          previousModel ?? null,
          nextModel ?? null,
        ),
      );
    },
    [
      messages.length,
      models,
      setModelSelection,
      state.currentModelSelection,
      state.currentThreadId,
    ],
  );

  const handleQuickPrompt = useCallback(
    (prompt: string) => {
      if (!state.currentModelSelection) return;
      if (!state.currentThreadId) {
        clearMessages();
      }
      startChat(state.currentModelSelection, prompt, state.currentThreadId, undefined, { thinkingOverride });
    },
    [
      clearMessages,
      startChat,
      state.currentModelSelection,
      state.currentThreadId,
      thinkingOverride,
    ],
  );

  const hasNoModel = state.currentModelSelection === null;
  const threadTitle = useMemo(() => {
    const firstPrompt = messages.find(
      (message) => message.role === "user" && message.content.trim(),
    )?.content;
    return firstPrompt ? plainPreview(firstPrompt).slice(0, 80) || null : null;
  }, [messages]);

  const history = (
    <ChatSidebar
      onSelectThread={handleSelectThread}
      onNewChat={handleNewChat}
      activeThreadId={state.currentThreadId}
      chatHistoryVersion={state.chatHistoryVersion}
      onClose={handleCloseSidebar}
    />
  );

  return (
    <div className="chat-page flex h-full min-h-0">
      {historyInSidebar && createPortal(history, historySlot)}
      {/* Keep the native close event available if the layout changes during the exit animation. */}
      <FormDrawer
        open={sidebarOpen && !historyInSidebar}
        title={t("appearance.history")}
        onClose={handleCloseSidebar}
        onAfterClose={handleHistoryClosed}
      >
        {history}
      </FormDrawer>

      <div className="flex-1 flex flex-col min-w-0">
        <ChatHeader
          onNewChat={handleNewChat}
          threadId={state.currentThreadId}
          threadTitle={threadTitle}
          sidebarOpen={sidebarOpen}
          onToggleSidebar={handleToggleSidebar}
          models={models}
          modelsLoading={modelsLoading}
          currentModelSelection={state.currentModelSelection}
          isStreaming={isStreaming}
          onModelChange={handleModelChange}
        />

        <ChatArea
          key={state.currentThreadId}
          activityKey={pendingInputs.map((input) => input.request_id).join(",")}
          pendingInputRef={pendingInputRef}
          messages={messages}
          liveMessages={liveMessages}
          isStreaming={isStreaming}
          historyLoading={historyLoading}
          streamError={streamError}
          hasNoModel={hasNoModel}
          hasConfiguredModels={models.length > 0}
          onPrompt={handleQuickPrompt}
        >
        <ChatRunPanel
          runs={runs}
          inputs={pendingInputs}
          connectionState={connectionState}
          onAnswer={answerInput}
          onCancel={cancelRun}
          onCancelQueued={cancelQueued}
          pendingInputRef={pendingInputRef}
        />
        </ChatArea>

        <ChatInput
          threadId={state.currentThreadId}
          assignedThreadId={assignedThreadId}
          onSend={handleSend}
          onStop={stopStream}
          isStreaming={isStreaming}
          disabled={hasNoModel}
          disabledMessage={models.length ? t("appearance.chooseModel") : undefined}
          submitting={submitting || context.running}
          onCompact={context.compact}
          contextIndicator={context.visible && (
            <ContextUsage {...context}
              key={state.currentThreadId}
              automatic={contextCompactionStatus}
              budget={currentModel?.capacity?.available_input_tokens ?? 0}
              trigger={currentModel?.capacity?.trigger_input_tokens ?? 0}
            />
          )}
          warningMessage={modelContextWindowWarningMessage}
          resetSignal={composerResetSignal}
          trailing={
            <ThinkingPicker
              model={currentModel}
              override={thinkingOverride}
              onChange={setThinkingOverride}
              disabled={isStreaming || context.running}
            />
          }
        />
      </div>
    </div>
  );
}
