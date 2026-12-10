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
  const [bar, setBar] = useState(current?.bar || "15m");
  const [orderUsdt, setOrderUsdt] = useState(current?.order_usdt || 1000);
  const [cooldownMin, setCooldownMin] = useState(current?.cooldown_minutes ?? 90);
  const [donchianPeriod, setDonchianPeriod] = useState(current?.params.donchian_period ?? 30);
  const [trendEma, setTrendEma] = useState(current?.params.trend_ema ?? 100);
  const [slopeBars, setSlopeBars] = useState(current?.params.slope_bars ?? 8);
  const [adxMin, setAdxMin] = useState(current?.params.adx_min ?? 15);
  const [volMult, setVolMult] = useState(current?.params.vol_mult ?? 1.2);
  const [maxBiasAtr, setMaxBiasAtr] = useState(current?.params.max_bias_atr ?? 5.0);
  const [slAtrMult, setSlAtrMult] = useState(current?.params.sl_atr_mult ?? 2.2);
  const [trailArmAtr, setTrailArmAtr] = useState(current?.params.trail_arm_atr_mult ?? 3.2);
  const [trailDropAtr, setTrailDropAtr] = useState(current?.params.trail_drop_atr_mult ?? 1.8);
  const [btLimit, setBtLimit] = useState(2000);

  const [btLoading, setBtLoading] = useState(false);
  const [saveLoading, setSaveLoading] = useState(false);
  const [report, setReport] = useState<BacktestReport | null>(null);
  const [msg, setMsg] = useState<{ kind: "ok" | "err"; text: string } | null>(null);

  const buildParams = (): FlagshipConfig["params"] => ({
    donchian_period: donchianPeriod,
    trend_ema: trendEma,
    slope_bars: slopeBars,
    adx_min: adxMin,
    vol_mult: volMult,
    max_bias_atr: maxBiasAtr,
    atr_period: 14,
    sl_atr_mult: slAtrMult,
    trail_arm_atr_mult: trailArmAtr,
    trail_drop_atr_mult: trailDropAtr,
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
        stop_loss_pct: 2.5,
        breakeven_trigger_pct: 0.0,
        breakeven_floor_pct: 0.0,
        trailing_trigger_pct: 4.0,
        trailing_drop_pct: 2.5,
        cooldown_minutes: cooldownMin,
        tp_cooldown_minutes: 0,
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
    setCooldownMin(current.cooldown_minutes);
    setDonchianPeriod(current.params.donchian_period ?? 30);
    setTrendEma(current.params.trend_ema ?? 100);
    setSlopeBars(current.params.slope_bars ?? 8);
    setAdxMin(current.params.adx_min ?? 15);
    setVolMult(current.params.vol_mult ?? 1.2);
    setMaxBiasAtr(current.params.max_bias_atr ?? 5.0);
    setSlAtrMult(current.params.sl_atr_mult ?? 2.2);
    setTrailArmAtr(current.params.trail_arm_atr_mult ?? 3.2);
    setTrailDropAtr(current.params.trail_drop_atr_mult ?? 1.8);
  }, [cfgKey]);

  const handleSave = async () => {
    setSaveLoading(true);
    setMsg(null);
    try {
      const next = await api.updateFlagshipConfig({
        instrument,
        bar,
        order_usdt: orderUsdt,
        stop_loss_pct: 2.5,
        breakeven_trigger_pct: 0.0,
        breakeven_floor_pct: 0.0,
        trailing_trigger_pct: 4.0,
        trailing_drop_pct: 2.5,
        cooldown_minutes: cooldownMin,
        tp_cooldown_minutes: 0,
        params: buildParams(),
      });
      onFlagshipUpdated(next);
      setMsg({ kind: "ok", text: "参数已保存并热更新到正在运行的 15m 多因子短线旗舰策略！" });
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
            <h2 className="font-bold text-base">15m 唐奇安多因子突破 · 旗舰短线策略</h2>
            <p className="text-xs text-[var(--text-secondary)]">五因子协同 + 纯 ATR 右尾追踪 · 弱市自动空仓</p>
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
            <label className="block text-xs text-[var(--text-secondary)] mb-1">策略周期</label>
            <select
              value={bar}
              onChange={(e) => setBar(e.target.value)}
              className="w-full rounded-lg px-2.5 py-2 text-sm bg-[var(--bg-subtle)] border border-[var(--border-card)]"
            >
              <option value="15m">15 分钟（短线旗舰推荐）</option>
              <option value="1H">1 小时</option>
              <option value="4H">4 小时（长波段）</option>
              <option value="5m">5 分钟</option>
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
            <span>纯 ATR 右尾止损与追踪止盈（已停用保本盾防掐断大波）</span>
          </div>
          <div className="grid grid-cols-2 gap-3">
            <NumField label="硬止损倍数 (ATR)" help="默认 2.2×ATR 止损" value={slAtrMult} step={0.1} onChange={setSlAtrMult} />
            <NumField label="追踪启动倍数 (ATR)" help="默认浮盈 3.2×ATR 启动" value={trailArmAtr} step={0.1} onChange={setTrailArmAtr} />
            <NumField label="追踪回撤倍数 (ATR)" help="默认回撤 1.8×ATR 落袋" value={trailDropAtr} step={0.1} onChange={setTrailDropAtr} />
            <NumField label="止损冷静期 (分钟)" help="15m 默认 90 分（6 根）" value={cooldownMin} step={15} onChange={setCooldownMin} />
          </div>
        </div>

        <div className="space-y-2.5 pt-2 border-t border-[var(--border-card)]">
          <div className="text-xs font-semibold text-[var(--text-secondary)]">五因子入场门控（趋势 / 突破 / 动能 / 放量 / 防追高）</div>
          <div className="grid grid-cols-2 gap-3">
            <NumField label="唐奇安突破周期 (DC)" help="突破前 N 根最高点（默认 30）" value={donchianPeriod} step={2} onChange={setDonchianPeriod} />
            <NumField label="大方向生命线 (EMA)" help="15m EMA100 ≈ 25 小时生命线" value={trendEma} step={5} onChange={setTrendEma} />
            <NumField label="生命线斜率窗口 (根)" help="15m 默认 8 根（2 小时斜率>=0）" value={slopeBars} step={1} onChange={setSlopeBars} />
            <NumField label="趋势动能门槛 (ADX14)" help="默认 >= 15 过滤无方向横盘" value={adxMin} step={1} onChange={setAdxMin} />
            <NumField label="放量确认倍数" help="默认 >= 1.2 倍 20 根均量" value={volMult} step={0.1} onChange={setVolMult} />
            <NumField label="防追高乖离上限 (ATR)" help="距生命线超 N×ATR 拒追顶（默认 5.0）" value={maxBiasAtr} step={0.5} onChange={setMaxBiasAtr} />
          </div>
        </div>

        <div className="space-y-2 pt-2">
          <div className="flex items-center justify-between text-xs">
            <span className="text-[var(--text-secondary)]">回测历史窗口</span>
            <div className="inline-flex rounded-lg bg-[var(--bg-subtle)] p-0.5 border border-[var(--border-card)]">
              {[
                { val: 672, label: "近 7 天 (672根)" },
                { val: 2000, label: "近 21 天 (2000根)" },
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
            {btLoading ? `正在用最近 ${btLimit} 根历史 K 线保守回测…` : `1. 用最近 ${btLimit} 根历史数据验证这套参数`}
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
            <div className="text-xs text-[var(--text-secondary)]">胜率 / 每笔净收益成本比</div>
            <div className="text-xl font-bold mt-1">
              {m ? `${m.win_rate_pct}%` : "—"}
              {m && m.net_to_cost_ratio !== undefined && (
                <span className={`text-sm ml-2 ${m.net_to_cost_ratio >= 0.5 ? "text-emerald-400" : "text-rose-400"}`}>
                  ({m.net_to_cost_ratio >= 0 ? "+" : ""}{m.net_to_cost_ratio.toFixed(2)}x)
                </span>
              )}
            </div>
            <div className="text-xs text-rose-400 mt-0.5">
              {m ? `最大回撤 ${m.max_drawdown_pct.toFixed(2)}% · 共 ${m.trade_count} 笔` : "—"}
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
