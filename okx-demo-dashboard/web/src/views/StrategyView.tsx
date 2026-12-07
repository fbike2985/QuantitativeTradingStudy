import { useEffect, useMemo, useState } from "react";
import type { EChartsOption } from "echarts";
import { CheckCircle2, ShieldAlert, Sliders, TrendingUp } from "lucide-react";
import { api, BacktestReport, DashboardData, FlagshipConfig, FlagshipSnapshot } from "../api";
import { AiCoachPanel } from "../components/AiCoachPanel";
import { fmtCny, fmtSignedCny, fmtSignedPct, fmtSignedUsd, fmtUsd } from "../components/DualMoney";
import { EChart } from "../components/EChart";

interface StrategyViewProps {
  dark: boolean;
  data: DashboardData | null;
  onFlagshipUpdated: (f: FlagshipSnapshot) => void;
  onRefreshDashboard: () => void;
}

export function StrategyView({ dark, data, onFlagshipUpdated, onRefreshDashboard }: StrategyViewProps) {
  const fx = data?.fx.rate || 7.25;
  const current = data?.flagship.config;

  const [instrument, setInstrument] = useState(current?.instrument || "BTC-USDT");
  const [bar, setBar] = useState(current?.bar || "5m");
  const [orderUsdt, setOrderUsdt] = useState(current?.order_usdt || 1000);
  const [stopLossPct, setStopLossPct] = useState(current?.stop_loss_pct || 1.2);
  const [beTrigger, setBeTrigger] = useState(current?.breakeven_trigger_pct || 0.8);
  const [beFloor, setBeFloor] = useState(current?.breakeven_floor_pct || 0.2);
  const [trTrigger, setTrTrigger] = useState(current?.trailing_trigger_pct || 1.5);
  const [trDrop, setTrDrop] = useState(current?.trailing_drop_pct || 0.5);
  const [cooldownMin, setCooldownMin] = useState(current?.cooldown_minutes ?? 20);
  const [tpCooldownMin, setTpCooldownMin] = useState(current?.tp_cooldown_minutes ?? 15);
  const [trendEma, setTrendEma] = useState(current?.params.trend_ema || 40);
  const [pullbackEma, setPullbackEma] = useState(current?.params.pullback_ema || 11);
  const [rsiEntry, setRsiEntry] = useState(current?.params.rsi_entry || 56);
  const [volMult, setVolMult] = useState(current?.params.vol_mult || 0.65);
  const [maxBiasPct, setMaxBiasPct] = useState(current?.params.max_bias_pct ?? 1.6);
  const [htfFilter, setHtfFilter] = useState((current?.params.htf_filter ?? 1) === 1);
  const [btLimit, setBtLimit] = useState(288);

  const [btLoading, setBtLoading] = useState(false);
  const [saveLoading, setSaveLoading] = useState(false);
  const [report, setReport] = useState<BacktestReport | null>(null);
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const buildParams = (): FlagshipConfig["params"] => ({
    trend_ema: trendEma,
    pullback_ema: pullbackEma,
    rsi_period: 7,
    rsi_entry: rsiEntry,
    vol_mult: volMult,
    max_bias_pct: maxBiasPct,
    htf_filter: htfFilter ? 1 : 0,
  });

  const handleBacktest = async (overrideLimit?: number) => {
    const useLimit = overrideLimit ?? btLimit;
    setBtLoading(true);
    setMsg(null);
    try {
      const res = await api.runBacktest({
        instrument,
        bar,
        limit: useLimit,
        params: buildParams(),
        initial_capital: 5000,
        order_usdt: orderUsdt,
        stop_loss_pct: stopLossPct,
        breakeven_trigger_pct: beTrigger,
        breakeven_floor_pct: beFloor,
        trailing_trigger_pct: trTrigger,
        trailing_drop_pct: trDrop,
        cooldown_minutes: cooldownMin,
        tp_cooldown_minutes: tpCooldownMin,
      });
      setReport(res);
    } catch (e) {
      setMsg({ kind: "err", text: e instanceof Error ? e.message : "历史测试失败" });
    } finally {
      setBtLoading(false);
    }
  };

  useEffect(() => {
    handleBacktest();
  }, []);

  // Automatically sync form inputs when AI auto-updates or user applies an AI suggestion
  const cfgKey = current ? JSON.stringify(current) : "";
  useEffect(() => {
    if (!current) return;
    setInstrument(current.instrument);
    setBar(current.bar);
    setOrderUsdt(current.order_usdt);
    setStopLossPct(current.stop_loss_pct);
    setBeTrigger(current.breakeven_trigger_pct);
    setBeFloor(current.breakeven_floor_pct);
    setTrTrigger(current.trailing_trigger_pct);
    setTrDrop(current.trailing_drop_pct);
    setCooldownMin(current.cooldown_minutes);
    setTpCooldownMin(current.tp_cooldown_minutes ?? 15);
    setTrendEma(current.params.trend_ema);
    setPullbackEma(current.params.pullback_ema);
    setRsiEntry(current.params.rsi_entry);
    setVolMult(current.params.vol_mult);
    setMaxBiasPct(current.params.max_bias_pct ?? 1.6);
    setHtfFilter((current.params.htf_filter ?? 1) === 1);
  }, [cfgKey]);

  const handleSave = async () => {
    setSaveLoading(true);
    setMsg(null);
    try {
      const next = await api.updateFlagshipConfig({
        instrument,
        bar,
        order_usdt: orderUsdt,
        stop_loss_pct: stopLossPct,
        breakeven_trigger_pct: beTrigger,
        breakeven_floor_pct: beFloor,
        trailing_trigger_pct: trTrigger,
        trailing_drop_pct: trDrop,
        cooldown_minutes: cooldownMin,
        tp_cooldown_minutes: tpCooldownMin,
        params: buildParams(),
      });
      onFlagshipUpdated(next);
      setMsg({ kind: "ok", text: "参数已保存并热更新到正在运行的短线旗舰策略！" });
    } catch (e) {
      setMsg({ kind: "err", text: e instanceof Error ? e.message : "保存失败" });
    } finally {
      setSaveLoading(false);
    }
  };

  const equityOption: EChartsOption = useMemo(() => {
    if (!report) return {};
    const textColor = dark ? "#94a3b8" : "#475569";
    const splitColor = dark ? "#1e293b" : "#e2e8f0";
    return {
      animation: false,
      tooltip: {
        trigger: "axis",
        backgroundColor: dark ? "#0f172a" : "#ffffff",
        borderColor: splitColor,
        textStyle: { color: dark ? "#f8fafc" : "#0f172a", fontSize: 12 },
      },
      legend: { top: 4, textStyle: { color: textColor, fontSize: 12 } },
      grid: { left: 60, right: 20, top: 36, bottom: 28 },
      xAxis: { type: "category", data: report.series.times, axisLabel: { color: textColor, fontSize: 11 } },
      yAxis: {
        type: "value",
        scale: true,
        splitLine: { lineStyle: { color: splitColor } },
        axisLabel: { color: textColor, fontSize: 11 },
      },
      series: [
        {
          name: "本策略资金曲线 (U)",
          type: "line",
          showSymbol: false,
          lineStyle: { color: "#14b8a6", width: 2.5 },
          data: report.series.equity,
        },
        {
          name: "买着不动对照 (U)",
          type: "line",
          showSymbol: false,
          lineStyle: { color: "#94a3b8", width: 1.6, type: "dashed" },
          data: report.series.benchmark,
        },
      ],
    };
  }, [report, dark]);

  const m = report?.metrics;

  return (
    <div className="space-y-5">
      <AiCoachPanel
        initial={data?.ai_review}
        onParamsMayHaveUpdated={() => {
          onRefreshDashboard();
          setTimeout(handleBacktest, 400);
        }}
      />

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-5">
      {/* Left: Plain-Chinese Parameter Tuning */}
      <div className="lg:col-span-5 card p-5 space-y-4">
        <div className="flex items-center gap-2">
          <Sliders className="w-4 h-4 text-teal-400" />
          <div>
            <h2 className="font-bold text-base">持续优化「唯一短线旗舰策略」</h2>
            <p className="text-xs text-[var(--text-secondary)]">调整参数 → 先用历史数据验证 → 满意再一键应用</p>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="block text-xs text-[var(--text-secondary)] mb-1">交易币种</label>
            <select
              value={instrument}
              onChange={(e) => setInstrument(e.target.value)}
              className="w-full rounded-lg px-2.5 py-2 text-sm bg-[var(--bg-subtle)] border border-[var(--border-card)]"
            >
              {["BTC-USDT", "ETH-USDT", "SOL-USDT"].map((i) => (
                <option key={i} value={i}>
                  {i}
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="block text-xs text-[var(--text-secondary)] mb-1">短线周期</label>
            <select
              value={bar}
              onChange={(e) => setBar(e.target.value)}
              className="w-full rounded-lg px-2.5 py-2 text-sm bg-[var(--bg-subtle)] border border-[var(--border-card)]"
            >
              <option value="1m">1 分钟（超短）</option>
              <option value="3m">3 分钟</option>
              <option value="5m">5 分钟（推荐）</option>
              <option value="15m">15 分钟</option>
            </select>
          </div>
        </div>

        <div>
          <div className="flex items-center justify-between text-xs mb-1">
            <span className="text-[var(--text-secondary)]">每次自动买多少钱 (USDT)</span>
            <span className="text-teal-400 font-semibold tabular-nums">约 {fmtCny(orderUsdt, fx, 0)}</span>
          </div>
          <input
            type="number"
            min={50}
            step={100}
            value={orderUsdt}
            onChange={(e) => setOrderUsdt(Number(e.target.value))}
            className="w-full rounded-lg px-3 py-2 text-sm bg-[var(--bg-subtle)] border border-[var(--border-card)] tabular-nums"
          />
        </div>

        <div className="space-y-2.5 pt-2 border-t border-[var(--border-card)]">
          <div className="flex items-center gap-1.5 text-xs font-semibold text-amber-400">
            <ShieldAlert className="w-3.5 h-3.5" />
            <span>三级保护与防接飞刀设置</span>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <NumField label="硬止损线 (%)" help="亏这么多立刻割肉" value={stopLossPct} step={0.1} onChange={setStopLossPct} />
            <NumField label="止损冷静期 (分钟)" help="割肉后多久禁止再买" value={cooldownMin} step={5} onChange={setCooldownMin} />
            <NumField label="止盈冷静期 (分钟)" help="止盈落袋后防高位秒接回" value={tpCooldownMin} step={5} onChange={setTpCooldownMin} />
            <NumField label="保本触发涨幅 (%)" help="涨到这开启保本盾" value={beTrigger} step={0.1} onChange={setBeTrigger} />
            <NumField label="保本底线 (%)" help="最差守住这点利润" value={beFloor} step={0.05} onChange={setBeFloor} />
            <NumField label="追踪止盈触发 (%)" help="涨到这开始盯最高价" value={trTrigger} step={0.1} onChange={setTrTrigger} />
            <NumField label="最高点回撤卖出 (%)" help="从高点跌这么多落袋" value={trDrop} step={0.05} onChange={setTrDrop} />
          </div>
        </div>

        <div className="space-y-2.5 pt-2 border-t border-[var(--border-card)]">
          <div className="text-xs font-semibold text-[var(--text-secondary)]">买点灵敏度与防追高门控</div>
          <div className="grid grid-cols-2 gap-3">
            <NumField label="大方向生命线 (EMA)" help="默认 40~45，越大越稳" value={trendEma} step={5} onChange={setTrendEma} />
            <NumField label="短线均价线 (EMA)" help="默认 11~12，回踩这里买" value={pullbackEma} step={1} onChange={setPullbackEma} />
            <NumField label="回调强弱上限 (RSI)" help="越低越保守，默认 55" value={rsiEntry} step={2} onChange={setRsiEntry} />
            <NumField label="成交量倍数要求" help="默认 0.65，过滤死盘" value={volMult} step={0.05} onChange={setVolMult} />
            <NumField label="防追高乖离上限 (%)" help="高于生命线超此值不追" value={maxBiasPct} step={0.1} onChange={setMaxBiasPct} />
            <div className="flex flex-col justify-end pb-1">
              <label className="inline-flex items-center gap-2 text-xs font-medium cursor-pointer">
                <input type="checkbox" checked={htfFilter} onChange={(e) => setHtfFilter(e.target.checked)} />
                <span>开启 15 分钟大周期共振</span>
              </label>
              <div className="text-[11px] text-[var(--text-muted)] mt-0.5">大周期阴跌时屏蔽假反弹</div>
            </div>
          </div>
        </div>

        <div className="space-y-2 pt-2">
          <div className="flex items-center justify-between text-xs">
            <span className="text-[var(--text-secondary)]">回测历史窗口</span>
            <div className="inline-flex rounded-lg bg-[var(--bg-subtle)] p-0.5 border border-[var(--border-card)]">
              {[
                { val: 288, label: "近 24 小时 (288根)" },
                { val: 720, label: "近 2.5 天 (720根)" },
              ].map((opt) => (
                <button
                  key={opt.val}
                  type="button"
                  onClick={() => {
                    setBtLimit(opt.val);
                    handleBacktest(opt.val);
                  }}
                  className={`px-2.5 py-1 rounded-md cursor-pointer ${
                    btLimit === opt.val ? "bg-teal-600 text-white font-semibold" : "text-[var(--text-secondary)]"
                  }`}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          </div>
          <button
            onClick={() => handleBacktest()}
            disabled={btLoading}
            className="w-full py-2.5 rounded-xl bg-teal-600 hover:bg-teal-500 text-white text-sm font-semibold flex items-center justify-center gap-2 cursor-pointer disabled:opacity-50"
          >
            <TrendingUp className="w-4 h-4" />
            {btLoading ? `正在用最近 ${btLimit} 根短线数据测试…` : `1. 用最近 ${btLimit} 根历史数据测试这套参数`}
          </button>
          <button
            onClick={handleSave}
            disabled={saveLoading}
            className="w-full py-2.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white text-sm font-semibold flex items-center justify-center gap-2 cursor-pointer disabled:opacity-50"
          >
            <CheckCircle2 className="w-4 h-4" />
            {saveLoading ? "正在保存生效…" : "2. 保存并应用到实盘自动交易"}
          </button>
        </div>

        {msg && (
          <div
            className={`p-2.5 rounded-lg text-xs ${
              msg.kind === "ok" ? "bg-emerald-500/15 text-emerald-400" : "bg-rose-500/15 text-rose-400"
            }`}
          >
            {msg.text}
          </div>
        )}
      </div>

      {/* Right: Plain-Chinese Backtest Results (USD + CNY) */}
      <div className="lg:col-span-7 space-y-4">
        <div className="grid grid-cols-2 sm:grid-cols-3 gap-3">
          <div className="card p-4 tabular-nums">
            <div className="text-xs text-[var(--text-secondary)]">历史模拟盈亏</div>
            <div
              className={`text-xl font-bold mt-1 ${
                (m?.total_pnl || 0) > 0 ? "text-emerald-400" : (m?.total_pnl || 0) < 0 ? "text-rose-400" : ""
              }`}
            >
              {m ? fmtSignedUsd(m.total_pnl) : "—"}
            </div>
            <div className="text-xs text-[var(--text-muted)] mt-0.5">
              {m ? `约 ${fmtSignedCny(m.total_pnl, fx)}（${fmtSignedPct(m.total_return_pct)}）` : "—"}
            </div>
          </div>

          <div className="card p-4 tabular-nums">
            <div className="text-xs text-[var(--text-secondary)]">对比买着不动</div>
            <div
              className={`text-xl font-bold mt-1 ${
                (m?.excess_return_pct || 0) >= 0 ? "text-emerald-400" : "text-rose-400"
              }`}
            >
              {m ? `${m.excess_return_pct >= 0 ? "跑赢" : "跑输"} ${Math.abs(m.excess_return_pct).toFixed(2)}%` : "—"}
            </div>
            <div className="text-xs text-[var(--text-muted)] mt-0.5">
              {m ? `直接拿着不动 ${fmtSignedPct(m.buy_hold_return_pct)}` : "—"}
            </div>
          </div>

          <div className="card p-4 tabular-nums">
            <div className="text-xs text-[var(--text-secondary)]">胜率 / 最大回撤</div>
            <div className="text-xl font-bold mt-1">{m ? `${m.win_rate_pct}%` : "—"}</div>
            <div className="text-xs text-rose-400 mt-0.5">
              {m ? `最惨回撤 ${m.max_drawdown_pct.toFixed(2)}% · 共 ${m.trade_count} 笔` : "—"}
            </div>
          </div>
        </div>

        <div className="card p-4">
          <h3 className="font-semibold text-sm mb-1">模拟资金曲线对比（起始 5,000 U ≈ ¥{Math.round(5000 * fx).toLocaleString()}）</h3>
          <p className="text-xs text-[var(--text-muted)] mb-2">
            绿线在灰线上面，说明这套短线策略比“傻拿着不动”更稳、赚得更多（或跌得更少）
          </p>
          {report ? (
            <EChart option={equityOption} height={290} />
          ) : (
            <div className="h-[280px] flex items-center justify-center text-sm text-[var(--text-muted)]">正在计算历史曲线…</div>
          )}
        </div>

        <div className="card p-4">
          <h3 className="font-semibold text-sm mb-2">历史测试成交明细（{report?.trades.length || 0} 笔）</h3>
          <div className="overflow-x-auto max-h-[260px] overflow-y-auto">
            <table className="w-full text-xs text-left">
              <thead>
                <tr className="text-[var(--text-muted)] border-b border-[var(--border-card)]">
                  <th className="pb-2">买入 → 卖出时间</th>
                  <th className="pb-2 text-right">买价 → 卖价</th>
                  <th className="pb-2 text-right pr-4">盈亏 ($ / ¥)</th>
                  <th className="pb-2 pl-2">卖出原因</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-card)] tabular-nums">
                {(report?.trades || []).map((t, idx) => (
                  <tr key={idx}>
                    <td className="py-2 text-[var(--text-secondary)]">
                      {t.entry_time} → {t.exit_time}
                    </td>
                    <td className="py-2 text-right">
                      {fmtUsd(t.entry_price)} → {fmtUsd(t.exit_price)}
                    </td>
                    <td
                      className={`py-2 text-right pr-4 font-semibold ${
                        t.pnl >= 0 ? "text-emerald-400" : "text-rose-400"
                      }`}
                    >
                      {fmtSignedUsd(t.pnl)} / {fmtSignedCny(t.pnl, fx)}
                    </td>
                    <td className="py-2 pl-2 text-[var(--text-secondary)]">{t.reason}</td>
                  </tr>
                ))}
                {(!report || report.trades.length === 0) && (
                  <tr>
                    <td colSpan={4} className="py-6 text-center text-[var(--text-muted)]">
                      最近这段行情偏弱下跌，策略全程空仓避险没有乱出手（0 亏损）。可调高「低吸强弱上限」或换其他币种测试。
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    </div>
    </div>
  );
}

function NumField({
  label,
  help,
  value,
  step,
  onChange,
}: {
  label: string;
  help: string;
  value: number;
  step: number;
  onChange: (v: number) => void;
}) {
  return (
    <div>
      <label className="block text-xs text-[var(--text-primary)] mb-0.5">{label}</label>
      <div className="text-[11px] text-[var(--text-muted)] mb-1">{help}</div>
      <input
        type="number"
        step={step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
        className="w-full rounded-lg px-2.5 py-1.5 text-sm bg-[var(--bg-subtle)] border border-[var(--border-card)] tabular-nums"
      />
    </div>
  );
}
