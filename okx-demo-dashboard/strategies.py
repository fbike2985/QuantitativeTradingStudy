"""Flagship 15m Multi-Factor Donchian Breakout + ADX + Anti-Chase + Pure ATR Right-Tail Strategy (Zero-Lookahead)."""

from __future__ import annotations

from datetime import timedelta
import math
from typing import Any

import numpy as np
import pandas as pd


BEIJING_OFFSET = timedelta(hours=8)

STRATEGIES: dict[str, dict[str, Any]] = {
    "flagship_short": {
        "id": "flagship_short",
        "name": "15m 唐奇安多因子突破 · 旗舰短线策略",
        "short_name": "15m 多因子短线旗舰",
        "tagline": "五因子协同（EMA100 趋势斜率 + 唐奇安 30 突破 + ADX 动能 + 放量 + 防追高乖离），纯 ATR 右尾追踪锁大波",
        "suitable_for": "专注 BTC-USDT 15 分钟短线主升段（约 2~3 笔/周），避开 5 分钟手续费磨损与熊市阴跌",
        "description": (
            "1）大方向门控：15m 收盘站稳 EMA100（约 25 小时生命线）且近 8 根斜率向上，大跌市自动空仓；"
            "2）有效突破与量能：收盘放量（≥1.2 倍均量）突破近 30 根 K 线最高点（唐奇安上轨），且 ADX(14) ≥ 15 过滤无方向横盘；"
            "3）防追高乖离：收盘距生命线不超过 5.0×ATR，绝不在脉冲末端接盘；"
            "4）纯 ATR 右尾退出：2.2×ATR 硬止损控回撤，浮盈达 3.2×ATR 启动 1.8×ATR 移动追踪，让短线主升段利润充分奔跑。"
        ),
        "subchart": None,
        "params": [
            {"key": "donchian_period", "label": "唐奇安突破周期 (DC)", "type": "int", "default": 30, "min": 10, "max": 60, "step": 2, "help": "收盘突破前 N 根 K 线最高价才触发顺势买点（15m 默认 30 根 = 7.5 小时）"},
            {"key": "trend_ema", "label": "大方向生命线 (EMA)", "type": "int", "default": 100, "min": 20, "max": 200, "step": 5, "help": "15m EMA100 ≈ 25 小时趋势生命线；低于生命线或斜率向下时全面空仓"},
            {"key": "slope_bars", "label": "生命线斜率窗口 (根)", "type": "int", "default": 8, "min": 1, "max": 30, "step": 1, "help": "生命线须不低于前 N 根数值（15m 默认 8 根 = 2 小时），屏蔽熊市假反弹"},
            {"key": "adx_min", "label": "趋势动能门槛 (ADX14)", "type": "float", "default": 15.0, "min": 0.0, "max": 40.0, "step": 1.0, "help": "Wilder ADX(14) 须不低于该值（默认 15），过滤无趋势死鱼盘"},
            {"key": "vol_mult", "label": "放量确认倍数", "type": "float", "default": 1.2, "min": 0.0, "max": 3.0, "step": 0.1, "help": "突破 K 线成交量须不低于近 20 根均量的该倍数（默认 1.2 倍）"},
            {"key": "max_bias_atr", "label": "防追高乖离上限 (ATR)", "type": "float", "default": 5.0, "min": 0.0, "max": 12.0, "step": 0.5, "help": "收盘距生命线超过 N×ATR 时拒绝追顶接盘（0 表示关闭，默认 5.0 ATR）"},
            {"key": "atr_period", "label": "波动率周期 (ATR)", "type": "int", "default": 14, "min": 5, "max": 30, "step": 1, "help": "用于计算自适应止损与移动追踪止盈的真实波幅周期（默认 14）"},
            {"key": "sl_atr_mult", "label": "硬止损倍数 (ATR)", "type": "float", "default": 2.2, "min": 0.8, "max": 4.0, "step": 0.1, "help": "入场后跌破 入场价 - N×ATR 立刻止损（默认 2.2 ATR）"},
            {"key": "trail_arm_atr_mult", "label": "追踪启动倍数 (ATR)", "type": "float", "default": 3.2, "min": 1.0, "max": 6.0, "step": 0.1, "help": "浮盈达到 N×ATR 后启动移动追踪止盈，不提前保本掐断主升浪（默认 3.2 ATR）"},
            {"key": "trail_drop_atr_mult", "label": "追踪回撤倍数 (ATR)", "type": "float", "default": 1.8, "min": 0.5, "max": 4.0, "step": 0.1, "help": "启动追踪后，从最高点回撤超过 N×ATR 时锁利离场（默认 1.8 ATR）"},
        ],
    },
}


def list_strategies() -> list[dict[str, Any]]:
    return list(STRATEGIES.values())


