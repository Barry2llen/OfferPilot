import { AudioLines, Check, CircleHelp, Image, Video, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import type { ModelMetadata } from "@/app/lib/api/types";

const inputs = [
  ["image", "image_input", Image],
  ["audio", "audio_input", AudioLines],
  ["video", "video_input", Video],
] as const;

export default function InputCapabilities({ metadata, compact = false }: {
  metadata?: Partial<ModelMetadata>;
  compact?: boolean;
}) {
  const { t } = useTranslation();
  return (
    <div role="group" aria-label={t("discovery.inputs")}
      className={compact ? "inline-flex flex-wrap gap-1" : "grid grid-cols-3 gap-1.5"}>
      {inputs.map(([type, field, Icon]) => {
        const value = metadata?.[field];
        const source = metadata?.sources?.[field];
        const text = t(value == null ? "common.unknown" : value ? "catalog.yes" : "catalog.no");
        const label = t(`catalog.types.${type}`);
        const origin = source && t(`settings.capacitySource_${source.kind}`);
        const title = [label, text, origin].filter(Boolean).join(" · ");
        const State = value == null ? CircleHelp : value ? Check : X;
        const color = value == null ? "text-text-muted" : value ? "text-success-text" : "text-text-secondary";
        return (
          <span key={field} role="img" aria-label={title} title={title}
            className={`rounded-lg text-xs ${value ? "bg-success-bg" : "bg-surface-secondary"} ${compact ? "inline-flex items-center gap-1 px-1.5 py-1.5" : "min-w-0 px-2.5 py-2"}`}>
            <span className={`flex items-center gap-1.5 font-medium ${color}`}>
              <Icon size={14} aria-hidden />{!compact && label}
            </span>
            <span className={`flex items-center gap-1 ${color} ${compact ? "" : "mt-1.5"}`}>
              <State size={12} strokeWidth={2.4} aria-hidden />{!compact && text}
            </span>
            {!compact && origin && <span className="mt-1 block text-[11px] text-text-secondary">{origin}</span>}
          </span>
        );
      })}
    </div>
  );
}
