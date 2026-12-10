"""Spot backtester with breakeven shield, trailing take-profit, hard stop-loss, and cooldown."""

from __future__ import annotations

from datetime import timedelta
import math
from typing import Any

import pandas as pd

from okx_reader import BARS
from strategies import evaluate_strategy
from strategy_runner import FlagshipConfig


BEIJING_OFFSET = timedelta(hours=8)
_DEFAULT_CFG = FlagshipConfig()


def _fmt_bj(ts: pd.Timestamp) -> str:
    return (ts + BEIJING_OFFSET).strftime("%m-%d %H:%M")


def run_backtest(
    candles: pd.DataFrame,
    strategy_id: str = "flagship_short",
    params: dict[str, Any] | None = None,
    bar: str = _DEFAULT_CFG.bar,
    initial_capital: float = 5000.0,
    order_usdt: float = _DEFAULT_CFG.order_usdt,
    stop_loss_pct: float = _DEFAULT_CFG.stop_loss_pct,
    breakeven_trigger_pct: float = _DEFAULT_CFG.breakeven_trigger_pct,
    breakeven_floor_pct: float = _DEFAULT_CFG.breakeven_floor_pct,
    trailing_trigger_pct: float = _DEFAULT_CFG.trailing_trigger_pct,
    trailing_drop_pct: float = _DEFAULT_CFG.trailing_drop_pct,
    cooldown_bars: int = 6,
    tp_cooldown_bars: int = 0,
    time_stop_bars: int = 0,
    fee_rate: float = 0.001,
    slippage_bps: float = 1.0,
    macro_candles: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Conservative no-lookahead simulation of the 15m Multi-Factor Donchian Breakout + ATR Right-Tail Trailing strategy."""
    if candles is None or len(candles) < 30:
        raise ValueError("历史 K 线数据不足，至少需要 30 根已收盘 K 线。")

    initial_capital = max(100.0, float(initial_capital))
    order_usdt = max(10.0, min(initial_capital, float(order_usdt)))
    sl = max(0.0, float(stop_loss_pct) / 100.0)
    be_trig = max(0.0, float(breakeven_trigger_pct) / 100.0)
    be_floor = max(0.0, float(breakeven_floor_pct) / 100.0)
    tr_trig = max(0.0, float(trailing_trigger_pct) / 100.0)
    tr_drop = max(0.0, float(trailing_drop_pct) / 100.0)
    cooldown_bars = max(0, int(cooldown_bars))
    tp_cooldown_bars = max(0, int(tp_cooldown_bars))
    time_stop_bars = max(0, int(time_stop_bars))
    slip = max(0.0, float(slippage_bps)) / 10000.0

    evaluation = evaluate_strategy(candles, strategy_id, params, bar=bar, macro_candles=macro_candles)
    events = evaluation["events"]
    reasons = evaluation["event_reasons"]
    ev_params = evaluation.get("params") or {}
    sl_atr_mult = float(ev_params.get("sl_atr_mult", 0.0))
    tr_arm_mult = float(ev_params.get("trail_arm_atr_mult", 0.0))
    tr_drop_mult = float(ev_params.get("trail_drop_atr_mult", 0.0))
    atr_abs_list = evaluation.get("atr_abs") or [0.0] * len(candles)
    use_atr_exits = (sl_atr_mult > 0) and (be_trig <= 0.0)

    opens = (candles["开盘"] if "开盘" in candles.columns else candles["open"]).astype(float).tolist()
    closes = (candles["收盘"] if "收盘" in candles.columns else candles["close"]).astype(float).tolist()
    highs = (candles["最高"] if "最高" in candles.columns else candles["high"]).astype(float).tolist()
    lows = (candles["最低"] if "最低" in candles.columns else candles["low"]).astype(float).tolist()
    timestamps = list(candles.index)

    cash = initial_capital
    qty = 0.0
    entry_price = 0.0
    entry_time = ""
    entry_cost = 0.0
    peak_price = 0.0
    entry_atr_abs = 0.0
    entry_idx = -1
    cooldown_until_idx = -1

    first_close = closes[0]
    equity_curve: list[float] = []
    benchmark_curve: list[float] = []
    drawdown_curve: list[float] = []
    times: list[str] = []
    trades: list[dict[str, Any]] = []
    markers: list[dict[str, Any]] = []
    peak_equity = initial_capital

    for i in range(len(closes)):
        open_px = opens[i]
        price = closes[i]
        hi = highs[i]
        lo = lows[i]
        ts_label = _fmt_bj(timestamps[i])
        times.append(ts_label)

        exited_this_bar = False
        if qty > 0:
            # Conservative intra-bar ordering: use ONLY peak known at bar open (prior highs + current open)
            # when testing SL / Trailing / Breakeven against this bar's low. Never assume hi happened before lo.
            known_peak = max(peak_price, open_px)
            known_peak_gain = (known_peak - entry_price) / entry_price
            exit_price = None
            exit_reason = ""
            hit_stop_loss = False
            hit_take_profit = False

            if use_atr_exits and entry_atr_abs > 0:
                # Primary mode: Pure ATR Right-Tail SL + Trailing (NO tight breakeven shield)
                sl_trigger_px = entry_price - sl_atr_mult * entry_atr_abs
                tr_armed = tr_arm_mult > 0 and (known_peak - entry_price) >= tr_arm_mult * entry_atr_abs
                tr_stop_px = known_peak - tr_drop_mult * entry_atr_abs
                if lo <= sl_trigger_px:
                    exit_price = min(open_px, sl_trigger_px) * (1.0 - slip)
                    exit_reason = f"触发 {sl_atr_mult:.1f}×ATR 硬止损"
                    hit_stop_loss = True
                elif tr_armed and tr_drop_mult > 0 and lo <= tr_stop_px:
                    exit_price = min(open_px, tr_stop_px) * (1.0 - slip)
                    exit_reason = f"ATR 右尾追踪止盈（最高 +{known_peak_gain * 100:.2f}%，回撤 {tr_drop_mult:.1f}×ATR 锁利）"
                    hit_take_profit = True
            else:
                # Fallback fixed-% mode (for legacy callers / explicit breakeven tests)
                sl_trigger_px = entry_price * (1.0 - sl)
                if sl > 0 and lo <= sl_trigger_px:
                    exit_price = min(open_px, sl_trigger_px) * (1.0 - slip)
                    exit_reason = f"触发硬止损 (-{stop_loss_pct:.1f}%)"
                    hit_stop_loss = True
                elif tr_trig > 0 and tr_drop > 0 and known_peak_gain >= tr_trig and lo <= known_peak * (1.0 - tr_drop):
                    exit_price = min(open_px, known_peak * (1.0 - tr_drop)) * (1.0 - slip)
                    exit_reason = f"移动追踪止盈（最高 +{known_peak_gain * 100:.2f}%，回撤 {trailing_drop_pct:.2f}% 锁利）"
                    hit_take_profit = True
                elif be_trig > 0 and known_peak_gain >= be_trig and lo <= entry_price * (1.0 + be_floor):
                    exit_price = min(open_px, entry_price * (1.0 + be_floor)) * (1.0 - slip)
                    exit_reason = f"保本锁利离场（曾涨 +{known_peak_gain * 100:.2f}%，守住 +{breakeven_floor_pct:.2f}%）"
                    hit_take_profit = True
                elif time_stop_bars > 0 and entry_idx >= 0 and (i - entry_idx) >= time_stop_bars and max(known_peak_gain, (hi - entry_price) / entry_price) < 0.005 and price < entry_price:
                    exit_price = price * (1.0 - slip)
                    exit_reason = f"滞涨时间止损（持仓 {i - entry_idx} 根未启动，提前小亏撤退）"
                    hit_stop_loss = True
                elif events[i] == -1:
                    exit_price = price * (1.0 - slip)
                    exit_reason = reasons[i] or "跌破生命线趋势离场"

            # Update peak_price AFTER evaluating exits on this bar
            peak_price = max(peak_price, hi)

            if exit_price is not None:
                gross = qty * exit_price
                fee = gross * fee_rate
                proceeds = gross - fee
                pnl = proceeds - entry_cost
                pnl_pct = (pnl / entry_cost * 100.0) if entry_cost > 0 else 0.0
                cash += proceeds
                trades.append({
                    "entry_time": entry_time,
                    "exit_time": ts_label,
                    "entry_price": round(entry_price, 2),
                    "exit_price": round(exit_price, 2),
                    "qty": round(qty, 6),
                    "pnl": round(pnl, 2),
                    "pnl_pct": round(pnl_pct, 2),
                    "reason": exit_reason,
                })
                markers.append({
                    "index": i,
                    "time": ts_label,
                    "side": "sell",
                    "price": round(exit_price, 2),
                    "reason": exit_reason,
                })
                qty = 0.0
                entry_price = 0.0
                entry_cost = 0.0
                peak_price = 0.0
                entry_atr_abs = 0.0
                entry_idx = -1
                exited_this_bar = True
                if hit_stop_loss and cooldown_bars > 0:
                    cooldown_until_idx = i + cooldown_bars
                elif hit_take_profit and tp_cooldown_bars > 0:
                    cooldown_until_idx = i + tp_cooldown_bars

        # Event-driven fresh buy (respecting cooldown, with entry slippage)
        if qty == 0 and not exited_this_bar and i > cooldown_until_idx and events[i] == 1 and cash >= 10.0:
            budget = min(cash, order_usdt)
            fee = budget * fee_rate
            net_spend = budget - fee
            buy_px = price * (1.0 + slip)
            if net_spend > 0 and buy_px > 0:
                qty = net_spend / buy_px
                cash -= budget
                entry_price = buy_px
                peak_price = buy_px
                entry_atr_abs = float(atr_abs_list[i]) if i < len(atr_abs_list) else 0.0
                entry_time = ts_label
                entry_cost = budget
                entry_idx = i
                markers.append({
                    "index": i,
                    "time": ts_label,
                    "side": "buy",
                    "price": round(buy_px, 2),
                    "reason": reasons[i] or "顺势回调买点",
                })

        equity = cash + qty * price
        bench = initial_capital * (price / first_close)
        peak_equity = max(peak_equity, equity)
        dd_pct = ((equity - peak_equity) / peak_equity * 100.0) if peak_equity > 0 else 0.0

        equity_curve.append(round(equity, 2))
        benchmark_curve.append(round(bench, 2))
        drawdown_curve.append(round(dd_pct, 2))

    final_equity = equity_curve[-1]
    total_pnl = final_equity - initial_capital
    total_return_pct = (final_equity / initial_capital - 1.0) * 100.0
    buy_hold_return_pct = (benchmark_curve[-1] / initial_capital - 1.0) * 100.0
    excess_return_pct = total_return_pct - buy_hold_return_pct
    max_drawdown_pct = min(drawdown_curve) if drawdown_curve else 0.0

    eq_series = pd.Series(equity_curve, dtype=float)
    returns = eq_series.pct_change().dropna()
    periods_per_year = BARS.get(bar, BARS["5m"])["periods_per_year"]
    if len(returns) >= 2 and returns.std() > 0:
        ann_vol_pct = float(returns.std() * math.sqrt(periods_per_year) * 100.0)
        sharpe = float((returns.mean() / returns.std()) * math.sqrt(periods_per_year))
    else:
        ann_vol_pct = 0.0
        sharpe = 0.0

    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] <= 0]
    win_rate_pct = (len(wins) / len(trades) * 100.0) if trades else 0.0
    profit_factor = (sum(t["pnl"] for t in wins) / max(abs(sum(t["pnl"] for t in losses)), 1e-9)) if losses else (
        99.0 if wins else 0.0
    )
    closed_pnl_sum = sum(t["pnl"] for t in trades)
    net_per_trade = (closed_pnl_sum / len(trades)) if trades else 0.0
    rt_cost = max(order_usdt * (fee_rate * 2.0 + slip * 2.0), 1e-9)
    net_to_cost_ratio = (net_per_trade / rt_cost) if trades else 0.0

    return {
        "strategy_id": evaluation["strategy_id"],
        "strategy_name": evaluation["strategy_name"],
        "params": evaluation["params"],
        "bar": bar,
        "candle_count": len(closes),
        "metrics": {
            "initial_capital": round(initial_capital, 2),
            "final_equity": round(final_equity, 2),
            "total_pnl": round(total_pnl, 2),
            "total_return_pct": round(total_return_pct, 2),
            "buy_hold_return_pct": round(buy_hold_return_pct, 2),
            "excess_return_pct": round(excess_return_pct, 2),
            "max_drawdown_pct": round(max_drawdown_pct, 2),
            "ann_volatility_pct": round(ann_vol_pct, 2),
            "sharpe_ratio": round(sharpe, 2),
            "trade_count": len(trades),
            "win_rate_pct": round(win_rate_pct, 1),
            "profit_factor": round(min(profit_factor, 99.0), 2),
            "net_per_trade_usd": round(net_per_trade, 2),
            "net_to_cost_ratio": round(net_to_cost_ratio, 2),
            "open_position": qty > 0,
        },
        "series": {
            "times": times,
            "equity": equity_curve,
            "benchmark": benchmark_curve,
            "drawdown": drawdown_curve,
        },
        "markers": markers,
        "trades": list(reversed(trades)),
        "summary": evaluation["summary"],
    }
