import { useEffect, useMemo, useState } from "react";
import type { EChartsOption } from "echarts";
import {
  CandlestickChart,
  Clock,
  KeyRound,
  LineChart,
  LogOut,
  Pause,
  Play,
  RefreshCw,
  ShieldCheck,
  Wallet,
} from "lucide-react";
import { api, DashboardData, FlagshipSnapshot, MarketChartData } from "../api";
import { DualMoney, fmtCny, fmtSignedCny, fmtSignedPct, fmtSignedUsd, fmtUsd } from "../components/DualMoney";
import { EChart } from "../components/EChart";

interface OverviewViewProps {
  dark: boolean;
  data: DashboardData | null;
  livePrice: number | null;
  loading: boolean;
  onRefresh: () => void;
  onFlagshipUpdated: (f: FlagshipSnapshot) => void;
  onOpenConnect: () => void;
  onGoOptimize: () => void;
}

export function OverviewView({
  dark,
  data,
  livePrice,
  loading,
  onRefresh,
  onFlagshipUpdated,
  onOpenConnect,
  onGoOptimize,
}: OverviewViewProps) {
  const [chartStyle, setChartStyle] = useState<"line" | "candle">("line");
  const [chart, setChart] = useState<MarketChartData | null>(null);
  const [busy, setBusy] = useState(false);
  const [actionMsg, setActionMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const fx = data?.fx.rate || 7.25;
  const f = data?.flagship;
  const acct = data?.account;
  const daily = data?.market_daily;
  const inst = f?.config.instrument || "BTC-USDT";
  const baseCoin = inst.split("-")[0];

  const loadChart = async () => {
    try {
      const res = await api.getMarketChart(f?.config.instrument, f?.config.bar);
      setChart(res);
    } catch {
      // ignore transient
    }
  };

  useEffect(() => {
    loadChart();
    const timer = setInterval(loadChart, 20000);
    return () => clearInterval(timer);
  }, [f?.config.instrument, f?.config.bar]);

  // Real-time recalculated price & PnL
  const currentPx = livePrice ?? daily?.last_price ?? f?.mark_price ?? null;
  const livePosVal = f && f.holding && currentPx ? f.position_qty * currentPx : 0;
  const liveUnrealUsd = f && f.holding && f.cost_basis_usd > 0 && currentPx ? livePosVal - f.cost_basis_usd : 0;
  const liveUnrealPct = f && f.holding && f.cost_basis_usd > 0 ? (liveUnrealUsd / f.cost_basis_usd) * 100 : 0;
  const liveTotalUsd = (f?.realized_pnl_usd || 0) + liveUnrealUsd;
  const dailyChangeUsd = daily && currentPx ? currentPx - daily.prev_close : daily?.change_usd || 0;
  const dailyChangePct = daily && currentPx && daily.prev_close > 0 ? (dailyChangeUsd / daily.prev_close) * 100 : daily?.change_pct || 0;

  const chartOption: EChartsOption = useMemo(() => {
    if (!chart) return {};
    const textColor = dark ? "#94a3b8" : "#475569";
    const splitColor = dark ? "#1e293b" : "#e2e8f0";
    const buyPts = chart.signals
      .filter((s) => s.side === "buy")
      .map((s) => ({
        name: "买点",
        coord: [s.index, s.price],
        value: "买",
        symbol: "circle",
        symbolSize: 18,
        itemStyle: { color: "#10b981" },
        label: { show: true, color: "#fff", fontSize: 10, fontWeight: "bold" as const },
      }));
    const sellPts = chart.signals
      .filter((s) => s.side === "sell")
      .map((s) => ({
        name: "卖点",
        coord: [s.index, s.price],
        value: "卖",
        symbol: "circle",
        symbolSize: 18,
        itemStyle: { color: "#f43f5e" },
        label: { show: true, color: "#fff", fontSize: 10, fontWeight: "bold" as const },
      }));

    const series: NonNullable<EChartsOption["series"]> = [
      chartStyle === "candle"
        ? {
            name: `${baseCoin} K线`,
            type: "candlestick",
            data: chart.ohlc,
            itemStyle: { color: "#10b981", color0: "#f43f5e", borderColor: "#10b981", borderColor0: "#f43f5e" },
            markPoint: { data: [...buyPts, ...sellPts] },
          }
        : {
            name: `${baseCoin} 价格`,
            type: "line",
            showSymbol: false,
            smooth: 0.15,
            lineStyle: { width: 2.3, color: dark ? "#f8fafc" : "#0f172a" },
            areaStyle: {
              color: {
                type: "linear",
                x: 0,
                y: 0,
                x2: 0,
                y2: 1,
                colorStops: [
                  { offset: 0, color: dark ? "rgba(20,184,166,0.20)" : "rgba(13,148,136,0.14)" },
                  { offset: 1, color: "rgba(0,0,0,0)" },
                ],
              },
            },
            data: chart.closes,
            markPoint: { data: [...buyPts, ...sellPts] },
          },
      ...chart.overlays.map((ov) => ({
        name: ov.name,
        type: "line" as const,
        showSymbol: false,
        lineStyle: { width: 1.8, color: ov.color },
        data: ov.data,
      })),
    ];

    return {
      animation: false,
      tooltip: {
        trigger: "axis",
        backgroundColor: dark ? "#0f172a" : "#ffffff",
        borderColor: splitColor,
        textStyle: { color: dark ? "#f8fafc" : "#0f172a", fontSize: 12 },
        formatter: (params: unknown) => {
          const arr = Array.isArray(params) ? params : [params];
          const first = arr[0] as { axisValueLabel?: string; dataIndex?: number };
          const idx = first?.dataIndex ?? 0;
          const px = chart.closes[idx];
          const ohlc = chart.ohlc[idx];
          if (!ohlc) return "";
          return [
            `<b>${first?.axisValueLabel}（北京）</b>`,
            `收盘价：<b>${fmtUsd(px)}</b>（约 ${fmtCny(px, fx)}）`,
            `开盘 ${fmtUsd(ohlc[0])} · 最高 ${fmtUsd(ohlc[3])} · 最低 ${fmtUsd(ohlc[2])}`,
          ].join("<br/>");
        },
      },
      legend: { top: 4, textStyle: { color: textColor, fontSize: 12 } },
      grid: { left: 62, right: 20, top: 38, bottom: 42 },
      dataZoom: [
        { type: "inside", start: 40, end: 100 },
        { type: "slider", start: 40, end: 100, height: 16, bottom: 4 },
      ],
      xAxis: { type: "category", data: chart.times, axisLabel: { color: textColor, fontSize: 11 } },
      yAxis: {
        type: "value",
        scale: true,
        splitLine: { lineStyle: { color: splitColor } },
        axisLabel: { color: textColor, fontSize: 11 },
      },
      series,
    };
  }, [chart, chartStyle, dark, fx, baseCoin]);

  if (data && !data.config_status.configured) {
    return (
      <div className="card p-10 text-center max-w-xl mx-auto mt-8">
        <div className="w-14 h-14 rounded-2xl bg-teal-500/15 text-teal-400 flex items-center justify-center mx-auto mb-4">
          <KeyRound className="w-7 h-7" />
        </div>
        <h2 className="text-xl font-bold mb-2">先连接你的 OKX 模拟盘</h2>
        <p className="text-sm text-[var(--text-secondary)] mb-6">
          只需要填一次 OKX 模拟盘凭证，之后自动记住，每次打开直接看盈亏。
        </p>
        <button
          onClick={onOpenConnect}
          className="px-6 py-2.5 rounded-xl bg-teal-600 hover:bg-teal-500 text-white font-semibold text-sm cursor-pointer"
        >
          立即连接模拟盘
        </button>
      </div>
    );
  }

  const runAction = async (fn: () => Promise<FlagshipSnapshot>, okText: string) => {
    setBusy(true);
    setActionMsg(null);
    try {
      const next = await fn();
      onFlagshipUpdated(next);
      setActionMsg({ kind: "ok", text: okText });
      onRefresh();
    } catch (e) {
      setActionMsg({ kind: "err", text: e instanceof Error ? e.message : "操作失败" });
    } finally {
      setBusy(false);
    }
  };

  // Visual gauge position for stop-loss / breakeven / trailing take-profit
  const prot = f?.protection;
  const gaugeMin = -(f?.config.stop_loss_pct || 1.2) - 0.3;
  const gaugeMax = (f?.config.trailing_trigger_pct || 1.5) + 0.8;
  const pctToPos = (pct: number) => Math.max(0, Math.min(100, ((pct - gaugeMin) / (gaugeMax - gaugeMin)) * 100));

  return (
    <div className="space-y-5">
      {/* 1. Three Plain-Chinese Money Cards (USD + CNY) */}
      <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
        {/* Card 1: Total Money */}
        <div className="card p-5 flex flex-col justify-between gap-3">
          <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
            <span className="font-medium">1. 我一共有多少钱（模拟盘）</span>
            <Wallet className="w-4 h-4 text-teal-400" />
          </div>
          <DualMoney usd={acct?.total_eq_usd} rate={fx} size="xl" />
          <div className="text-xs text-[var(--text-secondary)] pt-2 border-t border-[var(--border-card)] flex items-center justify-between tabular-nums">
            <span>
              可用现金：<strong>{fmtUsd(acct?.usdt_avail)}</strong>（约 {fmtCny(acct?.usdt_avail, fx, 0)}）
            </span>
            <button
              onClick={onRefresh}
              disabled={loading}
              className="text-teal-400 hover:underline inline-flex items-center gap-1 cursor-pointer"
            >
              <RefreshCw className={`w-3 h-3 ${loading ? "animate-spin" : ""}`} />
              刷新
            </button>
          </div>
        </div>

        {/* Card 2: How much I bought right now */}
        <div className="card p-5 flex flex-col justify-between gap-3">
          <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
            <span className="font-medium">2. 短线策略现在买了多少</span>
            <span className="px-2 py-0.5 rounded-full bg-[var(--bg-subtle)] text-[11px]">
              {baseCoin} · {f?.config.bar_label || "5 分钟"}
            </span>
          </div>
          {f?.holding ? (
            <>
              <div>
                <div className="text-xl font-bold tabular-nums">
                  买了 {f.position_qty} {baseCoin}
                </div>
                <div className="text-xs text-[var(--text-secondary)] mt-1 tabular-nums">
                  花了 <strong>{fmtUsd(f.cost_basis_usd)}</strong>（约 {fmtCny(f.cost_basis_usd, fx, 0)}）
                </div>
              </div>
              <div className="text-xs text-[var(--text-secondary)] pt-2 border-t border-[var(--border-card)] tabular-nums">
                现在值 <strong>{fmtUsd(livePosVal)}</strong>（约 {fmtCny(livePosVal, fx, 0)}）· 买价 {fmtUsd(f.entry_price)}
              </div>
            </>
          ) : (
            <>
              <div>
                <div className="text-2xl font-bold text-[var(--text-secondary)]">当前空仓（没买）</div>
                <div className="text-xs text-[var(--text-muted)] mt-1">
                  拿着现金观望中 · 下次出手计划买 {fmtUsd(f?.config.order_usdt)}（约 {fmtCny(f?.config.order_usdt, fx, 0)}）
                </div>
              </div>
              <div className="text-xs text-[var(--text-muted)] pt-2 border-t border-[var(--border-card)]">
                好买点出现才出手，绝不盲目追高
              </div>
            </>
          )}
        </div>

        {/* Card 3: How much profit / loss */}
        <div className="card p-5 flex flex-col justify-between gap-3">
          <div className="flex items-center justify-between text-xs text-[var(--text-secondary)]">
            <span className="font-medium">
              3. {f?.holding ? "现在这笔赚了 / 亏了多少" : "策略累计赚了 / 亏了多少"}
            </span>
            <span className="text-[11px] text-[var(--text-muted)]">
              {f?.holding ? `实时 ${fmtSignedPct(liveUnrealPct)}` : `已平 ${f?.closed_trades || 0} 笔`}
            </span>
          </div>
          {(() => {
            const val = f?.holding ? liveUnrealUsd : liveTotalUsd;
            const color = val > 0 ? "text-emerald-400" : val < 0 ? "text-rose-400" : "text-[var(--text-primary)]";
            const verb = val > 0 ? "赚了" : val < 0 ? "亏了" : "持平";
            return (
              <div className={`tabular-nums ${color}`}>
                <div className="text-2xl font-bold">
                  {verb} {fmtSignedUsd(val)}
                </div>
                <div className="text-sm font-semibold opacity-90 mt-0.5">
                  约 {fmtSignedCny(val, fx)}
                  {f?.holding ? `（${fmtSignedPct(liveUnrealPct)}）` : ""}
                </div>
              </div>
            );
          })()}
          <div className="text-xs text-[var(--text-secondary)] pt-2 border-t border-[var(--border-card)] flex items-center justify-between tabular-nums">
            <span>
              已落袋：{fmtSignedUsd(f?.realized_pnl_usd || 0)}（约 {fmtSignedCny(f?.realized_pnl_usd || 0, fx)}）
            </span>
            <span>
              买{f?.buy_count || 0} 卖{f?.sell_count || 0}
              {f?.win_rate_pct !== null && f?.win_rate_pct !== undefined ? ` · 胜率 ${f.win_rate_pct}%` : ""}
            </span>
          </div>
        </div>
      </div>

      {/* 2. Standard Daily Market Info Strip (Open / Prev Close / High / Low / Last / Change) */}
      <div className="card p-4">
        <div className="flex items-center justify-between mb-3">
          <div className="text-xs font-semibold text-[var(--text-secondary)]">
            {baseCoin} 今日常规行情（同时显示美元与人民币 · 1 USD ≈ ¥{fx.toFixed(2)}）
          </div>
          <div className="text-[11px] text-[var(--text-muted)]">北京时间今日日线参考</div>
        </div>
        <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-3">
          <QuoteBox label="最新成交价" usd={currentPx} rate={fx} highlight />
          <QuoteBox label="今日开盘价" usd={daily?.today_open} rate={fx} />
          <QuoteBox label="昨日收盘价" usd={daily?.prev_close} rate={fx} />
          <QuoteBox label="今日最高价" usd={daily?.today_high} rate={fx} tone="up" />
          <QuoteBox label="今日最低价" usd={daily?.today_low} rate={fx} tone="down" />
          <div className="subtle-box p-3 tabular-nums">
            <div className="text-[11px] text-[var(--text-muted)]">今日涨跌</div>
            <div
              className={`text-base font-bold mt-1 ${
                dailyChangeUsd > 0 ? "text-emerald-400" : dailyChangeUsd < 0 ? "text-rose-400" : ""
              }`}
            >
              {fmtSignedPct(dailyChangePct)}
            </div>
            <div className="text-[11px] text-[var(--text-secondary)] mt-0.5">
              {fmtSignedUsd(dailyChangeUsd, 0)} / {fmtSignedCny(dailyChangeUsd, fx, 0)}
            </div>
          </div>
        </div>
      </div>

      {/* 3. What the Single Flagship Strategy Is Doing + Stop-Loss/Trailing-Profit Gauge */}
      <div className="card p-5 border-l-4 border-l-teal-500 space-y-4">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5 max-w-3xl">
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={`inline-flex items-center gap-1.5 text-xs font-semibold px-2.5 py-0.5 rounded-full ${
                  f?.active ? "bg-emerald-500/15 text-emerald-400" : "bg-slate-500/20 text-[var(--text-secondary)]"
                }`}
              >
                <span className={`w-2 h-2 rounded-full ${f?.active ? "bg-emerald-400 animate-pulse" : "bg-slate-500"}`} />
                {f?.active ? "唯一短线旗舰策略 · 自动盯盘中（每 10 秒）" : "自动交易已暂停"}
              </span>
              {f?.summary?.trend && (
                <span
                  className={`text-xs px-2 py-0.5 rounded-full ${
                    f.summary.trend_bullish ? "bg-emerald-500/15 text-emerald-400" : "bg-amber-500/15 text-amber-400"
                  }`}
                >
                  大方向：{f.summary.trend}
                </span>
              )}
              {f?.summary?.htf_label && (
                <span
                  className={`text-xs px-2 py-0.5 rounded-full ${
                    f.summary.htf_bullish ? "bg-teal-500/15 text-teal-400" : "bg-rose-500/15 text-rose-400"
                  }`}
                >
                  {f.summary.htf_label}大周期：{f.summary.htf_bullish ? "放行" : "避险"}
                </span>
              )}
              {typeof f?.summary?.atr_pct === "number" && f.summary.atr_pct > 0 && (
                <span className="text-xs px-2 py-0.5 rounded-full bg-[var(--bg-subtle)] text-[var(--text-secondary)] tabular-nums">
                  波动 ATR {f.summary.atr_pct.toFixed(2)}%
                </span>
              )}
              {f?.checked_bj && <span className="text-[11px] text-[var(--text-muted)]">上次检查 {f.checked_bj}</span>}
            </div>
            <h2 className="text-base sm:text-lg font-bold">{f?.status_text || "正在连接策略引擎…"}</h2>
            {f?.summary?.explanation && (
              <p className="text-xs sm:text-sm text-[var(--text-secondary)] leading-relaxed">{f.summary.explanation}</p>
            )}
          </div>

          <div className="flex flex-wrap items-center gap-2 shrink-0">
            {f?.active ? (
              <button
                disabled={busy}
                onClick={() => runAction(() => api.stopFlagship(), "已暂停自动交易。")}
                className="px-4 py-2 rounded-xl bg-amber-500/15 text-amber-400 hover:bg-amber-500/25 text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
              >
                <Pause className="w-3.5 h-3.5" />
                暂停自动交易
              </button>
            ) : (
              <button
                disabled={busy}
                onClick={() => runAction(() => api.startFlagship(), "已开启自动交易，等待清晰买点。")}
                className="px-4 py-2 rounded-xl bg-teal-600 hover:bg-teal-500 text-white text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
              >
                <Play className="w-3.5 h-3.5" />
                开启自动交易
              </button>
            )}

            {f?.holding && (
              <button
                disabled={busy}
                onClick={() => runAction(() => api.closeNowFlagship(), "已提交市价全部卖出指令。")}
                className="px-4 py-2 rounded-xl bg-rose-600 hover:bg-rose-500 text-white text-xs font-semibold inline-flex items-center gap-1.5 cursor-pointer disabled:opacity-50"
              >
                <LogOut className="w-3.5 h-3.5" />
                立刻全部卖出
              </button>
            )}

            <button
              onClick={onGoOptimize}
              className="px-3.5 py-2 rounded-xl border border-[var(--border-card)] hover:bg-[var(--bg-subtle)] text-xs font-medium cursor-pointer"
            >
              调参优化 →
            </button>
          </div>
        </div>

        {actionMsg && (
          <div
            className={`p-2.5 rounded-lg text-xs ${
              actionMsg.kind === "ok" ? "bg-emerald-500/15 text-emerald-400" : "bg-rose-500/15 text-rose-400"
            }`}
          >
            {actionMsg.text}
          </div>
        )}

        {/* Cooldown Banner (Stop-Loss or Take-Profit) */}
        {(f?.cooldown_remaining_min || 0) > 0 && (
          <div className="subtle-box p-3 flex items-center gap-2 text-xs text-amber-400 border-amber-500/30">
            <Clock className="w-4 h-4 shrink-0" />
            <span>
              {f?.cooldown_kind === "tp" ? (
                <>
                  <strong>止盈休整冷静期生效中（还剩 {f?.cooldown_remaining_min} 分钟）</strong>
                  ：刚刚落袋为安，短暂休整防止高位立刻接回筹码。
                </>
              ) : (
                <>
                  <strong>止损冷静期生效中（还剩 {f?.cooldown_remaining_min} 分钟）</strong>
                  ：刚触发止损后强制暂停买入，彻底杜绝“刚割肉又秒买回接飞刀”。
                </>
              )}
            </span>
          </div>
        )}

        {/* Holding Protection Thermometer Gauge */}
        {f?.holding && prot && (
          <div className="subtle-box p-4 space-y-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="font-semibold flex items-center gap-1.5 text-teal-400">
                <ShieldCheck className="w-4 h-4" />
                当前三级自动保护：{prot.active_exit_label}（触发价 {fmtUsd(prot.active_exit_price)} / 约 {fmtCny(prot.active_exit_price, fx, 0)}）
              </span>
              <span className="text-[var(--text-secondary)] tabular-nums">
                买入后最高曾赚：<strong>{fmtSignedPct(prot.peak_gain_pct)}</strong>（最高价 {fmtUsd(prot.peak_price)}）
              </span>
            </div>

            <div className="relative h-3 rounded-full bg-[var(--bg-card)] border border-[var(--border-card)] overflow-hidden">
              <div
                className="absolute inset-y-0 left-0 bg-rose-500/30"
                style={{ width: `${pctToPos(0)}%` }}
              />
              <div
                className="absolute inset-y-0 bg-emerald-500/30"
                style={{ left: `${pctToPos(0)}%`, right: 0 }}
              />
              {/* Current PnL Marker */}
              <div
                className="absolute top-0 bottom-0 w-1.5 bg-white shadow"
                style={{ left: `calc(${pctToPos(liveUnrealPct)}% - 3px)` }}
                title={`当前 ${fmtSignedPct(liveUnrealPct)}`}
              />
            </div>

            <div className="flex items-center justify-between text-[11px] text-[var(--text-muted)] tabular-nums">
              <span className="text-rose-400">硬止损 -{f.config.stop_loss_pct}% ({fmtUsd(prot.stop_price)})</span>
              <span>买入成本价 ({fmtUsd(prot.entry_price)})</span>
              <span className="text-amber-400">保本盾 +{f.config.breakeven_trigger_pct}%</span>
              <span className="text-emerald-400">追踪止盈 +{f.config.trailing_trigger_pct}%</span>
            </div>
          </div>
        )}
      </div>

      {/* 4. Ultra-Clean Price Chart */}
      <div className="card p-4 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="font-semibold text-sm">
              {baseCoin} 短线走势图（{f?.config.bar_label || "5 分钟"} · 北京时间）
            </h3>
            <p className="text-xs text-[var(--text-muted)]">
              橙线 = 大方向生命线（在线上才买，在线下观望） · 蓝线 = 短线均价线 · 绿/红圆点 = 买卖点
            </p>
          </div>
          <div className="flex rounded-lg bg-[var(--bg-subtle)] p-0.5 border border-[var(--border-card)]">
            <button
              onClick={() => setChartStyle("line")}
              className={`px-2.5 py-1 text-xs rounded-md inline-flex items-center gap-1 cursor-pointer ${
                chartStyle === "line" ? "bg-teal-600 text-white" : "text-[var(--text-secondary)]"
              }`}
            >
              <LineChart className="w-3.5 h-3.5" />
              极简折线
            </button>
            <button
              onClick={() => setChartStyle("candle")}
              className={`px-2.5 py-1 text-xs rounded-md inline-flex items-center gap-1 cursor-pointer ${
                chartStyle === "candle" ? "bg-teal-600 text-white" : "text-[var(--text-secondary)]"
              }`}
            >
              <CandlestickChart className="w-3.5 h-3.5" />
              蜡烛图
            </button>
          </div>
        </div>

        {chart ? (
          <EChart option={chartOption} height={360} />
        ) : (
          <div className="h-[340px] flex items-center justify-center text-sm text-[var(--text-muted)]">
            正在加载短线走势图…
          </div>
        )}
      </div>

      {/* 5. Plain-Chinese Trade Bill */}
      <div className="card p-5">
        <div className="flex flex-wrap items-center justify-between gap-2 mb-3">
          <div>
            <h3 className="font-semibold text-base">大白话买卖账单（仅统计当前最新策略实盘）</h3>
            <p className="text-xs text-[var(--text-muted)]">每一笔买了多少、卖了多少、赚亏几块人民币清清楚楚</p>
          </div>
          {!f?.holding && (f?.bills?.length || 0) > 0 && (
            <button
              type="button"
              disabled={busy}
              onClick={() => runAction(() => api.resetFlagshipLedger(), "已归档旧策略账单，从 0 重新统计最新策略实盘战绩。")}
              className="px-3 py-1.5 rounded-lg border border-[var(--border-card)] hover:bg-[var(--bg-subtle)] text-xs text-[var(--text-secondary)] cursor-pointer disabled:opacity-50"
            >
              归档旧账 · 重新计账
            </button>
          )}
        </div>

        <div className="overflow-x-auto">
          <table className="w-full text-sm text-left">
            <thead>
              <tr className="text-xs text-[var(--text-muted)] border-b border-[var(--border-card)]">
                <th className="pb-2">时间 (北京)</th>
                <th className="pb-2">动作</th>
                <th className="pb-2 text-right">成交单价 ($ / ¥)</th>
                <th className="pb-2 text-right">花了 / 收回 ($ / ¥)</th>
                <th className="pb-2 text-right pr-4">这笔盈亏 ($ / ¥)</th>
                <th className="pb-2 pl-2">原因说明</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-card)] tabular-nums">
              {(f?.bills || []).map((b) => (
                <tr key={b.client_id} className="hover:bg-[var(--bg-subtle)]/40">
                  <td className="py-2.5 text-xs text-[var(--text-secondary)]">{b.time_bj}</td>
                  <td className="py-2.5">
                    <span
                      className={`text-xs font-semibold px-2 py-0.5 rounded-md ${
                        b.side === "buy" ? "bg-emerald-500/15 text-emerald-400" : "bg-rose-500/15 text-rose-400"
                      }`}
                    >
                      {b.side_text} {b.qty > 0 ? `${b.qty} ${baseCoin}` : ""}
                    </span>
                  </td>
                  <td className="py-2.5 text-right text-xs">
                    <div>{b.price_usd > 0 ? fmtUsd(b.price_usd) : "—"}</div>
                    <div className="text-[11px] text-[var(--text-muted)]">
                      {b.price_usd > 0 ? fmtCny(b.price_usd, fx, 0) : ""}
                    </div>
                  </td>
                  <td className="py-2.5 text-right text-xs">
                    <div className="font-medium">{fmtUsd(b.amount_usd)}</div>
                    <div className="text-[11px] text-[var(--text-muted)]">约 {fmtCny(b.amount_usd, fx, 0)}</div>
                  </td>
                  <td className="py-2.5 text-right pr-4 text-xs">
                    {b.pnl_usd !== null ? (
                      <div className={b.pnl_usd >= 0 ? "text-emerald-400 font-semibold" : "text-rose-400 font-semibold"}>
                        <div>
                          {fmtSignedUsd(b.pnl_usd)} ({fmtSignedPct(b.pnl_pct || 0)})
                        </div>
                        <div className="text-[11px]">约 {fmtSignedCny(b.pnl_usd, fx)}</div>
                      </div>
                    ) : (
                      <span className="text-[var(--text-muted)]">—</span>
                    )}
                  </td>
                  <td className="py-2.5 pl-2 text-xs text-[var(--text-secondary)]">{b.reason}</td>
                </tr>
              ))}
              {(!f || f.bills.length === 0) && (
                <tr>
                  <td colSpan={6} className="py-8 text-center text-sm text-[var(--text-muted)]">
                    新旗舰策略刚刚清零启动，目前在耐心等待大方向转好后的第一个高胜率买点（绝不盲目追买）。
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}

function QuoteBox({
  label,
  usd,
  rate,
  highlight = false,
  tone,
}: {
  label: string;
  usd: number | null | undefined;
  rate: number;
  highlight?: boolean;
  tone?: "up" | "down";
}) {
  const color =
    tone === "up"
      ? "text-emerald-400"
      : tone === "down"
      ? "text-rose-400"
      : highlight
      ? "text-teal-400"
      : "";
  return (
    <div className="subtle-box p-3 tabular-nums">
      <div className="text-[11px] text-[var(--text-muted)]">{label}</div>
      <div className={`text-base font-bold mt-1 ${color}`}>{fmtUsd(usd)}</div>
      <div className="text-[11px] text-[var(--text-secondary)] mt-0.5">约 {fmtCny(usd, rate, 0)}</div>
    </div>
  );
}
