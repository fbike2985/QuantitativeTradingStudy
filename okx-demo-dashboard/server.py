"""FastAPI backend for the ultra-clean beginner-friendly OKX Demo Dashboard (Single Flagship Strategy)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from typing import Any

import ccxt
from fastapi import FastAPI, HTTPException, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ai_reviewer import AiReviewConfig, ai_reviewer
from backtester import run_backtest
from config_store import (
    clear_credentials, load_site_and_credentials, masked_status,
    save_credentials,
)
from live_quote import LiveQuote
from okx_reader import (
    BARS, DemoCredentials, INSTRUMENTS, OrderProblem, SITES,
    account_overview, closed_candles, daily_market_stats, problem, usd_cny_rate,
)
from strategies import evaluate_strategy, list_strategies
from strategy_runner import FlagshipConfig, flagship


ROOT = Path(__file__).resolve().parent
WEB_DIST = ROOT / "web" / "dist"
BEIJING_OFFSET = timedelta(hours=8)
API_ERRORS = (ccxt.BaseError, OrderProblem, ValueError, TypeError, KeyError)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    flagship.auto_resume()
    ai_reviewer.start_scheduler()
    yield


app = FastAPI(title="OKX 模拟盘极简短线控制台", version="3.0.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://127.0.0.1:5173", "http://localhost:5173", "http://127.0.0.1:8512"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_LIVE_QUOTES: dict[tuple[str, str], LiveQuote] = {}


def get_live_quote(site: str, instrument: str) -> LiveQuote:
    key = (site, instrument)
    if key not in _LIVE_QUOTES:
        _LIVE_QUOTES[key] = LiveQuote(site, instrument)
    return _LIVE_QUOTES[key]


def _require_credentials() -> tuple[str, DemoCredentials]:
    site, creds = load_site_and_credentials()
    if creds is None:
        raise HTTPException(status_code=400, detail="尚未配置 OKX 模拟盘 API 凭证，请先在右上角「连接模拟盘」填入。")
    return site, creds


def _fmt_bj(ts) -> str:
    return (ts + BEIJING_OFFSET).strftime("%m-%d %H:%M")


# ---------------- Pydantic Models ----------------

class CredentialsPayload(BaseModel):
    site: str
    api_key: str
    secret: str
    passphrase: str


_DEFAULT_FLAGSHIP = FlagshipConfig()


class FlagshipConfigPayload(BaseModel):
    instrument: str = _DEFAULT_FLAGSHIP.instrument
    bar: str = _DEFAULT_FLAGSHIP.bar
    order_usdt: float = Field(default=_DEFAULT_FLAGSHIP.order_usdt, ge=10.0)
    stop_loss_pct: float = Field(default=_DEFAULT_FLAGSHIP.stop_loss_pct, ge=0.3, le=20.0)
    breakeven_trigger_pct: float = Field(default=_DEFAULT_FLAGSHIP.breakeven_trigger_pct, ge=0.0, le=15.0)
    breakeven_floor_pct: float = Field(default=_DEFAULT_FLAGSHIP.breakeven_floor_pct, ge=0.0, le=10.0)
    trailing_trigger_pct: float = Field(default=_DEFAULT_FLAGSHIP.trailing_trigger_pct, ge=0.5, le=25.0)
    trailing_drop_pct: float = Field(default=_DEFAULT_FLAGSHIP.trailing_drop_pct, ge=0.15, le=10.0)
    cooldown_minutes: int = Field(default=_DEFAULT_FLAGSHIP.cooldown_minutes, ge=0, le=2880)
    tp_cooldown_minutes: int = Field(default=_DEFAULT_FLAGSHIP.tp_cooldown_minutes, ge=0, le=1440)
    params: dict[str, Any] = Field(default_factory=dict)


class AiConfigPayload(BaseModel):
    mode: str = "auto"
    enabled: bool = True
    provider: str = "openai"
    base_url: str = ""
    model: str = "gpt-6.2-astra"
    reasoning_effort: str = "high"
    interval_hours: int = Field(default=6, ge=2, le=24)
    daily_limit: int = Field(default=0, ge=0, le=99)
    auto_apply: bool = True


class AiProbePayload(BaseModel):
    api_key: str = ""
    provider: str = "auto"
    base_url: str = ""


class BacktestPayload(BaseModel):
    instrument: str = _DEFAULT_FLAGSHIP.instrument
    bar: str = _DEFAULT_FLAGSHIP.bar
    limit: int = Field(default=960, ge=60, le=2200)
    params: dict[str, Any] = Field(default_factory=dict)
    initial_capital: float = Field(default=5000.0, ge=100.0)
    order_usdt: float = Field(default=_DEFAULT_FLAGSHIP.order_usdt, ge=10.0)
    stop_loss_pct: float = Field(default=_DEFAULT_FLAGSHIP.stop_loss_pct, ge=0.0, le=20.0)
    breakeven_trigger_pct: float = Field(default=_DEFAULT_FLAGSHIP.breakeven_trigger_pct, ge=0.0, le=15.0)
    breakeven_floor_pct: float = Field(default=_DEFAULT_FLAGSHIP.breakeven_floor_pct, ge=0.0, le=10.0)
    trailing_trigger_pct: float = Field(default=_DEFAULT_FLAGSHIP.trailing_trigger_pct, ge=0.0, le=25.0)
    trailing_drop_pct: float = Field(default=_DEFAULT_FLAGSHIP.trailing_drop_pct, ge=0.1, le=10.0)
    cooldown_minutes: int = Field(default=_DEFAULT_FLAGSHIP.cooldown_minutes, ge=0, le=2880)
    tp_cooldown_minutes: int = Field(default=_DEFAULT_FLAGSHIP.tp_cooldown_minutes, ge=0, le=1440)


# ---------------- Meta & Credentials ----------------

@app.get("/api/meta")
def api_meta():
    return {
        "sites": list(SITES.keys()),
        "instruments": list(INSTRUMENTS),
        "bars": [{"id": k, "label": v["label"]} for k, v in BARS.items()],
        "strategies": list_strategies(),
        "fx": usd_cny_rate(),
    }


@app.get("/api/config/status")
def api_config_status():
    return masked_status()


@app.post("/api/config/credentials")
def api_save_credentials(payload: CredentialsPayload):
    if payload.site not in SITES:
        raise HTTPException(status_code=400, detail="不支持的 OKX 站点。")
    creds = DemoCredentials(
        key=payload.api_key.strip(),
        secret=payload.secret.strip(),
        passphrase=payload.passphrase.strip(),
    )
    try:
        ov = account_overview(payload.site, creds)
    except API_ERRORS as exc:
        raise HTTPException(status_code=400, detail=problem(exc)) from exc
    save_credentials(payload.site, creds.key, creds.secret, creds.passphrase)
    return {
        "ok": True,
        "status": masked_status(),
        "total_eq_usd": ov["total_eq_usd"],
        "can_trade": ov["can_trade"],
    }


@app.delete("/api/config/credentials")
def api_clear_credentials():
    flagship.stop()
    clear_credentials()
    return {"ok": True, "status": masked_status()}


# ---------------- Aggregated Beginner Dashboard ----------------

@app.get("/api/dashboard")
def api_dashboard():
    site, creds = load_site_and_credentials()
    fx = usd_cny_rate()
    cfg = flagship.load_config()

    q = get_live_quote(site, cfg.instrument).snapshot()
    live_price = float(q.price) if q else None

    # Daily standard OHLC market info (today open, prev close, high, low, last, change)
    market_daily = None
    try:
        market_daily = daily_market_stats(site, cfg.instrument)
        if live_price is None:
            live_price = market_daily["last_price"]
    except Exception:
        pass

    account_data = None
    account_error = ""
    if creds is not None:
        try:
            ov = account_overview(site, creds)
            account_data = {
                "total_eq_usd": ov["total_eq_usd"],
                "usdt_avail": ov["usdt_avail"],
                "usdt_total": ov["usdt_total"],
                "holdings_usd": ov["holdings_usd"],
                "can_trade": ov["can_trade"],
                "assets": ov["assets"],
                "updated_bj": (datetime.now(timezone.utc) + BEIJING_OFFSET).strftime("%H:%M:%S"),
            }
        except API_ERRORS as exc:
            account_error = problem(exc)

    return {
        "fx": fx,
        "config_status": masked_status(),
        "account": account_data,
        "account_error": account_error,
        "market_daily": market_daily,
        "flagship": flagship.snapshot(live_price=live_price),
        "ai_review": ai_reviewer.status(),
    }


# ---------------- AI Strategy Coach (Review-Only) ----------------

@app.get("/api/ai/status")
def api_ai_status():
    return ai_reviewer.status()


@app.post("/api/ai/config")
def api_ai_config(payload: AiConfigPayload):
    cfg = AiReviewConfig(
        mode=payload.mode,
        enabled=payload.enabled,
        provider=payload.provider,
        base_url=payload.base_url,
        model=payload.model,
        reasoning_effort=payload.reasoning_effort,
        interval_hours=payload.interval_hours,
        daily_limit=payload.daily_limit,
        auto_apply=payload.auto_apply,
    )
    return ai_reviewer.update_config(cfg)


@app.post("/api/ai/probe")
def api_ai_probe(payload: AiProbePayload):
    try:
        return ai_reviewer.probe_and_configure(
            api_key=payload.api_key,
            provider=payload.provider,
            custom_base_url=payload.base_url,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/ai/review")
def api_ai_trigger_review():
    try:
        return ai_reviewer.trigger_review(trigger_kind="manual", force=True)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/ai/apply/{log_id}")
def api_ai_apply_suggestion(log_id: int):
    try:
        return ai_reviewer.apply_log_suggestion(log_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------- Flagship Controls ----------------

@app.post("/api/flagship/config")
def api_flagship_config(payload: FlagshipConfigPayload):
    cfg = FlagshipConfig(
        instrument=payload.instrument,
        bar=payload.bar,
        order_usdt=payload.order_usdt,
        stop_loss_pct=payload.stop_loss_pct,
        breakeven_trigger_pct=payload.breakeven_trigger_pct,
        breakeven_floor_pct=payload.breakeven_floor_pct,
        trailing_trigger_pct=payload.trailing_trigger_pct,
        trailing_drop_pct=payload.trailing_drop_pct,
        cooldown_minutes=payload.cooldown_minutes,
        tp_cooldown_minutes=payload.tp_cooldown_minutes,
        params=payload.params,
    )
    try:
        return flagship.update_config(cfg)
    except API_ERRORS as exc:
        raise HTTPException(status_code=400, detail=problem(exc)) from exc


@app.post("/api/flagship/start")
def api_flagship_start():
    _require_credentials()
    try:
        return flagship.start()
    except API_ERRORS as exc:
        raise HTTPException(status_code=400, detail=problem(exc)) from exc


@app.post("/api/flagship/stop")
def api_flagship_stop():
    return flagship.stop()


@app.post("/api/flagship/close-now")
def api_flagship_close_now():
    _require_credentials()
    try:
        return flagship.manual_close_now()
    except API_ERRORS as exc:
        raise HTTPException(status_code=400, detail=problem(exc)) from exc


@app.post("/api/flagship/reset-ledger")
def api_flagship_reset_ledger():
    try:
        return flagship.reset_ledger()
    except API_ERRORS as exc:
        raise HTTPException(status_code=400, detail=problem(exc)) from exc


# ---------------- Market Chart & Backtest ----------------

@app.get("/api/market/chart")
def api_market_chart(
    instrument: str | None = Query(None),
    bar: str | None = Query(None),
    limit: int = Query(200, ge=60, le=400),
    params: str = Query("{}"),
):
    site, _ = load_site_and_credentials()
    cfg = flagship.load_config()
    inst = instrument or cfg.instrument
    use_bar = bar or cfg.bar
    if inst not in INSTRUMENTS:
        raise HTTPException(status_code=400, detail="不支持的交易对。")
    if use_bar not in BARS:
        raise HTTPException(status_code=400, detail="不支持的 K 线周期。")
    try:
        parsed_params = json.loads(params) if params and params != "{}" else cfg.params
    except json.JSONDecodeError:
        parsed_params = cfg.params

    try:
        candles = closed_candles(site, inst, bar=use_bar, limit=limit)
    except API_ERRORS as exc:
        raise HTTPException(status_code=502, detail=problem(exc)) from exc

    if candles.empty:
        raise HTTPException(status_code=404, detail="暂无行情数据。")

    ev = evaluate_strategy(candles, "flagship_short", parsed_params, bar=use_bar)
    times = [_fmt_bj(t) for t in candles.index]
    ohlc = [
        [round(float(r["开盘"]), 2), round(float(r["收盘"]), 2), round(float(r["最低"]), 2), round(float(r["最高"]), 2)]
        for _, r in candles.iterrows()
    ]
    closes = [round(float(v), 2) for v in candles["收盘"]]
    volumes = [round(float(v), 4) for v in candles["volume"]]
    last_close = closes[-1]
    prev_close = closes[-2] if len(closes) >= 2 else last_close
    change_pct = round((last_close - prev_close) / prev_close * 100, 2) if prev_close else 0.0

    return {
        "instrument": inst,
        "bar": use_bar,
        "bar_label": BARS[use_bar]["label"],
        "last_close": last_close,
        "change_pct": change_pct,
        "times": times,
        "ohlc": ohlc,
        "closes": closes,
        "volumes": volumes,
        "overlays": ev["overlays"],
        "signals": ev["signals"],
        "summary": ev["summary"],
        "params": ev["params"],
    }


@app.post("/api/backtest/run")
def api_backtest_run(payload: BacktestPayload):
    site, _ = load_site_and_credentials()
    if payload.instrument not in INSTRUMENTS:
        raise HTTPException(status_code=400, detail="不支持的交易对。")
    if payload.bar not in BARS:
        raise HTTPException(status_code=400, detail="不支持的 K 线周期。")
    bar_mins = BARS[payload.bar]["minutes"]
    cooldown_bars = max(0, int(round(payload.cooldown_minutes / bar_mins)))
    tp_cooldown_bars = max(0, int(round(payload.tp_cooldown_minutes / bar_mins)))
    time_stop_bars = 0 if payload.bar in ("15m", "1H", "4H") else max(4, int(round(60 / bar_mins)))
    try:
        candles = closed_candles(site, payload.instrument, bar=payload.bar, limit=payload.limit)
        report = run_backtest(
            candles=candles,
            strategy_id="flagship_short",
            params=payload.params,
            bar=payload.bar,
            initial_capital=payload.initial_capital,
            order_usdt=payload.order_usdt,
            stop_loss_pct=payload.stop_loss_pct,
            breakeven_trigger_pct=payload.breakeven_trigger_pct,
            breakeven_floor_pct=payload.breakeven_floor_pct,
            trailing_trigger_pct=payload.trailing_trigger_pct,
            trailing_drop_pct=payload.trailing_drop_pct,
            cooldown_bars=cooldown_bars,
            tp_cooldown_bars=tp_cooldown_bars,
            time_stop_bars=time_stop_bars,
        )
    except API_ERRORS as exc:
        raise HTTPException(status_code=400, detail=problem(exc)) from exc
    report["instrument"] = payload.instrument
    report["fx"] = usd_cny_rate()
    return report


@app.websocket("/ws/quote")
async def ws_quote(websocket: WebSocket):
    await websocket.accept()
    try:
        while True:
            site, _ = load_site_and_credentials()
            cfg = flagship.load_config()
            q = get_live_quote(site, cfg.instrument).snapshot()
            await websocket.send_json({
                "instrument": cfg.instrument,
                "price": float(q.price) if q else None,
                "fresh": q.fresh if q else False,
                "time_bj": (q.timestamp + BEIJING_OFFSET).strftime("%H:%M:%S") if q else "—",
            })
            await asyncio.sleep(2)
    except WebSocketDisconnect:
        return


# ---------------- Static Frontend Hosting ----------------

if WEB_DIST.exists():
    assets_dir = WEB_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")


@app.get("/{full_path:path}")
def serve_spa(full_path: str):
    if full_path.startswith("api/") or full_path.startswith("ws/"):
        raise HTTPException(status_code=404, detail="API endpoint not found.")
    index_file = WEB_DIST / "index.html"
    if index_file.exists():
        return FileResponse(str(index_file))
    return {"message": "OKX Demo Flagship API is running."}


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("server:app", host="127.0.0.1", port=8512, reload=False)
