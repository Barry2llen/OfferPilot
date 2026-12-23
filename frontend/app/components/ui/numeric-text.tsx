/** Keep translated labels proportional while aligning values in zh-CN and en-US. */
export default function NumericText({ children }: { children: string }) {
  return children.split(/(\d+(?:[.,]\d+)*%?)/).map((part, index) =>
    index % 2 === 1
      ? <span key={index} className="font-mono font-medium tabular-nums">{part}</span>
      : part,
  );
}
