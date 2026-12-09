"""Tests for flagship short-term strategy: event-driven entry, cooldown, breakeven, trailing TP, and /api/dashboard."""

from pathlib import Path
import sys

import numpy as np
import pandas as pd
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import config_store  # noqa: E402
from backtester import run_backtest  # noqa: E402
from okx_reader import BARS  # noqa: E402
from strategies import evaluate_strategy  # noqa: E402
from strategy_runner import FlagshipConfig, evaluate_exit_decision  # noqa: E402
import server  # noqa: E402


def _make_uptrend_pullback_candles(n: int = 160) -> pd.DataFrame:
    idx = pd.date_range("2026-12-01 00:00", periods=n, freq="5min", tz="UTC")
    base = np.linspace(50000, 56000, n) + 450 * np.sin(np.linspace(0, 10 * np.pi, n))
    close = pd.Series(base, index=idx, dtype=float)
    open_s = close.shift(1).fillna(close.iloc[0])
    high = np.maximum(open_s, close) * 1.003
    low = np.minimum(open_s, close) * 0.996
    vols = [120.0 if i % 5 != 0 else 260.0 for i in range(n)]
    return pd.DataFrame({
        "开盘": open_s,
        "最高": high,
        "最低": low,
        "收盘": close,
        "volume": vols,
        "amount": close * pd.Series(vols, index=idx),
    }, index=idx)


def _make_downtrend_candles(n: int = 120) -> pd.DataFrame:
    idx = pd.date_range("2026-12-01 00:00", periods=n, freq="5min", tz="UTC")
    prices = np.linspace(55000, 50000, n)
    close = pd.Series(prices, index=idx, dtype=float)
    return pd.DataFrame({
        "开盘": close + 10,
        "最高": close + 20,
        "最低": close - 20,
        "收盘": close,
        "volume": [150.0] * n,
        "amount": close * 150.0,
    }, index=idx)


def test_only_short_term_bars_and_no_buy_in_downtrend():
    assert set(BARS.keys()) == {"1m", "3m", "5m", "15m"}
    down = _make_downtrend_candles(120)
    ev = evaluate_strategy(down, "flagship_short")
    # Strict trend filter: never trigger a buy signal during steady downtrend
    assert all(e != 1 for e in ev["events"])
    assert ev["summary"]["trend_bullish"] is False

    # Active in uptrend pullbacks (prevents over-filtering dead strategy regression)
    up = _make_uptrend_pullback_candles(160)
    ev_up = evaluate_strategy(up, "flagship_short")
    assert any(e == 1 for e in ev_up["events"])


def test_three_tier_exit_decision_logic():
    cfg = FlagshipConfig(
        stop_loss_pct=1.2,
        breakeven_trigger_pct=0.8,
        breakeven_floor_pct=0.2,
        trailing_trigger_pct=1.5,
        trailing_drop_pct=0.45,
        cooldown_minutes=30,
    )
    # 1. Hard stop-loss triggers cooldown flag
    sell, is_sl, reason = evaluate_exit_decision(cfg, entry_price=100.0, live_price=98.7, peak_price=100.2, trend_break=False)
    assert sell is True and is_sl is True and "止损" in reason

    # 2. Breakeven shield: peaked +1.0%, dropped back to +0.15% -> exit with profit, NOT stop-loss
    sell, is_sl, reason = evaluate_exit_decision(cfg, entry_price=100.0, live_price=100.15, peak_price=101.0, trend_break=False)
    assert sell is True and is_sl is False and "保本" in reason

    # 3. Trailing take-profit: peaked +2.0% (102.0), dropped 0.5% to 101.49 -> lock profit
    sell, is_sl, reason = evaluate_exit_decision(cfg, entry_price=100.0, live_price=101.49, peak_price=102.0, trend_break=False)
    assert sell is True and is_sl is False and "追踪止盈" in reason

    # 4. Normal holding within safe band -> hold
    sell, is_sl, _ = evaluate_exit_decision(cfg, entry_price=100.0, live_price=100.4, peak_price=100.5, trend_break=False)
    assert sell is False and is_sl is False

    # 5. Stall time-stop: held >= 60m, never gained +0.5%, still underwater -> exit early with loss cooldown
    sell, is_sl, reason = evaluate_exit_decision(
        cfg, entry_price=100.0, live_price=99.7, peak_price=100.2, trend_break=False, hold_minutes=65.0
    )
    assert sell is True and is_sl is True and "时间止损" in reason

    # 6. Stall time-stop does NOT fire if trade already rallied >= +0.5% or is currently in profit
    sell, is_sl, _ = evaluate_exit_decision(
        cfg, entry_price=100.0, live_price=100.1, peak_price=100.2, trend_break=False, hold_minutes=75.0
    )
    assert sell is False


