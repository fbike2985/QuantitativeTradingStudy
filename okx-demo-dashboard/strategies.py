"""Single flagship short-term strategy (trend-filtered pullback + event-driven entries)."""

from __future__ import annotations

from datetime import timedelta
import math
from typing import Any

import pandas as pd


BEIJING_OFFSET = timedelta(hours=8)

STRATEGIES: dict[str, dict[str, Any]] = {
    "flagship_short": {
        "id": "flagship_short",
        "name": "短线顺势低吸 · 旗舰策略",
        "short_name": "短线旗舰策略",
        "tagline": "只在上升趋势中逢回调低吸，绝不在阴跌里接飞刀",
        "suitable_for": "专注 BTC-USDT 5 分钟短线，搭配保本锁利与移动追踪止盈",
        "description": (
            "第一步先看生命线（EMA50）：如果价格在生命线下方说明大方向在跌，坚决空仓观望、绝不抄底接飞刀；"
            "第二步当价格站稳生命线上方时，耐心等短线回踩均价线企稳反弹的新信号再买，绝不追高、也绝不盲买。"
        ),
        "subchart": None,
        "params": [
            {"key": "trend_ema", "label": "大方向生命线 (EMA)", "type": "int", "default": 45, "min": 20, "max": 120, "step": 5, "help": "价格站稳且生命线走平向上才允许做多，防止阴跌接飞刀"},
            {"key": "pullback_ema", "label": "短线均价线 (EMA)", "type": "int", "default": 12, "min": 5, "max": 35, "step": 1, "help": "多头趋势下回踩这条短线均价线并收阳企稳时寻找低吸买点"},
            {"key": "rsi_period", "label": "短线强弱周期 (RSI)", "type": "int", "default": 7, "min": 4, "max": 21, "step": 1, "help": "衡量短线回调是否充分"},
            {"key": "rsi_entry", "label": "回调强弱上限", "type": "int", "default": 55, "min": 30, "max": 72, "step": 2, "help": "回踩阶段（前两根 K 线）RSI 须曾回落到此值以下，且当前不超买追高"},
            {"key": "vol_mult", "label": "量能确认倍数", "type": "float", "default": 0.7, "min": 0.3, "max": 2.0, "step": 0.05, "help": "反弹 K 线成交量须不低于近 20 根均量的该倍数（默认 0.7 避免误杀缩量企稳）"},
            {"key": "max_bias_pct", "label": "防追高乖离上限 (%)", "type": "float", "default": 1.6, "min": 0.6, "max": 4.0, "step": 0.1, "help": "价格高出大方向生命线超过此百分比时禁止高位接盘"},
            {"key": "htf_filter", "label": "大周期共振保护 (15m)", "type": "int", "default": 1, "min": 0, "max": 1, "step": 1, "help": "1=开启（大周期陡跌时屏蔽 5 分钟死猫跳），0=关闭"},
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
    if clean["pullback_ema"] >= clean["trend_ema"]:
        clean["trend_ema"] = clean["pullback_ema"] + 15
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


def _compute_atr_pct(candles: pd.DataFrame, period: int = 14) -> pd.Series:
    close = _col(candles, "收盘", "close")
    high = _col(candles, "最高", "high")
    low = _col(candles, "最低", "low")
    prev_close = close.shift(1)
    tr = pd.concat(
        [high - low, (high - prev_close).abs(), (low - prev_close).abs()],
        axis=1,
    ).max(axis=1)
    atr = tr.ewm(alpha=1.0 / period, min_periods=min(period, max(2, len(close))), adjust=False).mean()
    return (atr / close.replace(0.0, float("nan")) * 100.0).fillna(0.0)


def _compute_htf_gate(candles: pd.DataFrame, bar: str = "5m") -> tuple[pd.Series, str]:
    """Build strictly no-lookahead higher-timeframe trend gate via local resampling (0 extra API calls)."""
    close = _col(candles, "收盘", "close")
    rule_map = {"1m": ("5min", "5 分钟"), "3m": ("15min", "15 分钟"), "5m": ("15min", "15 分钟"), "15m": ("1h", "1 小时")}
    rule, label = rule_map.get(bar, ("15min", "15 分钟"))
    if not isinstance(candles.index, pd.DatetimeIndex) or len(candles) < 45:
        return pd.Series(True, index=candles.index), label
    # label='right', closed='left' stamps each completed HTF candle at its closing boundary -> zero lookahead
    htf_close = close.resample(rule, label="right", closed="left").last().dropna()
    if len(htf_close) < 18:
        return pd.Series(True, index=candles.index), label
    htf_ema = htf_close.ewm(span=25, adjust=False, min_periods=15).mean()
    htf_ok = (htf_close >= htf_ema * 0.999) & (htf_ema >= htf_ema.shift(2) * 0.9992)
    aligned = htf_ok.reindex(candles.index, method="ffill").fillna(True).astype(bool)
    return aligned, label


def evaluate_strategy(
    candles: pd.DataFrame,
    strategy_id: str = "flagship_short",
    params: dict[str, Any] | None = None,
    bar: str = "5m",
) -> dict[str, Any]:
    """Evaluate the single flagship short-term strategy with HTF gate, bias cap, and event-driven entries."""
    strategy_id = "flagship_short"
    clean_params = normalize_params(strategy_id, params)
    close = _col(candles, "收盘", "close")
    open_s = _col(candles, "开盘", "open")
    low_s = _col(candles, "最低", "low")
    volume = candles["volume"].astype(float) if "volume" in candles.columns else pd.Series(1.0, index=candles.index)
    n = len(close)
    index = candles.index

    trend_n = clean_params["trend_ema"]
    pull_n = clean_params["pullback_ema"]
    rsi_n = clean_params["rsi_period"]
    rsi_entry = clean_params["rsi_entry"]
    vol_mult = clean_params["vol_mult"]
    max_bias_pct = float(clean_params["max_bias_pct"])
    htf_filter = bool(clean_params["htf_filter"])

    trend_ema = close.ewm(span=trend_n, adjust=False, min_periods=trend_n).mean()
    pull_ema = close.ewm(span=pull_n, adjust=False, min_periods=pull_n).mean()
    rsi_s = _compute_rsi(close, rsi_n)
    vol_ma = volume.rolling(20, min_periods=5).mean()
    atr_pct_s = _compute_atr_pct(candles, 14)
    htf_gate_s, htf_label = _compute_htf_gate(candles, bar=bar)

    overlays = [
        {"name": f"短线均价线 (EMA{pull_n})", "color": "#38BDF8", "data": [_clean_float(v) for v in pull_ema]},
        {"name": f"大方向生命线 (EMA{trend_n})", "color": "#F59E0B", "data": [_clean_float(v) for v in trend_ema]},
    ]
    glossary = [
        {"term": f"橙线 · 大方向生命线 (EMA{trend_n})", "meaning": "价格在这条线上方才说明大方向偏涨；跌破这条线一律观望，不逆势接飞刀。"},
        {"term": f"蓝线 · 短线均价线 (EMA{pull_n})", "meaning": "上涨途中价格回踩蓝线并止跌收阳时，就是策略挑选的低吸买点。"},
        {"term": "绿点 买 / 红点 卖", "meaning": "只在刚收盘这根 K 线真正满足条件时触发，配合保本锁利与移动止盈保护利润。"},
    ]

    events = [0] * n  # +1 fresh buy trigger, -1 trend-break sell trigger
    event_reasons = [""] * n
    target_positions = [0] * n
    signals: list[dict[str, Any]] = []

    for i in range(2, n):
        c_now = close.iloc[i]
        o_now = open_s.iloc[i]
        l_now = low_s.iloc[i]
        c_prev = close.iloc[i - 1]
        c_prev2 = close.iloc[i - 2]
        t_now = trend_ema.iloc[i]
        t_prev = trend_ema.iloc[i - 1]
        t_prev2 = trend_ema.iloc[i - 2]
        t_slope_ref = trend_ema.iloc[i - 5] if i >= 5 else t_prev
        p_now = pull_ema.iloc[i]
        p_prev = pull_ema.iloc[i - 1]
        r_now = rsi_s.iloc[i]
        r_prev = rsi_s.iloc[i - 1]
        r_prev2 = rsi_s.iloc[i - 2]
        v_now = volume.iloc[i]
        v_avg = vol_ma.iloc[i]

        if pd.isna(t_now) or pd.isna(p_now) or pd.isna(r_now):
            continue

        # 1) Confirmed real uptrend (Anti-Chop Gate):
        #    Require meaningful EMA separation (>= +0.18%) and real 5-bar slope (>= +0.08%)
        #    so flat sideways ranges (e.g. $47,500-$47,700 dead chop) are filtered out.
        spread_pct = ((p_now - t_now) / t_now * 100.0) if t_now > 0 else 0.0
        slope_pct = ((t_now - t_slope_ref) / t_slope_ref * 100.0) if (pd.notna(t_slope_ref) and t_slope_ref > 0) else 0.0
        slope_ok = pd.isna(t_slope_ref) or (slope_pct >= 0.08)
        uptrend = (c_now > t_now) and (spread_pct >= 0.18) and slope_ok

        # 2) Pullback & green stabilization bounce near short EMA
        dipped = (l_now <= p_now * 1.002) or (c_prev <= p_now * 1.001)
        bounced = (c_now > o_now) and (c_now >= p_now * 0.999)

        # 3) Measure pullback RSI BEFORE the bounce candle (solves green-bar vs low-RSI contradiction)
        recent_rsi_vals = [x for x in (r_prev, r_prev2) if pd.notna(x)]
        pre_bounce_rsi = min(recent_rsi_vals) if recent_rsi_vals else r_now
        rsi_cap = min(74.0, float(rsi_entry) + 16.0)
        not_chasing = (pre_bounce_rsi <= rsi_entry) and (r_now <= rsi_cap)

        # 4) Volume floor (default 0.7 filters dead bars without killing healthy low-volume pullbacks)
        vol_ok = pd.isna(v_avg) or v_avg <= 0 or (v_now >= v_avg * vol_mult)

        # 4b) Golden-cross launch entry: short EMA just crossed above trend EMA on a rising trend & green bar.
        # Fast RSI(7) naturally reaches 78-82 on a strong reversal launch bar while bias_pct <= max_bias_pct
        # and 15m HTF gate already guard against chasing overextended tops.
        golden_launch = (
            p_now > t_now
            and pd.notna(p_prev) and pd.notna(t_prev) and p_prev <= t_prev
            and c_now > p_now
            and c_now > o_now
            and (pd.isna(t_slope_ref) or slope_pct >= 0.05)
            and r_now <= 84.0
            and (pd.isna(v_avg) or v_avg <= 0 or v_now >= v_avg * max(0.8, vol_mult))
        )

        # 4c) Anti-chase overextension bias cap & higher-timeframe (15m) trend resonance gate
        bias_pct = ((c_now - t_now) / t_now * 100.0) if t_now > 0 else 0.0
        bias_ok = bias_pct <= max_bias_pct
        htf_ok = (not htf_filter) or bool(htf_gate_s.iloc[i])

        # 5) Confirmed trend break exit (2 consecutive closes below trend EMA, or short EMA death-cross below trend EMA)
        two_bar_break = (
            c_now < t_now
            and pd.notna(t_prev) and c_prev < t_prev
            and (pd.isna(t_prev2) or c_prev2 >= t_prev2)
        )
        ema_death_cross = (
            p_now < t_now
            and pd.notna(p_prev) and pd.notna(t_prev) and p_prev >= t_prev
            and c_now < t_now
        )

        if uptrend and dipped and bounced and not_chasing and vol_ok and bias_ok and htf_ok:
            events[i] = 1
            event_reasons[i] = f"大方向走强，回踩均价线后收阳企稳（回调RSI={pre_bounce_rsi:.0f}→{r_now:.0f}），顺势低吸"
        elif golden_launch and bias_ok and htf_ok:
            events[i] = 1
            event_reasons[i] = f"短线均价线上穿生命线形成金叉启动（RSI={r_now:.0f}），顺势抢占起涨波"
        elif two_bar_break or ema_death_cross:
            events[i] = -1
            event_reasons[i] = f"连续跌破大方向生命线（{t_now:,.2f}），确认趋势转弱离场"

    # Build clean reference target_positions (only for chart/backtest display)
    holding = 0
    for i in range(n):
        if holding == 0 and events[i] == 1:
            holding = 1
            signals.append({
                "index": i,
                "time": _fmt_bj(index[i]),
                "iso": index[i].isoformat(),
                "side": "buy",
                "price": _clean_float(close.iloc[i]),
                "reason": event_reasons[i],
            })
        elif holding == 1 and events[i] == -1:
            holding = 0
            signals.append({
                "index": i,
                "time": _fmt_bj(index[i]),
                "iso": index[i].isoformat(),
                "side": "sell",
                "price": _clean_float(close.iloc[i]),
                "reason": event_reasons[i],
            })
        target_positions[i] = holding

    # Plain-Chinese real-time interpretation for complete beginners
    if n == 0 or pd.isna(trend_ema.iloc[-1]) or pd.isna(pull_ema.iloc[-1]):
        summary = {
            "trend": "准备中",
            "trend_bullish": False,
            "action": "观望",
            "headline": "正在读取行情数据，请稍候…",
            "explanation": "等待收集足够的历史价格来计算大方向生命线。",
            "last_signal": None,
            "glossary": glossary,
        }
    else:
        c_last = float(close.iloc[-1])
        t_last = float(trend_ema.iloc[-1])
        p_last = float(pull_ema.iloc[-1])
        r_last = float(rsi_s.iloc[-1]) if pd.notna(rsi_s.iloc[-1]) else 50.0
        atr_last = float(atr_pct_s.iloc[-1]) if len(atr_pct_s) else 0.0
        htf_bullish = bool(htf_gate_s.iloc[-1]) if len(htf_gate_s) else True
        dist_pct = (c_last - t_last) / t_last * 100.0
        spread_last = ((p_last - t_last) / t_last * 100.0) if t_last > 0 else 0.0
        t_ref_last = float(trend_ema.iloc[-6]) if len(trend_ema) >= 6 and pd.notna(trend_ema.iloc[-6]) else t_last
        slope_last = ((t_last - t_ref_last) / t_ref_last * 100.0) if t_ref_last > 0 else 0.0
        bullish = c_last > t_last
        choppy = bullish and (spread_last < 0.18 or slope_last < 0.08)
        overextended = dist_pct > max_bias_pct
        fresh_buy = events[-1] == 1
        fresh_sell = events[-1] == -1

        if not bullish:
            trend_label = "偏弱下跌"
            headline = "大方向偏跌，为了防止接飞刀，策略正在空仓保护本金"
            explanation = (
                f"当前价格（${c_last:,.2f}）低于大方向生命线（${t_last:,.2f}）{abs(dist_pct):.2f}%。"
                "在价格重新站上生命线之前，策略绝对不会乱抄底。"
            )
        elif fresh_buy:
            trend_label = "多头买点"
            headline = "上升趋势中回踩企稳，刚触发低吸买点！"
            explanation = (
                f"价格站稳生命线（${t_last:,.2f}）上方 +{dist_pct:.2f}%，且短线回踩均价线（${p_last:,.2f}）后收阳反弹（短线强弱 {r_last:.0f}），满足建仓条件。"
            )
        elif fresh_sell:
            trend_label = "趋势转弱"
            headline = "刚跌破生命线，策略触发风控离场"
            explanation = f"价格跌穿生命线（${t_last:,.2f}），短线趋势走坏，卖出保护本金。"
        elif htf_filter and not htf_bullish:
            trend_label = "大周期偏弱"
            headline = f"{htf_label}大周期仍偏弱，正在拦截短线假反弹保护本金"
            explanation = (
                f"虽然短线价格暂在生命线（${t_last:,.2f}）上方 +{dist_pct:.2f}%，但 {htf_label} 大周期趋势尚未走稳，策略暂停追买防死猫跳。"
            )
        elif overextended:
            trend_label = "高位防追"
            headline = f"短线已偏离生命线 +{dist_pct:.2f}%（超上限 {max_bias_pct:.1f}%），禁止高位接盘"
            explanation = (
                f"当前价格（${c_last:,.2f}）已大幅高于生命线（${t_last:,.2f}），防追高门控已自动拦截买单，等价格回落靠近均价线（${p_last:,.2f}）再找机会。"
            )
        elif choppy:
            trend_label = "横盘震荡"
            headline = "均线粘合走平，处于无趋势震荡区，空仓防左右打脸"
            explanation = (
                f"短均线仅高于生命线 {spread_last:+.2f}%（需 >= +0.18%）、生命线斜率 {slope_last:+.2f}%（需 >= +0.08%），"
                "防震荡门控已自动屏蔽横盘假信号，等真正走出趋势再出手。"
            )
        else:
            trend_label = "偏强上涨"
            headline = "大方向偏涨，正在耐心等待回调低吸好机会"
            explanation = (
                f"当前价格（${c_last:,.2f}）高于生命线（${t_last:,.2f}）+{dist_pct:.2f}%，{htf_label}大周期同步放行。"
                f"策略不盲目追高，等回踩均价线（${p_last:,.2f}）企稳后再买。"
            )

        summary = {
            "trend": trend_label,
            "trend_bullish": bullish and (not choppy) and (not htf_filter or htf_bullish),
            "htf_bullish": htf_bullish,
            "htf_label": htf_label,
            "atr_pct": round(atr_last, 2),
            "bias_pct": round(dist_pct, 2),
            "action": "触发买点" if fresh_buy else ("趋势离场" if fresh_sell else ("允许做多" if (bullish and not choppy and not overextended and (not htf_filter or htf_bullish)) else "空仓避险")),
            "headline": headline,
            "explanation": explanation,
            "last_signal": signals[-1] if signals else None,
            "glossary": glossary,
            "trend_ema_value": round(t_last, 2),
            "pullback_ema_value": round(p_last, 2),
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
        "summary": summary,
    }