def normalize_params(strategy_id: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    if strategy_id not in STRATEGIES:
        strategy_id = "flagship_short"
    spec = STRATEGIES[strategy_id]
    incoming = params or {}
    clean: dict[str, Any] = {}
    for p in spec["params"]:
        key = p["key"]
        raw = incoming.get(key, p["default"])
        if raw is None:
            raw = p["default"]
        if p["type"] == "int":
            val = int(round(float(raw)))
            val = max(p["min"], min(p["max"], val))
            clean[key] = val
        elif p["type"] == "float":
            val = float(raw)
            val = round(max(p["min"], min(p["max"], val)), 2)
            clean[key] = val
        else:
            clean[key] = raw
    if clean["trail_drop_atr_mult"] >= clean["trail_arm_atr_mult"]:
        clean["trail_drop_atr_mult"] = round(max(0.5, clean["trail_arm_atr_mult"] - 0.5), 2)
    return clean


def _clean_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if (math.isnan(f) or math.isinf(f)) else round(f, 4)


def _fmt_bj(ts: pd.Timestamp) -> str:
    return (ts + BEIJING_OFFSET).strftime("%m-%d %H:%M")


def _col(candles: pd.DataFrame, cn: str, en: str) -> pd.Series:
    return candles[cn].astype(float) if cn in candles.columns else candles[en].astype(float)


def _compute_rsi(close: pd.Series, period: int) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, min_periods=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0.0, float("nan"))
    rsi = 100.0 - (100.0 / (1.0 + rs))
    return rsi.where(avg_loss != 0, 100.0).where(avg_gain.notna())


def _compute_atr(candles: pd.DataFrame, period: int = 14) -> tuple[pd.Series, pd.Series]:
    close = _col(candles, "收盘", "close")
    high = _col(candles, "最高", "high")
    low = _col(candles, "最低", "low")
    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    atr_abs = tr.ewm(alpha=1.0 / period, min_periods=min(period, max(2, len(close))), adjust=False).mean().fillna(0.0)
    atr_pct = (atr_abs / close.replace(0.0, float("nan")) * 100.0).fillna(0.0)
    return atr_abs, atr_pct


def _compute_atr_pct(candles: pd.DataFrame, period: int = 14) -> pd.Series:
    return _compute_atr(candles, period)[1]


def _compute_adx(candles: pd.DataFrame, period: int = 14) -> pd.Series:
    """Wilder's ADX(14) directional trend-strength factor (strictly causal, zero-lookahead)."""
    close = _col(candles, "收盘", "close")
    high = _col(candles, "最高", "high")
    low = _col(candles, "最低", "low")
    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=candles.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=candles.index)
    min_p = min(period, max(2, len(close)))
    tr_s = tr.ewm(alpha=1.0 / period, min_periods=min_p, adjust=False).mean().replace(0.0, float("nan"))
    plus_di = 100.0 * plus_dm.ewm(alpha=1.0 / period, min_periods=min_p, adjust=False).mean() / tr_s
    minus_di = 100.0 * minus_dm.ewm(alpha=1.0 / period, min_periods=min_p, adjust=False).mean() / tr_s
    dx = 100.0 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0.0, float("nan"))
    return dx.ewm(alpha=1.0 / period, min_periods=min_p, adjust=False).mean().fillna(0.0)


