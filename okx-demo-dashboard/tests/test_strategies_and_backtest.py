"""Tests for flagship 15m Multi-Factor Donchian Breakout + ADX + Anti-Chase + Pure ATR Right-Tail strategy."""

from decimal import Decimal
from pathlib import Path
import sys

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import backtester as bt_mod  # noqa: E402
import config_store  # noqa: E402
from backtester import run_backtest  # noqa: E402
from okx_reader import BARS  # noqa: E402
from strategies import evaluate_strategy  # noqa: E402
from strategy_runner import (  # noqa: E402
    FLAGSHIP_ACCOUNT, FlagshipConfig, FlagshipEngine, compute_ledger,
    evaluate_exit_decision, journal,
)
import server  # noqa: E402


def _make_uptrend_breakout_candles(n: int = 220) -> pd.DataFrame:
    idx = pd.date_range("2026-11-01 00:00", periods=n, freq="15min", tz="UTC")
    # Moderate rising trend with healthy consolidation so breakout sits ~2x ATR above EMA100
    base = np.linspace(50000, 51800, n) + 380 * np.sin(np.linspace(0, 8 * np.pi, n))
    close = pd.Series(base, index=idx, dtype=float)
    open_s = close.shift(1).fillna(close.iloc[0])
    high = np.maximum(open_s, close) * 1.004
    low = np.minimum(open_s, close) * 0.996
    vols = [250.0] * n
    # Inject a clean volume-confirmed Donchian30 breakout at bar 160
    prior_dc = float(high.iloc[130:160].max())
    close.iloc[160] = prior_dc * 1.006
    high.iloc[160] = close.iloc[160] * 1.002
    vols[160] = 520.0
    return pd.DataFrame({
        "开盘": open_s,
        "最高": high,
        "最低": low,
        "收盘": close,
        "volume": vols,
        "amount": close * pd.Series(vols, index=idx),
    }, index=idx)


def _make_downtrend_candles(n: int = 160) -> pd.DataFrame:
    idx = pd.date_range("2026-11-10 00:00", periods=n, freq="15min", tz="UTC")
    prices = np.linspace(65000, 48000, n)
    close = pd.Series(prices, index=idx, dtype=float)
    return pd.DataFrame({
        "开盘": close + 40,
        "最高": close + 80,
        "最低": close - 80,
        "收盘": close,
        "volume": [180.0] * n,
        "amount": close * 180.0,
    }, index=idx)


def test_supported_bars_and_five_factor_gates():
    assert {"5m", "15m", "1H", "4H"}.issubset(set(BARS.keys()))
    down = _make_downtrend_candles(160)
    ev = evaluate_strategy(down, "flagship_short", bar="15m")
    assert all(e != 1 for e in ev["events"])
    assert ev["summary"]["macro_bullish"] is False
    assert ev["summary"]["trend_bullish"] is False

    up = _make_uptrend_breakout_candles(220)
    ev_up = evaluate_strategy(up, "flagship_short", bar="15m")
    assert any(e == 1 for e in ev_up["events"])
    assert len(ev_up["atr_abs"]) == 220
    assert ev_up["summary"]["macro_bullish"] is True
    assert "adx_14" in ev_up["summary"]
    assert "bias_atr" in ev_up["summary"]

    # Anti-chase gate: setting a very tight max_bias_atr=0.5 should block overextended breakouts
    ev_tight = evaluate_strategy(up, "flagship_short", params={"max_bias_atr": 0.5}, bar="15m")
    assert sum(1 for e in ev_tight["events"] if e == 1) <= sum(1 for e in ev_up["events"] if e == 1)

    # High ADX gate: setting adx_min=40 should block moderate-momentum breakouts
    ev_adx = evaluate_strategy(up, "flagship_short", params={"adx_min": 40.0}, bar="15m")
    assert sum(1 for e in ev_adx["events"] if e == 1) <= sum(1 for e in ev_up["events"] if e == 1)


