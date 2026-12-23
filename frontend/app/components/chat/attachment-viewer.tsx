import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { Download, X } from "lucide-react";
import { chatFilesApi, isChatTextAttachment } from "@/app/lib/api/chat-files";
import { getAttachmentKind } from "./chat-attachment-card";

type Source =
  | { url: string; fileId: string; pasted: boolean; file?: never }
  | { url?: never; fileId?: never; pasted?: never; file: File };

function TextPreview({ source }: { source: Source }) {
  const { t } = useTranslation();
  const [text, setText] = useState<string | null>();
  const { file, url, fileId, pasted } = source;
  useEffect(() => {
    const controller = new AbortController();
    const content = file
      ? file.text()
      : pasted
        ? chatFilesApi.readPastedText(url, controller.signal)
        : chatFilesApi.readLibraryText(fileId, controller.signal);
    content.then(
      (value) => { if (!controller.signal.aborted) setText(value); },
      () => { if (!controller.signal.aborted) setText(null); },
    );
    return () => controller.abort();
  }, [file, url, fileId, pasted]);

  return typeof text === "string" ? (
    <pre tabIndex={0} className="min-h-0 overflow-auto overscroll-contain rounded-xl bg-surface-secondary p-4 font-mono text-[13px] leading-relaxed whitespace-pre-wrap wrap-anywhere">{text}</pre>
  ) : (
    <p role="status" className="rounded-xl bg-surface-secondary p-5 text-sm text-text-secondary">
      {t(text === undefined ? "common.loading" : file ? "attachments.pasteReadFailed" : "attachments.unavailable")}
    </p>
  );
}

export default function AttachmentViewer(props: Source & {
  name: string;
  onClose: () => void;
}) {
  const { url, name, onClose } = props;
  const { t } = useTranslation();
  const ref = useRef<HTMLDialogElement>(null);
  const [failed, setFailed] = useState(false);
  const kind = getAttachmentKind(name);
  useEffect(() => {
    ref.current?.showModal();
  }, []);
  const media = { src: url, onError: () => setFailed(true) };

  return createPortal(
    <dialog
      ref={ref}
      aria-label={name}
      onClose={onClose}
      onClick={(event) => { if (event.target === event.currentTarget) ref.current?.close(); }}
      className="m-auto w-[min(42rem,92vw)] rounded-2xl bg-surface-primary text-text-primary shadow-2xl backdrop:bg-black/60"
    >
      <div className="flex max-h-[90dvh] flex-col gap-4 p-4">
        <header className="flex items-center justify-between gap-3">
          <h2 className="truncate text-sm font-semibold" title={name}>{name}</h2>
          <button type="button" aria-label={t("attachments.close")} onClick={() => ref.current?.close()} className="rounded-full p-2 hover:bg-surface-secondary"><X size={18} /></button>
        </header>
        {isChatTextAttachment(name) ? (
          <TextPreview source={props} />
        ) : !failed && kind === "image" ? (
          <img {...media} alt={name} className="min-h-0 rounded-xl object-contain" />
        ) : !failed && kind === "video" ? (
          <video {...media} controls playsInline preload="metadata" className="min-h-0 w-full rounded-xl bg-black" />
        ) : !failed && kind === "audio" ? (
          <audio {...media} controls preload="metadata" className="w-full" />
        ) : (
          <p className="rounded-xl bg-surface-secondary p-5 text-sm text-text-secondary">{t("attachments.unavailable")}</p>
        )}
        {url && (
          <a href={url} download={name} className="flex items-center gap-2 self-end rounded-lg bg-text-charcoal px-4 py-2 text-sm text-on-accent">
            <Download size={16} />{t("attachments.download")}
          </a>
        )}
      </div>
    </dialog>,
    document.body,
  );
}