def evaluate_strategy(
    candles: pd.DataFrame,
    strategy_id: str = "flagship_short",
    params: dict[str, Any] | None = None,
    bar: str = "15m",
    macro_candles: pd.DataFrame | None = None,
) -> dict[str, Any]:
    """Evaluate the 15m Multi-Factor Donchian Breakout + EMA100 Slope + ADX + Anti-Chase strategy (zero-lookahead)."""
    strategy_id = "flagship_short"
    clean_params = normalize_params(strategy_id, params)
    close = _col(candles, "收盘", "close")
    high = _col(candles, "最高", "high")
    volume = candles["volume"].astype(float) if "volume" in candles.columns else pd.Series(1.0, index=candles.index)
    n = len(close)
    index = candles.index

    dc_n = clean_params["donchian_period"]
    trend_n = clean_params["trend_ema"]
    slope_n = clean_params["slope_bars"]
    adx_min = float(clean_params["adx_min"])
    vol_mult = float(clean_params["vol_mult"])
    max_bias_atr = float(clean_params["max_bias_atr"])
    atr_n = clean_params["atr_period"]

    trend_ema = close.ewm(span=trend_n, adjust=False, min_periods=trend_n).mean()
    # Strictly prior dc_n closed bars -> ZERO lookahead
    dc_high = high.rolling(dc_n, min_periods=dc_n).max().shift(1)
    vol_ma = volume.rolling(20, min_periods=5).mean()
    atr_abs_s, atr_pct_s = _compute_atr(candles, atr_n)
    adx_s = _compute_adx(candles, atr_n)

    overlays = [
        {"name": f"唐奇安突破上轨 (DC{dc_n})", "color": "#38BDF8", "data": [_clean_float(v) for v in dc_high]},
        {"name": f"大方向生命线 (EMA{trend_n})", "color": "#F59E0B", "data": [_clean_float(v) for v in trend_ema]},
    ]
    glossary = [
        {"term": f"橙线 · 趋势生命线 (EMA{trend_n})", "meaning": f"收盘站稳橙线且近 {slope_n} 根斜率向上才允许做多；弱市自动空仓保护本金。"},
        {"term": f"蓝线 · 唐奇安突破上轨 (DC{dc_n})", "meaning": f"近 {dc_n} 根 K 线最高价压力位，收盘放量（≥{vol_mult:.1f}x）站上蓝线且 ADX≥{adx_min:.0f} 触发短线买点。"},
        {"term": "防追高 + 纯 ATR 右尾追踪", "meaning": f"距生命线超 {max_bias_atr:.1f}×ATR 拒追顶；入场后 {clean_params['sl_atr_mult']}×ATR 止损，浮盈 {clean_params['trail_arm_atr_mult']}×ATR 启动 {clean_params['trail_drop_atr_mult']}×ATR 追踪锁利。"},
    ]

    events = [0] * n
    event_reasons = [""] * n
    target_positions = [0] * n
    signals: list[dict[str, Any]] = []

    warmup = max(dc_n + 1, trend_n + slope_n)
    for i in range(warmup, n):
        c_now = float(close.iloc[i])
        c_prev = float(close.iloc[i - 1])
        dc_now = dc_high.iloc[i]
        dc_prev = dc_high.iloc[i - 1]
        t_now = trend_ema.iloc[i]
        t_ref = trend_ema.iloc[i - slope_n]
        v_now = float(volume.iloc[i])
        v_avg = vol_ma.iloc[i]
        adx_now = float(adx_s.iloc[i])
        atr_now = float(atr_abs_s.iloc[i])

        if pd.isna(t_now) or pd.isna(t_ref) or pd.isna(dc_now) or pd.isna(dc_prev):
            continue

        macro_ok = (c_now > float(t_now)) and (float(t_now) >= float(t_ref))
        fresh_breakout = (c_now > float(dc_now)) and (c_prev <= float(dc_prev))
        vol_ok = pd.isna(v_avg) or float(v_avg) <= 0 or (v_now >= float(v_avg) * vol_mult)
        adx_ok = adx_now >= adx_min
        bias_ok = (max_bias_atr <= 0) or (atr_now <= 0) or ((c_now - float(t_now)) <= max_bias_atr * atr_now)

        if macro_ok and fresh_breakout and vol_ok and adx_ok and bias_ok:
            events[i] = 1
            atr_p = float(atr_pct_s.iloc[i])
            bias_a = ((c_now - float(t_now)) / atr_now) if atr_now > 0 else 0.0
            event_reasons[i] = (
                f"五因子共振突破：站稳生命线（${float(t_now):,.2f}）并放量突破 DC{dc_n}（${float(dc_now):,.2f}），"
                f"ADX={adx_now:.1f}、乖离={bias_a:.1f}×ATR、ATR={atr_p:.2f}%，顺势短线做多"
            )

    for i in range(n):
        if events[i] == 1:
            signals.append({
                "index": i,
                "time": _fmt_bj(index[i]),
                "iso": index[i].isoformat(),
                "side": "buy",
                "price": _clean_float(close.iloc[i]),
                "reason": event_reasons[i],
            })
            target_positions[i] = 1

    # Plain-Chinese real-time interpretation
    if n == 0 or pd.isna(trend_ema.iloc[-1]) or pd.isna(dc_high.iloc[-1]):
        summary = {
            "trend": "准备中",
            "trend_bullish": False,
            "macro_bullish": False,
            "htf_bullish": False,
            "htf_label": bar,
            "atr_pct": 0.0,
            "atr_abs": 0.0,
            "adx_14": 0.0,
            "bias_pct": 0.0,
            "bias_atr": 0.0,
            "action": "观望",
            "headline": "正在读取历史短线行情，请稍候…",
            "explanation": f"等待收集足够的 {bar} K 线来计算生命线、唐奇安通道与 ADX 动能。",
            "last_signal": None,
            "glossary": glossary,
        }
    else:
        c_last = float(close.iloc[-1])
        t_last = float(trend_ema.iloc[-1])
        dc_last = float(dc_high.iloc[-1])
        t_ref_last = float(trend_ema.iloc[-1 - slope_n]) if len(trend_ema) > slope_n and pd.notna(trend_ema.iloc[-1 - slope_n]) else t_last
        atr_last = float(atr_pct_s.iloc[-1])
        atr_abs_last = float(atr_abs_s.iloc[-1])
        adx_last = float(adx_s.iloc[-1])
        dist_pct = (c_last - t_last) / t_last * 100.0 if t_last > 0 else 0.0
        bias_atr_last = ((c_last - t_last) / atr_abs_last) if atr_abs_last > 0 else 0.0
        dist_dc_pct = (dc_last - c_last) / c_last * 100.0 if c_last > 0 else 0.0
        slope_up = t_last >= t_ref_last
        above_ema = c_last > t_last
        macro_bullish = above_ema and slope_up
        adx_ok_now = adx_last >= adx_min
        overextended = (max_bias_atr > 0) and (bias_atr_last > max_bias_atr)
        fresh_buy = events[-1] == 1

        if not macro_bullish:
            trend_label = "弱势空仓避险"
            reason_tag = "低于生命线" if not above_ema else f"生命线近 {slope_n} 根斜率向下"
            headline = f"{bar} 趋势偏弱（{reason_tag}），自动空仓保护本金、绝不接飞刀"
            explanation = (
                f"当前价格 ${c_last:,.2f}，生命线 EMA{trend_n} 为 ${t_last:,.2f}（偏离 {dist_pct:+.2f}%），"
                f"ADX={adx_last:.1f}、ATR={atr_last:.2f}%。需重新站上生命线且斜率转正后，才会监听突破上轨（${dc_last:,.2f}）。"
            )
        elif fresh_buy:
            trend_label = "五因子突破买点"
            headline = f"多因子共振！放量突破 {dc_n} 周期上轨（${dc_last:,.2f}），触发短线买点"
            explanation = (
                f"ADX={adx_last:.1f}、ATR={atr_last:.2f}%（${atr_abs_last:,.1f}）：入场后硬止损 {clean_params['sl_atr_mult']}×ATR，"
                f"浮盈达 {clean_params['trail_arm_atr_mult']}×ATR 启动 {clean_params['trail_drop_atr_mult']}×ATR 追踪锁利。"
            )
        elif overextended:
            trend_label = "偏离过大防追高"
            headline = f"短线已拉离生命线 {bias_atr_last:.1f}×ATR（上限 {max_bias_atr:.1f}），拒绝高位追顶"
            explanation = (
                f"当前价 ${c_last:,.2f} 远离 EMA{trend_n}（${t_last:,.2f}），等待回踩蓄势后再捕捉健康突破。"
            )
        elif not adx_ok_now:
            trend_label = "低动能横盘"
            headline = f"趋势动能偏弱（ADX={adx_last:.1f} < {adx_min:.0f}），暂不追突破防震荡磨损"
            explanation = (
                f"价格虽在生命线（${t_last:,.2f}）上方，但 ADX 动能不足，等待放量走出方向再突破 ${dc_last:,.2f}。"
            )
        else:
            trend_label = "多头蓄势待发"
            headline = f"{bar} 多头趋势已就绪，正在盯紧 ${dc_last:,.2f} 放量突破买点"
            explanation = (
                f"当前价（${c_last:,.2f}）站稳生命线（${t_last:,.2f}）+{dist_pct:.2f}%，ADX={adx_last:.1f} 达标，"
                f"距离唐奇安 {dc_n} 周期突破位（${dc_last:,.2f}）还有 {max(0.0, dist_dc_pct):.2f}%，当前 ATR={atr_last:.2f}%。"
            )

        summary = {
            "trend": trend_label,
            "trend_bullish": macro_bullish,
            "macro_bullish": macro_bullish,
            "htf_bullish": macro_bullish,
            "htf_label": bar,
            "atr_pct": round(atr_last, 2),
            "atr_abs": round(atr_abs_last, 2),
            "adx_14": round(adx_last, 1),
            "bias_pct": round(dist_pct, 2),
            "bias_atr": round(bias_atr_last, 2),
            "donchian_high": round(dc_last, 2),
            "action": "触发买点" if fresh_buy else ("等待突破" if (macro_bullish and adx_ok_now and not overextended) else "空仓避险"),
            "headline": headline,
            "explanation": explanation,
            "last_signal": signals[-1] if signals else None,
            "glossary": glossary,
            "trend_ema_value": round(t_last, 2),
            "pullback_ema_value": round(dc_last, 2),
        }

    return {
        "strategy_id": strategy_id,
        "strategy_name": STRATEGIES[strategy_id]["name"],
        "params": clean_params,
        "overlays": overlays,
        "subchart": None,
        "signals": signals,
        "events": events,
        "event_reasons": event_reasons,
        "target_positions": target_positions,
        "atr_abs": [float(v) for v in atr_abs_s],
        "atr_pct": [float(v) for v in atr_pct_s],
        "summary": summary,
    }