def test_atr_right_tail_and_legacy_exit_logic():
    cfg = FlagshipConfig()
    assert cfg.bar == "15m"
    # ATR mode: entry=1000, entry_atr_abs=20 -> SL = 1000 - 2.2*20 = 956, Trail arm = 1000 + 3.2*20 = 1064, Trail drop = 1.8*20 = 36
    sell, is_sl, reason = evaluate_exit_decision(
        cfg, entry_price=1000.0, live_price=955.0, peak_price=1010.0, trend_break=False, entry_atr_abs=20.0
    )
    assert sell is True and is_sl is True and "ATR" in reason

    # Peak +2.5*ATR (1050 < 1064 arm) -> NO breakeven choking even if price pulls back to 1005
    sell, is_sl, _ = evaluate_exit_decision(
        cfg, entry_price=1000.0, live_price=1005.0, peak_price=1050.0, trend_break=False, entry_atr_abs=20.0
    )
    assert sell is False and is_sl is False

    # Peak +4.0*ATR (1080 >= 1064 arm), dropped 1.9*ATR to 1042 (<= 1080 - 36 = 1044) -> Trailing TP!
    sell, is_sl, reason = evaluate_exit_decision(
        cfg, entry_price=1000.0, live_price=1042.0, peak_price=1080.0, trend_break=False, entry_atr_abs=20.0
    )
    assert sell is True and is_sl is False and "追踪止盈" in reason

    # Legacy fixed-% fallback when entry_atr_abs=0
    legacy_cfg = FlagshipConfig(
        stop_loss_pct=1.2, breakeven_trigger_pct=0.8, breakeven_floor_pct=0.2,
        trailing_trigger_pct=1.5, trailing_drop_pct=0.45,
    )
    sell, is_sl, reason = evaluate_exit_decision(
        legacy_cfg, entry_price=100.0, live_price=98.7, peak_price=100.2, trend_break=False, entry_atr_abs=0.0
    )
    assert sell is True and is_sl is True and "止损" in reason


def test_backtester_atr_right_tail_and_no_intrabar_lookahead():
    candles = _make_uptrend_breakout_candles(220)
    report = run_backtest(candles=candles, bar="15m", initial_capital=5000.0, order_usdt=1000.0)
    assert report["candle_count"] == 220
    assert report["metrics"]["max_drawdown_pct"] <= 0.0
    assert "net_to_cost_ratio" in report["metrics"]
    assert "net_per_trade_usd" in report["metrics"]

    # Prove single-bar spike (+6%) + crash (-6%) hits SL FIRST, never fake trailing TP
    idx = pd.date_range("2026-11-01 00:00", periods=80, freq="15min", tz="UTC")
    prices = np.linspace(50000, 52000, 80)
    close = pd.Series(prices, index=idx, dtype=float)
    open_s = close.shift(1).fillna(close.iloc[0])
    df = pd.DataFrame({
        "开盘": open_s,
        "最高": np.maximum(open_s, close) * 1.005,
        "最低": np.minimum(open_s, close) * 0.995,
        "收盘": close,
        "volume": [200.0] * 80,
        "amount": close * 200.0,
    }, index=idx)
    events = [0] * 80
    events[78] = 1
    ref_px = float(df.iloc[78]["收盘"])
    df.iloc[79, df.columns.get_loc("开盘")] = ref_px
    df.iloc[79, df.columns.get_loc("最高")] = ref_px * 1.06
    df.iloc[79, df.columns.get_loc("最低")] = ref_px * 0.94
    df.iloc[79, df.columns.get_loc("收盘")] = ref_px * 0.99

    saved = bt_mod.evaluate_strategy
    try:
        bt_mod.evaluate_strategy = lambda *a, **kw: {
            "strategy_id": "flagship_short", "strategy_name": "test",
            "params": {"sl_atr_mult": 2.2, "trail_arm_atr_mult": 3.2, "trail_drop_atr_mult": 1.8},
            "events": events, "event_reasons": [""] * 80,
            "atr_abs": [ref_px * 0.015] * 80, "atr_pct": [1.5] * 80, "summary": {},
        }
        rep = run_backtest(candles=df, bar="15m")
    finally:
        bt_mod.evaluate_strategy = saved

    assert len(rep["trades"]) == 1
    assert "止损" in rep["trades"][0]["reason"]
    assert rep["trades"][0]["pnl"] < 0


def test_config_store_masks_secrets(tmp_path, monkeypatch):
    env_file = tmp_path / ".env"
    monkeypatch.setattr(config_store, "ENV_PATH", env_file)
    for k in config_store.ENV_KEYS:
        monkeypatch.delenv(k, raising=False)
    config_store.save_credentials("全球站 · www.okx.com", "1234567890abcdef", "my-secret", "my-pass")
    st = config_store.masked_status()
    assert st["configured"] is True
    assert st["key_masked"] == "1234****cdef"
    assert "my-secret" not in str(st)