def test_backtester_with_three_tier_protection():
    candles = _make_uptrend_pullback_candles(160)
    report = run_backtest(
        candles=candles,
        bar="5m",
        initial_capital=5000.0,
        order_usdt=1000.0,
        stop_loss_pct=1.2,
        breakeven_trigger_pct=0.8,
        breakeven_floor_pct=0.2,
        trailing_trigger_pct=1.5,
        trailing_drop_pct=0.45,
        cooldown_bars=6,
    )
    assert report["candle_count"] == 160
    assert report["metrics"]["initial_capital"] == 5000.0
    assert report["metrics"]["max_drawdown_pct"] <= 0.0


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
    candles = _make_uptrend_pullback_candles(140)
    monkeypatch.setattr(server, "closed_candles", lambda site, inst, bar="5m", limit=140: candles.tail(limit))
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
    assert body["market_daily"]["today_open"] == 51800.0
    assert body["market_daily"]["prev_close"] == 51750.0
    assert "flagship" in body

    r_chart = client.get("/api/market/chart?instrument=BTC-USDT&bar=5m")
    assert r_chart.status_code == 200
    assert len(r_chart.json()["overlays"]) == 2

    r_ai = client.get("/api/ai/status")
    assert r_ai.status_code == 200
    ai_body = r_ai.json()
    assert ai_body["config"]["model"]
    assert "providers" in ai_body
    assert "quota" in ai_body


def test_ai_provider_capability_and_reviewer_daily_cap(tmp_path, monkeypatch):
    import ai_providers
    import ai_reviewer

    # Verify capability detection across providers
    assert ai_providers.describe_model("gpt-6.2-astra", "openai")["reasoning_mode"] == "effort"
    assert ai_providers.describe_model("gemini-2.5-pro", "gemini")["reasoning_mode"] == "effort"
    assert ai_providers.describe_model("deepseek-reasoner", "deepseek")["reasoning_mode"] == "fixed_reasoning"
    assert ai_providers.describe_model("deepseek-chat", "deepseek")["reasoning_mode"] == "standard"

    db_path = tmp_path / "ai_test.sqlite3"
    reviewer = ai_reviewer.AiReviewer(database=db_path)
    reviewer.update_config(ai_reviewer.AiReviewConfig(
        enabled=True, provider="deepseek", base_url="https://api.deepseek.com/v1",
        model="deepseek-reasoner", reasoning_effort="high", interval_hours=6, daily_limit=1, auto_apply=False,
    ))

    monkeypatch.setattr(ai_reviewer, "load_ai_key", lambda: "sk-deepseek-dummy")
    monkeypatch.setattr(ai_reviewer, "load_site_and_credentials", lambda: ("全球站 · www.okx.com", None))
    monkeypatch.setattr(ai_reviewer, "closed_candles", lambda site, inst, bar="5m", limit=288: _make_uptrend_pullback_candles(160))
    monkeypatch.setattr(ai_reviewer, "call_llm", lambda **kw: {
        "text": '{"diagnosis": "DeepSeek 复盘：震荡偏多", "should_update": false, "changes_summary": "保持现有参数", "suggested": {}}',
        "input_tokens": 800,
        "output_tokens": 350,
        "reasoning_tokens": 210,
        "total_tokens": 1150,
    })

    st = reviewer.trigger_review(trigger_kind="manual")
    assert st["quota"]["today_calls"] == 1
    assert st["quota"]["total_tokens"] == 1150
    assert st["quota"]["total_reasoning_tokens"] == 210
    assert len(st["logs"]) == 1

    # Manual review is NEVER blocked by daily_limit or cooldown (user can run anytime)
    st2 = reviewer.trigger_review(trigger_kind="manual")
    assert st2["quota"]["today_calls"] == 2

    # Scheduled review still honors daily_limit when daily_limit > 0
    import pytest
    with pytest.raises(ValueError, match="上限"):
        reviewer.trigger_review(trigger_kind="scheduled")


