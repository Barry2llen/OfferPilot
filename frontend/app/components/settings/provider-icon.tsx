import { Cable } from "lucide-react";

// Unmodified @lobehub/icons-static-svg 1.107.0 assets. See public/provider-icons/LICENSE.txt.
const logos: Record<string, string> = {
  openai: "openai",
  anthropic: "anthropic",
  google: "gemini-color",
  deepseek: "deepseek-color",
  "alibaba-cn": "bailian-color",
  alibaba: "bailian-color",
  "moonshotai-cn": "moonshot",
  moonshotai: "moonshot",
  zhipuai: "zhipu-color",
  zai: "zai",
  "siliconflow-cn": "siliconcloud-color",
  siliconflow: "siliconcloud-color",
  openrouter: "openrouter",
};

export default function ProviderIcon({ id, size = 18 }: { id?: string; size?: number }) {
  const key = id?.toLowerCase();
  const logo = key && Object.hasOwn(logos, key) ? logos[key] : null;
  if (!logo) return <Cable size={size} className="shrink-0 text-text-muted" aria-hidden />;
  return (
    <img
      src={`/provider-icons/${logo}.svg`}
      alt=""
      aria-hidden
      width={size}
      height={size}
      draggable={false}
      className={`shrink-0 ${logo.endsWith("-color") ? "[:root[data-theme=dark]_&]:brightness-125" : "[:root[data-theme=dark]_&]:invert"}`}
    />
  );
}
