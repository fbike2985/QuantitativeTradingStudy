export function fmtUsd(v: number | null | undefined, digits = 2): string {
  if (v === null || v === undefined || Number.isNaN(v)) return "—";
  return `$${v.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

export function fmtCny(usd: number | null | undefined, rate: number, digits = 2): string {
  if (usd === null || usd === undefined || Number.isNaN(usd)) return "—";
  const cny = usd * rate;
  return `¥${cny.toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

export function fmtSignedUsd(v: number, digits = 2): string {
  const sign = v > 0 ? "+" : v < 0 ? "-" : "";
  return `${sign}$${Math.abs(v).toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

export function fmtSignedCny(usd: number, rate: number, digits = 2): string {
  const cny = usd * rate;
  const sign = cny > 0 ? "+" : cny < 0 ? "-" : "";
  return `${sign}¥${Math.abs(cny).toLocaleString("zh-CN", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

export function fmtSignedPct(v: number): string {
  const sign = v > 0 ? "+" : v < 0 ? "-" : "";
  return `${sign}${Math.abs(v).toFixed(2)}%`;
}

interface DualMoneyProps {
  usd: number | null | undefined;
  rate: number;
  signed?: boolean;
  size?: "sm" | "md" | "lg" | "xl";
  colorClass?: string;
}

export function DualMoney({ usd, rate, signed = false, size = "lg", colorClass = "" }: DualMoneyProps) {
  if (usd === null || usd === undefined || Number.isNaN(usd)) {
    return <span className="text-[var(--text-muted)]">—</span>;
  }
  const usdText = signed ? fmtSignedUsd(usd) : fmtUsd(usd);
  const cnyText = signed ? fmtSignedCny(usd, rate) : fmtCny(usd, rate);

  const mainCls =
    size === "xl"
      ? "text-3xl font-bold"
      : size === "lg"
      ? "text-2xl font-bold"
      : size === "md"
      ? "text-lg font-bold"
      : "text-sm font-semibold";
  const subCls =
    size === "xl"
      ? "text-sm font-semibold"
      : size === "lg"
      ? "text-xs font-medium"
      : "text-[11px]";

  return (
    <div className={`tabular-nums leading-tight ${colorClass}`}>
      <div className={mainCls}>{usdText}</div>
      <div className={`${subCls} opacity-80 mt-0.5`}>约 {cnyText}</div>
    </div>
  );
}