def test_ai_review_auto_optimizes_both_manual_and_scheduled(tmp_path, monkeypatch):
    import ai_reviewer
    from strategy_runner import FlagshipEngine

    db_path = tmp_path / "ai_auto.sqlite3"
    engine = FlagshipEngine(database=db_path)
    monkeypatch.setattr(ai_reviewer, "flagship", engine)
    reviewer = ai_reviewer.AiReviewer(database=db_path)
    reviewer.update_config(ai_reviewer.AiReviewConfig(
        mode="auto", enabled=True, provider="deepseek", base_url="https://api.deepseek.com/v1",
        model="deepseek-flash", reasoning_effort="standard", interval_hours=4, daily_limit=4, auto_apply=True,
    ))
    monkeypatch.setattr(ai_reviewer, "load_ai_key", lambda: "sk-deepseek-dummy")
    monkeypatch.setattr(ai_reviewer, "load_site_and_credentials", lambda: ("全球站 · www.okx.com", None))
    monkeypatch.setattr(ai_reviewer, "closed_candles", lambda site, inst, bar="5m", limit=288: _make_uptrend_pullback_candles(160))
    monkeypatch.setattr(ai_reviewer, "call_llm", lambda **kw: {
        "text": '{"diagnosis": "测试行情", "should_update": false, "changes_summary": "微调参数", "suggested": {"trend_ema": 40, "pullback_ema": 11, "rsi_entry": 56, "vol_mult": 0.65, "stop_loss_pct": 1.8, "breakeven_trigger_pct": 1.2, "breakeven_floor_pct": 0.35, "trailing_trigger_pct": 2.0, "trailing_drop_pct": 0.55, "cooldown_minutes": 20}}',
        "input_tokens": 500, "output_tokens": 200, "reasoning_tokens": 0, "total_tokens": 700,
    })

    st1 = reviewer.trigger_review(trigger_kind="manual")
    assert st1["logs"][0]["applied"] is True
    assert engine.load_config().params["trend_ema"] in (40, 45, 35, 50, 30, 60, 25)

    st2 = reviewer.trigger_review(trigger_kind="scheduled")
    assert st2["logs"][0]["applied"] is True
    assert st2["logs"][0]["trigger_kind"] == "定时复盘"


def test_anti_chase_bias_and_tp_cooldown():
    up = _make_uptrend_pullback_candles(200)
    # Very tight bias cap (0.6%) should block overextended buy signals compared to wide cap (4.0%)
    ev_loose = evaluate_strategy(up, "flagship_short", {"max_bias_pct": 4.0, "htf_filter": 0}, bar="5m")
    ev_tight = evaluate_strategy(up, "flagship_short", {"max_bias_pct": 0.6, "htf_filter": 0}, bar="5m")
    assert sum(1 for e in ev_loose["events"] if e == 1) >= sum(1 for e in ev_tight["events"] if e == 1)
    assert "atr_pct" in ev_loose["summary"]
    assert "htf_bullish" in ev_loose["summary"]

    # Backtester respects tp_cooldown_bars without error
    bt = run_backtest(
        candles=up,
        bar="5m",
        params={"max_bias_pct": 1.6, "htf_filter": 1},
        stop_loss_pct=1.6,
        breakeven_trigger_pct=1.0,
        breakeven_floor_pct=0.35,
        trailing_trigger_pct=1.8,
        trailing_drop_pct=0.5,
        cooldown_bars=4,
        tp_cooldown_bars=3,
    )
    assert bt["candle_count"] == 200
    assert bt["metrics"]["max_drawdown_pct"] <= 0.0