def test_dashboard_and_chart_api_smoke(monkeypatch):
    candles = _make_uptrend_breakout_candles(220)
    monkeypatch.setattr(server, "closed_candles", lambda site, inst, bar="15m", limit=200: candles.tail(limit))
    monkeypatch.setattr(server, "daily_market_stats", lambda site, inst: {
        "instrument": inst, "last_price": 52000.0, "today_open": 51800.0,
        "prev_close": 51750.0, "today_high": 52500.0, "today_low": 51200.0,
        "change_usd": 250.0, "change_pct": 0.48, "vol_usd_24h": 1e8,
    })
    monkeypatch.setattr(server, "usd_cny_rate", lambda: {"rate": 7.25, "source": "测试汇率"})
    monkeypatch.setattr(server, "load_site_and_credentials", lambda: ("全球站 · www.okx.com", None))

    client = TestClient(server.app)
    r_dash = client.get("/api/dashboard")
    assert r_dash.status_code == 200
    body = r_dash.json()
    assert body["fx"]["rate"] == 7.25
    assert "flagship" in body

    r_chart = client.get("/api/market/chart?instrument=BTC-USDT&bar=15m")
    assert r_chart.status_code == 200
    assert len(r_chart.json()["overlays"]) == 2

    r_ai = client.get("/api/ai/status")
    assert r_ai.status_code == 200
    assert r_ai.json()["config"]["model"]


def test_ai_reviewer_strict_anti_overfit_gate(tmp_path, monkeypatch):
    import ai_providers
    import ai_reviewer

    assert ai_providers.describe_model("deepseek-reasoner", "deepseek")["reasoning_mode"] == "fixed_reasoning"

    db_path = tmp_path / "ai_strict.sqlite3"
    engine = FlagshipEngine(database=db_path)
    monkeypatch.setattr(ai_reviewer, "flagship", engine)
    reviewer = ai_reviewer.AiReviewer(database=db_path)
    reviewer.update_config(ai_reviewer.AiReviewConfig(
        mode="auto", enabled=True, provider="deepseek", base_url="https://api.deepseek.com/v1",
        model="deepseek-flash", reasoning_effort="standard", interval_hours=12, daily_limit=0, auto_apply=True,
    ))
    long_candles = _make_uptrend_breakout_candles(460)
    monkeypatch.setattr(ai_reviewer, "load_ai_key", lambda: "sk-deepseek-dummy")
    monkeypatch.setattr(ai_reviewer, "load_site_and_credentials", lambda: ("全球站 · www.okx.com", None))
    monkeypatch.setattr(ai_reviewer, "closed_candles", lambda site, inst, bar="15m", limit=2000: long_candles)
    monkeypatch.setattr(ai_reviewer, "call_llm", lambda **kw: {
        "text": '{"diagnosis": "15m 五因子复盘测试", "should_update": true, "changes_summary": "微调突破周期", "suggested": {"donchian_period": 32, "trend_ema": 100, "slope_bars": 8, "adx_min": 15, "vol_mult": 1.2, "max_bias_atr": 5.0, "sl_atr_mult": 2.2, "trail_arm_atr_mult": 3.2, "trail_drop_atr_mult": 1.8, "cooldown_minutes": 90}}',
        "input_tokens": 600, "output_tokens": 220, "reasoning_tokens": 0, "total_tokens": 820,
    })

    st = reviewer.trigger_review(trigger_kind="manual")
    # Strict anti-overfit gate: tiny sample must NOT overwrite live config automatically
    assert st["logs"][0]["applied"] is False
    assert "训练" in st["logs"][0]["new_score_text"] and "验证" in st["logs"][0]["new_score_text"]
    assert st["quota"]["today_calls"] == 1


def test_zombie_dust_position_clears_ledger(tmp_path):
    db_path = tmp_path / "dust.sqlite3"
    with journal(db_path) as db:
        db.execute(
            """INSERT INTO orders (account,candle,side,client_id,requested,status,created,order_id,filled,delta_btc,avg_price,delta_usdt,instrument,strategy_id,reason,bot_id)
               VALUES (?,'c1','buy','cid1','100','filled','2026-12-09T00:00:00+00:00','o1','0.002','0.002','50000','-100','BTC-USDT','flagship_short','buy',?)""",
            (FLAGSHIP_ACCOUNT, FLAGSHIP_ACCOUNT),
        )
        db.execute(
            """INSERT INTO orders (account,candle,side,client_id,requested,status,created,order_id,filled,delta_btc,avg_price,delta_usdt,instrument,strategy_id,reason,bot_id)
               VALUES (?,'dust:1','sell','cid2','0.002','filled','2026-12-09T00:05:00+00:00','','0.002','-0.002','0','0','BTC-USDT','flagship_short','dust',?)""",
            (FLAGSHIP_ACCOUNT, FLAGSHIP_ACCOUNT),
        )
        ledger = compute_ledger(db, "BTC-USDT")
    assert ledger["qty"] == Decimal("0")