def test_htf_15m_gate_blocks_bear_bounce_without_lookahead():
    # Create 240 bars of steep downtrend followed by a tiny 10-bar dead-cat bounce
    idx = pd.date_range("2026-12-01 00:00", periods=250, freq="5min", tz="UTC")
    prices = np.concatenate([np.linspace(55000, 48000, 235), np.linspace(48000, 48900, 15)])
    close = pd.Series(prices, index=idx, dtype=float)
    open_s = close.shift(1).fillna(close.iloc[0])
    df = pd.DataFrame({
        "开盘": open_s,
        "最高": np.maximum(open_s, close) * 1.002,
        "最低": np.minimum(open_s, close) * 0.998,
        "收盘": close,
        "volume": [150.0] * len(idx),
        "amount": close * 150.0,
    }, index=idx)
    ev = evaluate_strategy(df, "flagship_short", {"trend_ema": 25, "pullback_ema": 8, "htf_filter": 1}, bar="5m")
    assert ev["summary"]["htf_bullish"] is False
    assert all(e != 1 for e in ev["events"][-15:])


def test_ai_reviewer_walk_forward_train_val_scoring(tmp_path, monkeypatch):
    import ai_reviewer
    from strategy_runner import FlagshipEngine

    db_path = tmp_path / "ai_wf.sqlite3"
    engine = FlagshipEngine(database=db_path)
    monkeypatch.setattr(ai_reviewer, "flagship", engine)
    reviewer = ai_reviewer.AiReviewer(database=db_path)
    reviewer.update_config(ai_reviewer.AiReviewConfig(
        mode="auto", enabled=True, provider="deepseek", base_url="https://api.deepseek.com/v1",
        model="deepseek-flash", reasoning_effort="standard", interval_hours=4, daily_limit=0, auto_apply=True,
    ))
    long_candles = _make_uptrend_pullback_candles(420)
    monkeypatch.setattr(ai_reviewer, "load_ai_key", lambda: "sk-deepseek-dummy")
    monkeypatch.setattr(ai_reviewer, "load_site_and_credentials", lambda: ("全球站 · www.okx.com", None))
    monkeypatch.setattr(ai_reviewer, "closed_candles", lambda site, inst, bar="5m", limit=720: long_candles)
    monkeypatch.setattr(ai_reviewer, "call_llm", lambda **kw: {
        "text": '{"diagnosis": "样本外验证测试", "should_update": true, "changes_summary": "双段验证优化", "suggested": {"trend_ema": 40, "pullback_ema": 11, "rsi_entry": 56, "vol_mult": 0.65, "max_bias_pct": 1.6, "htf_filter": 1, "stop_loss_pct": 1.6, "breakeven_trigger_pct": 1.05, "breakeven_floor_pct": 0.35, "trailing_trigger_pct": 1.8, "trailing_drop_pct": 0.5, "cooldown_minutes": 20, "tp_cooldown_minutes": 15}}',
        "input_tokens": 600, "output_tokens": 220, "reasoning_tokens": 0, "total_tokens": 820,
    })

    st = reviewer.trigger_review(trigger_kind="manual")
    assert st["logs"][0]["applied"] is True
    assert "训练" in st["logs"][0]["new_score_text"] and "验证" in st["logs"][0]["new_score_text"]
