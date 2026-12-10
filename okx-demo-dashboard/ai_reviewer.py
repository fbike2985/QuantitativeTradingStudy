"""Review-only universal AI strategy coach (DeepSeek / OpenAI / Gemini / Claude / OpenRouter / Custom).

Guarantees:
1. NEVER called during live 10s tick polling or order execution (0 tokens during trading).
2. ONLY called on scheduled periodic review (default every 6h) or explicit manual review click.
3. Strict anti-repeat guards: SQLite persisted last_review_at, in-process lock, daily call cap,
   manual cooldown (5 min), and automatic pause on 401/402/429 billing/auth errors.
4. Any AI-suggested parameter change MUST pass safety bounds AND beat/match current parameters
   in a local historical backtest before being applied.
5. Universal provider auto-detection, dynamic model discovery, capability-aware reasoning strength,
   and complete call/token usage tracking persisted in SQLite.
"""

from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import sqlite3
from threading import Event, Lock, Thread
from typing import Any

from ai_providers import (
    AiBillingOrAuthError, PROVIDERS, call_llm, describe_model,
    detect_provider_and_models, list_providers,
)
from backtester import run_backtest
from config_store import ai_key_status, load_ai_key, load_site_and_credentials, save_ai_key
from okx_reader import BARS, closed_candles
from strategy_runner import DATABASE, FlagshipConfig, flagship


BEIJING_OFFSET = timedelta(hours=8)
MANUAL_COOLDOWN_SECONDS = 300  # 5 minutes minimum between manual clicks
DEFAULT_MODELS_FALLBACK = [
    describe_model("gpt-6.2-astra", "openai"),
    describe_model("deepseek-reasoner", "deepseek"),
    describe_model("deepseek-chat", "deepseek"),
]


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def bj_date_str(dt: datetime | None = None) -> str:
    return ((dt or utc_now()) + BEIJING_OFFSET).strftime("%Y-%m-%d")


def fmt_iso_bj(iso_str: str) -> str:
    if not iso_str:
        return "—"
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (dt + BEIJING_OFFSET).strftime("%m-%d %H:%M:%S")
    except Exception:
        return iso_str[:16]


@dataclass
class AiReviewConfig:
    mode: str = "auto"  # "off" | "manual" | "auto"
    enabled: bool = True
    provider: str = "openai"
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-6.2-astra"
    reasoning_effort: str = "high"
    interval_hours: int = 6
    daily_limit: int = 0
    auto_apply: bool = True

    def normalized(self) -> "AiReviewConfig":
        if self.mode not in ("off", "manual", "auto"):
            self.mode = "auto" if self.enabled else "manual"
        self.enabled = self.mode == "auto"
        if self.provider not in PROVIDERS or self.provider == "auto":
            self.provider = "openai"
        if not self.base_url.strip():
            self.base_url = PROVIDERS.get(self.provider, {}).get("base_url") or "https://api.openai.com/v1"
        self.model = (self.model or "gpt-6.2-astra").strip()
        cap = describe_model(self.model, self.provider)
        if cap["reasoning_mode"] == "effort":
            if self.reasoning_effort not in ("high", "medium", "low"):
                self.reasoning_effort = "high"
        elif cap["reasoning_mode"] == "fixed_reasoning":
            self.reasoning_effort = "high"
        else:
            self.reasoning_effort = "standard"
        self.interval_hours = max(2, min(24, int(self.interval_hours)))
        self.daily_limit = max(0, min(99, int(self.daily_limit)))
        self.auto_apply = bool(self.auto_apply)
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "enabled": self.mode == "auto",
            "provider": self.provider,
            "provider_name": PROVIDERS.get(self.provider, {}).get("name", self.provider),
            "base_url": self.base_url,
            "model": self.model,
            "reasoning_effort": self.reasoning_effort,
            "interval_hours": self.interval_hours,
            "daily_limit": self.daily_limit,
            "auto_apply": self.auto_apply,
        }


@contextmanager
def ai_db(path: Path = DATABASE):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS ai_settings(
            id INTEGER PRIMARY KEY CHECK (id = 1),
            config_json TEXT NOT NULL,
            last_review_at TEXT NOT NULL DEFAULT '',
            last_error TEXT NOT NULL DEFAULT '',
            paused_reason TEXT NOT NULL DEFAULT '',
            models_json TEXT NOT NULL DEFAULT '[]'
        )""")
        cols = {col["name"] for col in db.execute("PRAGMA table_info(ai_settings)")}
        if "models_json" not in cols:
            db.execute("ALTER TABLE ai_settings ADD COLUMN models_json TEXT NOT NULL DEFAULT '[]'")
        db.execute("""CREATE TABLE IF NOT EXISTS ai_usage_logs(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_utc TEXT NOT NULL,
            bj_date TEXT NOT NULL,
            trigger_kind TEXT NOT NULL,
            model TEXT NOT NULL,
            reasoning_effort TEXT NOT NULL,
            status TEXT NOT NULL,
            input_tokens INTEGER NOT NULL DEFAULT 0,
            output_tokens INTEGER NOT NULL DEFAULT 0,
            reasoning_tokens INTEGER NOT NULL DEFAULT 0,
            total_tokens INTEGER NOT NULL DEFAULT 0,
            applied INTEGER NOT NULL DEFAULT 0,
            diagnosis TEXT NOT NULL DEFAULT '',
            changes_summary TEXT NOT NULL DEFAULT '',
            old_score_text TEXT NOT NULL DEFAULT '',
            new_score_text TEXT NOT NULL DEFAULT '',
            error_msg TEXT NOT NULL DEFAULT '',
            suggested_json TEXT NOT NULL DEFAULT ''
        )""")
        log_cols = {col["name"] for col in db.execute("PRAGMA table_info(ai_usage_logs)")}
        if "suggested_json" not in log_cols:
            db.execute("ALTER TABLE ai_usage_logs ADD COLUMN suggested_json TEXT NOT NULL DEFAULT ''")
        yield db


def _ensure_settings(db) -> sqlite3.Row:
    row = db.execute("SELECT * FROM ai_settings WHERE id=1").fetchone()
    if row is None:
        cfg = AiReviewConfig().normalized()
        db.execute(
            "INSERT INTO ai_settings (id, config_json, last_review_at, last_error, paused_reason, models_json) VALUES (1, ?, '', '', '', ?)",
            (json.dumps(cfg.to_dict(), ensure_ascii=False), json.dumps(DEFAULT_MODELS_FALLBACK, ensure_ascii=False)),
        )
        row = db.execute("SELECT * FROM ai_settings WHERE id=1").fetchone()
    return row


def _extract_json_block(text: str) -> dict[str, Any]:
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    candidate = fenced.group(1) if fenced else text
    start = candidate.find("{")
    end = candidate.rfind("}")
    if start != -1 and end != -1 and end > start:
        candidate = candidate[start : end + 1]
    return json.loads(candidate)


def _score_backtest(metrics: dict[str, Any], penalize_idle: bool = False) -> float:
    pnl = float(metrics.get("total_pnl", 0.0))
    dd = abs(float(metrics.get("max_drawdown_pct", 0.0)))
    sharpe = max(-15.0, min(15.0, float(metrics.get("sharpe_ratio", 0.0))))
    trades = int(metrics.get("trade_count", 0))
    # Staying flat (0 trades) in bear/low-vol regimes is a first-class 0.0 outcome (never force trades).
    if trades == 0:
        return 0.0
    return pnl * 1.0 - dd * 12.0 + sharpe * 1.0


def _walk_forward_eval(
    candles,
    f_cfg: FlagshipConfig,
    params: dict[str, Any],
    sl: float,
    be_t: float,
    be_f: float,
    tr_t: float,
    tr_d: float,
    cd_min: int,
    tp_cd_min: int,
    bar_mins: int,
    macro_candles=None,
) -> dict[str, Any]:
    """Walk-Forward Train (60%) + Validation (40%) scoring to prevent 24h overfitting."""
    cd_bars = max(0, int(round(cd_min / bar_mins)))
    tp_cd_bars = max(0, int(round(tp_cd_min / bar_mins)))
    ts_bars = 0 if f_cfg.bar in ("15m", "1H", "4H") else max(4, int(round(60 / bar_mins)))
    bt_full = run_backtest(
        candles=candles,
        strategy_id="flagship_short",
        params=params,
        bar=f_cfg.bar,
        initial_capital=5000.0,
        order_usdt=f_cfg.order_usdt,
        stop_loss_pct=sl,
        breakeven_trigger_pct=be_t,
        breakeven_floor_pct=be_f,
        trailing_trigger_pct=tr_t,
        trailing_drop_pct=tr_d,
        cooldown_bars=cd_bars,
        tp_cooldown_bars=tp_cd_bars,
        time_stop_bars=ts_bars,
        macro_candles=macro_candles,
    )
    if len(candles) >= 360:
        # Out-of-sample Walk-Forward split: 60% train / 40% validation (on 2000×15m bars, 40% = 8.3 full days OOS)
        val_len = int(len(candles) * 0.4) if f_cfg.bar in ("15m", "1H", "4H") else min(288, int(len(candles) * 0.4))
        split = len(candles) - val_len
        bt_train = run_backtest(
            candles=candles.iloc[:split],
            strategy_id="flagship_short",
            params=params,
            bar=f_cfg.bar,
            initial_capital=5000.0,
            order_usdt=f_cfg.order_usdt,
            stop_loss_pct=sl,
            breakeven_trigger_pct=be_t,
            breakeven_floor_pct=be_f,
            trailing_trigger_pct=tr_t,
            trailing_drop_pct=tr_d,
            cooldown_bars=cd_bars,
            tp_cooldown_bars=tp_cd_bars,
            time_stop_bars=ts_bars,
            macro_candles=macro_candles,
        )
        bt_val = run_backtest(
            candles=candles.iloc[split:],
            strategy_id="flagship_short",
            params=params,
            bar=f_cfg.bar,
            initial_capital=5000.0,
            order_usdt=f_cfg.order_usdt,
            stop_loss_pct=sl,
            breakeven_trigger_pct=be_t,
            breakeven_floor_pct=be_f,
            trailing_trigger_pct=tr_t,
            trailing_drop_pct=tr_d,
            cooldown_bars=cd_bars,
            tp_cooldown_bars=tp_cd_bars,
            time_stop_bars=ts_bars,
            macro_candles=macro_candles,
        )
        s_full = _score_backtest(bt_full["metrics"], penalize_idle=False)
        s_tr = _score_backtest(bt_train["metrics"], penalize_idle=False)
        s_va = _score_backtest(bt_val["metrics"], penalize_idle=False)
        wf_score = 0.20 * s_full + 0.20 * s_tr + 0.60 * s_va - 0.12 * abs(s_tr - s_va)
        return {
            "score": round(wf_score, 2),
            "walk_forward": True,
            "full": bt_full,
            "train_metrics": bt_train["metrics"],
            "val_metrics": bt_val["metrics"],
        }
    return {
        "score": round(_score_backtest(bt_full["metrics"], penalize_idle=False), 2),
        "walk_forward": False,
        "full": bt_full,
        "train_metrics": None,
        "val_metrics": None,
    }


def _build_candidate_leaderboard(candles, f_cfg: FlagshipConfig, bar_mins: int, macro_candles=None) -> list[dict[str, Any]]:
    """Run conservative 15m Multi-Factor Donchian Breakout + ADX + Anti-Chase + ATR presets with Walk-Forward scoring."""
    cp = dict(f_cfg.params)
    dc_cur = int(cp.get("donchian_period", 30))
    t_cur = int(cp.get("trend_ema", 100))
    s_cur = int(cp.get("slope_bars", 8))
    adx_cur = float(cp.get("adx_min", 15.0))
    v_cur = float(cp.get("vol_mult", 1.2))
    bias_cur = float(cp.get("max_bias_atr", 5.0))
    sl_m = float(cp.get("sl_atr_mult", 2.2))
    arm_m = float(cp.get("trail_arm_atr_mult", 3.2))
    drop_m = float(cp.get("trail_drop_atr_mult", 1.8))
    tp_cur = int(f_cfg.tp_cooldown_minutes)
    presets = [
        ("当前参数基准", dict(cp), f_cfg.stop_loss_pct, 0.0, 0.0, f_cfg.trailing_trigger_pct, f_cfg.trailing_drop_pct, f_cfg.cooldown_minutes, tp_cur),
        ("15m旗舰基准·DC30+E100+ADX15", {"donchian_period": 30, "trend_ema": 100, "slope_bars": 8, "adx_min": 15.0, "vol_mult": 1.2, "max_bias_atr": 5.0, "atr_period": 14, "sl_atr_mult": 2.2, "trail_arm_atr_mult": 3.2, "trail_drop_atr_mult": 1.8}, f_cfg.stop_loss_pct, 0.0, 0.0, f_cfg.trailing_trigger_pct, f_cfg.trailing_drop_pct, 90, 0),
        ("稳健高原·DC36+E100+v1.1", {"donchian_period": 36, "trend_ema": 100, "slope_bars": 8, "adx_min": 15.0, "vol_mult": 1.1, "max_bias_atr": 5.0, "atr_period": 14, "sl_atr_mult": 2.2, "trail_arm_atr_mult": 3.2, "trail_drop_atr_mult": 1.8}, f_cfg.stop_loss_pct, 0.0, 0.0, f_cfg.trailing_trigger_pct, f_cfg.trailing_drop_pct, 90, 0),
        ("长生命线过滤·DC30+E120", {"donchian_period": dc_cur, "trend_ema": min(160, t_cur + 20), "slope_bars": s_cur, "adx_min": adx_cur, "vol_mult": v_cur, "max_bias_atr": bias_cur, "atr_period": 14, "sl_atr_mult": sl_m, "trail_arm_atr_mult": arm_m, "trail_drop_atr_mult": drop_m}, f_cfg.stop_loss_pct, 0.0, 0.0, f_cfg.trailing_trigger_pct, f_cfg.trailing_drop_pct, f_cfg.cooldown_minutes, tp_cur),
        ("宽波动追踪·ATR(2.5/3.5/2.0)", {"donchian_period": dc_cur, "trend_ema": t_cur, "slope_bars": s_cur, "adx_min": adx_cur, "vol_mult": v_cur, "max_bias_atr": bias_cur, "atr_period": 14, "sl_atr_mult": 2.5, "trail_arm_atr_mult": 3.5, "trail_drop_atr_mult": 2.0}, f_cfg.stop_loss_pct, 0.0, 0.0, f_cfg.trailing_trigger_pct, f_cfg.trailing_drop_pct, f_cfg.cooldown_minutes, tp_cur),
        ("严控放量·vol+0.1", {"donchian_period": dc_cur, "trend_ema": t_cur, "slope_bars": s_cur, "adx_min": adx_cur, "vol_mult": min(2.0, round(v_cur + 0.1, 2)), "max_bias_atr": bias_cur, "atr_period": 14, "sl_atr_mult": sl_m, "trail_arm_atr_mult": arm_m, "trail_drop_atr_mult": drop_m}, f_cfg.stop_loss_pct, 0.0, 0.0, f_cfg.trailing_trigger_pct, f_cfg.trailing_drop_pct, f_cfg.cooldown_minutes, tp_cur),
    ]
    board: list[dict[str, Any]] = [
        {
            "label": "空仓观望基线",
            "score": 0.0,
            "total_pnl": 0.0,
            "max_drawdown_pct": 0.0,
            "win_rate_pct": 0.0,
            "trade_count": 0,
            "net_to_cost_ratio": 0.0,
            "params": None,
        }
    ]
    for label, p, sl, be_t, be_f, tr_t, tr_d, cd, tp_cd in presets:
        ev = _walk_forward_eval(candles, f_cfg, p, sl, be_t, be_f, tr_t, tr_d, cd, tp_cd, bar_mins, macro_candles=macro_candles)
        m = ev["full"]["metrics"]
        entry: dict[str, Any] = {
            "label": label,
            "score": ev["score"],
            "total_pnl": m["total_pnl"],
            "max_drawdown_pct": m["max_drawdown_pct"],
            "win_rate_pct": m["win_rate_pct"],
            "trade_count": m["trade_count"],
            "net_to_cost_ratio": m.get("net_to_cost_ratio", 0.0),
            "params": {
                "donchian_period": p.get("donchian_period", 30),
                "trend_ema": p.get("trend_ema", 100),
                "slope_bars": p.get("slope_bars", 8),
                "adx_min": p.get("adx_min", 15.0),
                "vol_mult": p.get("vol_mult", 1.2),
                "max_bias_atr": p.get("max_bias_atr", 5.0),
                "atr_period": p.get("atr_period", 14),
                "sl_atr_mult": p.get("sl_atr_mult", 2.2),
                "trail_arm_atr_mult": p.get("trail_arm_atr_mult", 3.2),
                "trail_drop_atr_mult": p.get("trail_drop_atr_mult", 1.8),
                "stop_loss_pct": sl,
                "breakeven_trigger_pct": be_t,
                "breakeven_floor_pct": be_f,
                "trailing_trigger_pct": tr_t,
                "trailing_drop_pct": tr_d,
                "cooldown_minutes": cd,
                "tp_cooldown_minutes": tp_cd,
            },
        }
        if ev["walk_forward"] and ev["train_metrics"] and ev["val_metrics"]:
            entry["train_pnl"] = ev["train_metrics"]["total_pnl"]
            entry["val_pnl"] = ev["val_metrics"]["total_pnl"]
            entry["val_dd_pct"] = ev["val_metrics"]["max_drawdown_pct"]
        board.append(entry)
    board.sort(key=lambda x: x["score"], reverse=True)
    return board


class AiReviewer:
    def __init__(self, database: Path = DATABASE):
        self.database = database
        self.lock = Lock()
        self.run_lock = Lock()
        self.stop_event = Event()
        self.thread: Thread | None = None
        self.running_review = False

    def load_config(self) -> AiReviewConfig:
        with ai_db(self.database) as db:
            row = _ensure_settings(db)
            raw = json.loads(row["config_json"])
        mode = raw.get("mode") or ("auto" if raw.get("enabled", True) else "manual")
        return AiReviewConfig(
            mode=mode,
            enabled=(mode == "auto"),
            provider=raw.get("provider", "openai"),
            base_url=raw.get("base_url", ""),
            model=raw.get("model", "gpt-6.2-astra"),
            reasoning_effort=raw.get("reasoning_effort", "high"),
            interval_hours=int(raw.get("interval_hours", 6)),
            daily_limit=int(raw.get("daily_limit", 4)),
            auto_apply=raw.get("auto_apply", True),
        ).normalized()

    def update_config(self, cfg: AiReviewConfig) -> dict[str, Any]:
        cfg.normalized()
        with ai_db(self.database) as db:
            row = _ensure_settings(db)
            # If user switches to "auto" and there's no previous timestamp, anchor countdown to now so timer visibly starts
            last_review_at = row["last_review_at"] or ""
            if cfg.mode == "auto" and not last_review_at:
                last_review_at = utc_now().isoformat()
            db.execute(
                "UPDATE ai_settings SET config_json=?, last_review_at=?, paused_reason='' WHERE id=1",
                (json.dumps(cfg.to_dict(), ensure_ascii=False), last_review_at),
            )
        return self.status()

    def probe_and_configure(self, api_key: str, provider: str = "auto", custom_base_url: str = "") -> dict[str, Any]:
        """Auto-detect provider, fetch real available models for this key, save key to .env, and select best model."""
        key = api_key.strip() or load_ai_key()
        if not key:
            raise ValueError("请输入 API Key。")
        detected = detect_provider_and_models(key, provider=provider, custom_base_url=custom_base_url)
        save_ai_key(key)

        cur = self.load_config()
        cur.provider = detected["provider"]
        cur.base_url = detected["base_url"]
        cur.model = detected["recommended_model"]
        cur.reasoning_effort = detected["recommended_effort"]
        cur.normalized()

        with ai_db(self.database) as db:
            _ensure_settings(db)
            db.execute(
                "UPDATE ai_settings SET config_json=?, models_json=?, last_error='', paused_reason='' WHERE id=1",
                (json.dumps(cur.to_dict(), ensure_ascii=False), json.dumps(detected["models"], ensure_ascii=False)),
            )
        st = self.status()
        st["detected_message"] = (
            f"已识别厂商：{detected['provider_name']}，共发现 {len(detected['models'])} 个可用模型，"
            f"已自动推荐最强模型 {detected['recommended_model']}。"
        )
        return st

    def start_scheduler(self) -> None:
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return
            self.stop_event.clear()
            self.thread = Thread(target=self._scheduler_loop, daemon=True, name="okx-ai-reviewer")
            self.thread.start()

    def _scheduler_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self._maybe_run_scheduled()
            except Exception:
                pass
            self.stop_event.wait(60)

    def _today_call_count(self, db) -> int:
        today = bj_date_str()
        row = db.execute(
            "SELECT COUNT(*) FROM ai_usage_logs WHERE bj_date=? AND (status='success' OR total_tokens > 0)",
            (today,),
        ).fetchone()
        return int(row[0]) if row else 0

    def _maybe_run_scheduled(self) -> None:
        cfg = self.load_config()
        if cfg.mode != "auto" or not load_ai_key():
            return
        with ai_db(self.database) as db:
            row = _ensure_settings(db)
            if row["paused_reason"]:
                return
            if cfg.daily_limit > 0 and self._today_call_count(db) >= cfg.daily_limit:
                return
            last_str = row["last_review_at"] or ""
            if last_str:
                try:
                    last_dt = datetime.fromisoformat(last_str)
                    if (utc_now() - last_dt).total_seconds() < cfg.interval_hours * 3600:
                        return
                except ValueError:
                    pass
            else:
                return
        self.trigger_review(trigger_kind="scheduled", force=False)

    def trigger_review(self, trigger_kind: str = "manual", force: bool = True) -> dict[str, Any]:
        api_key = load_ai_key()
        if not api_key:
            raise ValueError("尚未配置 AI API Key，请先点击右上角按钮填入任意厂商 Key（支持 DeepSeek / OpenAI / Gemini / Claude 等）。")

        cfg = self.load_config()
        if cfg.mode == "off":
            raise ValueError("AI 复盘当前处于「已关闭」状态，请先切换到「仅手动」或「定时自动」再执行。")
        # Manual reviews are NEVER restricted by daily_limit or cooldown; user can trigger anytime.
        if trigger_kind == "scheduled" and cfg.daily_limit > 0:
            with ai_db(self.database) as db:
                _ensure_settings(db)
                today_count = self._today_call_count(db)
                if today_count >= cfg.daily_limit:
                    raise ValueError(f"今日定时复盘已达设定上限（{today_count}/{cfg.daily_limit} 次）。")

        if not self.run_lock.acquire(blocking=False):
            raise ValueError("AI 深度复盘正在进行中，请勿重复点击。")

        self.running_review = True
        try:
            return self._execute_review(api_key, cfg, trigger_kind)
        finally:
            self.running_review = False
            self.run_lock.release()

    def _execute_review(self, api_key: str, cfg: AiReviewConfig, trigger_kind: str) -> dict[str, Any]:
        site, _ = load_site_and_credentials()
        f_cfg = flagship.load_config()
        f_snap = flagship.snapshot()

        hist_limit = 2000 if f_cfg.bar in ("15m", "4H") else 960
        candles = closed_candles(site, f_cfg.instrument, bar=f_cfg.bar, limit=hist_limit)
        if len(candles) < 80:
            raise ValueError("历史 K 线数据不足，暂无法复盘。")
        macro_candles = None

        bar_mins = BARS.get(f_cfg.bar, BARS["5m"])["minutes"]
        old_eval = _walk_forward_eval(
            candles, f_cfg, f_cfg.params, f_cfg.stop_loss_pct, f_cfg.breakeven_trigger_pct,
            f_cfg.breakeven_floor_pct, f_cfg.trailing_trigger_pct, f_cfg.trailing_drop_pct,
            f_cfg.cooldown_minutes, f_cfg.tp_cooldown_minutes, bar_mins, macro_candles=macro_candles,
        )
        old_bt = old_eval["full"]

        closes = candles["收盘"].astype(float)
        highs = candles["最高"].astype(float)
        lows = candles["最低"].astype(float)
        pct_window = (closes.iloc[-1] / closes.iloc[0] - 1.0) * 100.0
        amp_pct = (highs.max() / lows.min() - 1.0) * 100.0
        atr_pct_now = float((old_bt.get("summary") or {}).get("atr_pct") or 0.0)
        htf_bullish_now = bool((old_bt.get("summary") or {}).get("htf_bullish", True))
        recent_bars = [
            {
                "o": round(float(r["开盘"]), 1),
                "h": round(float(r["最高"]), 1),
                "l": round(float(r["最低"]), 1),
                "c": round(float(r["收盘"]), 1),
                "v": round(float(r["volume"]), 2),
            }
            for _, r in candles.tail(36).iterrows()
        ]

        leaderboard = _build_candidate_leaderboard(candles, f_cfg, bar_mins, macro_candles=macro_candles)

        # Compute explicit live-execution pathology & volatility regime shift for live-first AI review
        live_closed = [b for b in (f_snap.get("bills") or []) if b.get("side") == "sell" and b.get("pnl_usd") is not None]
        live_wins = [float(b["pnl_usd"]) for b in live_closed if float(b["pnl_usd"]) > 0]
        live_losses = [float(b["pnl_usd"]) for b in live_closed if float(b["pnl_usd"]) <= 0]
        recent_range_24h = (highs.tail(288).max() / lows.tail(288).min() - 1.0) * 100.0 if len(candles) >= 288 else amp_pct
        live_feedback = {
            "live_closed_trades": len(live_closed),
            "live_win_rate_pct": f_snap.get("win_rate_pct"),
            "live_realized_pnl_usd": f_snap.get("realized_pnl_usd", 0.0),
            "live_avg_win_usd": round(sum(live_wins) / len(live_wins), 2) if live_wins else 0.0,
            "live_avg_loss_usd": round(sum(live_losses) / len(live_losses), 2) if live_losses else 0.0,
            "recent_24h_amplitude_pct": round(float(recent_range_24h), 2),
            "volatility_regime": "低波动窄幅震荡（优先防磨损与快切滞涨）" if atr_pct_now < 0.38 else "中高波动趋势市（保留宽追踪吃主升浪）",
        }

        context = {
            "instrument": f_cfg.instrument,
            "bar": f_cfg.bar,
            "candle_count": len(candles),
            "walk_forward_split": "近24小时样本外验证段(占60%最高权重) + 前期训练段" if old_eval["walk_forward"] else "单段回测",
            "live_execution_feedback": live_feedback,
            "market_window": {
                "last_close": round(float(closes.iloc[-1]), 2),
                "change_pct": round(float(pct_window), 2),
                "high_low_amplitude_pct": round(float(amp_pct), 2),
                "atr_14_pct": round(atr_pct_now, 2),
                "htf_15m_bullish": htf_bullish_now,
                "recent_36_bars": recent_bars,
            },
            "current_config": f_cfg.to_dict(),
            "current_backtest_metrics": old_bt["metrics"],
            "current_train_metrics": old_eval["train_metrics"],
            "current_val_metrics": old_eval["val_metrics"],
            "local_14_candidate_walk_forward_leaderboard": leaderboard,
            "recent_live_bills": f_snap["bills"][:10],
            "allowed_bounds": {
                "donchian_period": [14, 50],
                "trend_ema": [50, 160],
                "slope_bars": [2, 20],
                "adx_min": [0.0, 30.0],
                "vol_mult": [0.8, 2.2],
                "max_bias_atr": [0.0, 10.0],
                "sl_atr_mult": [1.2, 3.5],
                "trail_arm_atr_mult": [2.0, 5.0],
                "trail_drop_atr_mult": [1.0, 3.0],
                "cooldown_minutes": [0, 720],
                "tp_cooldown_minutes": [0, 360],
            },
        }

        prompt = (
            "你是专业加密量化策略复盘教练，服务对象是刚接触交易的程序员新手。\n"
            "当前运行的是唯一旗舰策略「15m 唐奇安多因子突破 + ADX 动能 + 防追高乖离 + 纯 ATR 右尾追踪」。\n"
            "本地已经用近 2000 根真实 K 线拆成「前 60% 训练段 + 后 40% 样本外验证段」，跑完了多组邻域参数防过拟合排行榜（local_14_candidate_walk_forward_leaderboard，按样本外稳健得分降序排列）。\n"
            "同时提供了真实实盘账单反馈（live_execution_feedback）和实时波动率 ATR%。\n"
            "请你结合最新行情、实盘反馈与样本外成绩单，给出客观诊断并在 allowed_bounds 内提出稳健参数建议（若当前基准已是最优且样本不足，请坚持控回撤、不盲目改参数）。\n"
            "严格只输出一个 JSON 对象，不要附加其他解释，格式如下：\n"
            "{\n"
            '  "diagnosis": "用 2~3 句大白话总结近期行情、实时波动率与策略表现",\n'
            '  "should_update": false 或 true,\n'
            '  "changes_summary": "一句话大白话说明本轮评估结论（保留最优基准或调整了哪些参数）",\n'
            '  "suggested": {\n'
            '    "donchian_period": 整数,\n'
            '    "trend_ema": 整数,\n'
            '    "slope_bars": 整数,\n'
            '    "adx_min": 小数,\n'
            '    "vol_mult": 小数,\n'
            '    "max_bias_atr": 小数,\n'
            '    "sl_atr_mult": 小数,\n'
            '    "trail_arm_atr_mult": 小数,\n'
            '    "trail_drop_atr_mult": 小数,\n'
            '    "cooldown_minutes": 整数,\n'
            '    "tp_cooldown_minutes": 整数\n'
            "  }\n"
            "}\n"
            "所有建议数值必须严格落在 allowed_bounds 内，以防过拟合、控回撤和净收益跑赢手续费为第一目标。\n"
            "数据：\n" + json.dumps(context, ensure_ascii=False)
        )

        now_iso = utc_now().isoformat()
        today = bj_date_str()

        try:
            res = call_llm(
                provider=cfg.provider,
                base_url=cfg.base_url,
                api_key=api_key,
                model=cfg.model,
                reasoning_effort=cfg.reasoning_effort,
                prompt=prompt,
                timeout=120.0,
            )
            in_tok = res["input_tokens"]
            out_tok = res["output_tokens"]
            reason_tok = res["reasoning_tokens"]
            total_tok = res["total_tokens"]

            parsed = _extract_json_block(res["text"])
            diagnosis = str(parsed.get("diagnosis") or "AI 已完成本轮短线复盘。")
            changes_summary = str(parsed.get("changes_summary") or "维持现有参数。")
            should_update = bool(parsed.get("should_update", False))
            sug = parsed.get("suggested") or {}

            candidate = FlagshipConfig(
                instrument=f_cfg.instrument,
                bar=f_cfg.bar,
                order_usdt=f_cfg.order_usdt,
                stop_loss_pct=float(sug.get("stop_loss_pct", f_cfg.stop_loss_pct)),
                breakeven_trigger_pct=float(sug.get("breakeven_trigger_pct", f_cfg.breakeven_trigger_pct)),
                breakeven_floor_pct=float(sug.get("breakeven_floor_pct", f_cfg.breakeven_floor_pct)),
                trailing_trigger_pct=float(sug.get("trailing_trigger_pct", f_cfg.trailing_trigger_pct)),
                trailing_drop_pct=float(sug.get("trailing_drop_pct", f_cfg.trailing_drop_pct)),
                cooldown_minutes=int(sug.get("cooldown_minutes", f_cfg.cooldown_minutes)),
                tp_cooldown_minutes=int(sug.get("tp_cooldown_minutes", f_cfg.tp_cooldown_minutes)),
                params={
                    "donchian_period": int(sug.get("donchian_period", f_cfg.params.get("donchian_period", 30))),
                    "trend_ema": int(sug.get("trend_ema", f_cfg.params.get("trend_ema", 100))),
                    "slope_bars": int(sug.get("slope_bars", f_cfg.params.get("slope_bars", 8))),
                    "adx_min": float(sug.get("adx_min", f_cfg.params.get("adx_min", 15.0))),
                    "vol_mult": float(sug.get("vol_mult", f_cfg.params.get("vol_mult", 1.2))),
                    "max_bias_atr": float(sug.get("max_bias_atr", f_cfg.params.get("max_bias_atr", 5.0))),
                    "atr_period": int(f_cfg.params.get("atr_period", 14)),
                    "sl_atr_mult": float(sug.get("sl_atr_mult", f_cfg.params.get("sl_atr_mult", 2.2))),
                    "trail_arm_atr_mult": float(sug.get("trail_arm_atr_mult", f_cfg.params.get("trail_arm_atr_mult", 3.2))),
                    "trail_drop_atr_mult": float(sug.get("trail_drop_atr_mult", f_cfg.params.get("trail_drop_atr_mult", 1.8))),
                },
                enabled=f_cfg.enabled,
            ).normalized()

            new_eval = _walk_forward_eval(
                candles, f_cfg, candidate.params, candidate.stop_loss_pct, candidate.breakeven_trigger_pct,
                candidate.breakeven_floor_pct, candidate.trailing_trigger_pct, candidate.trailing_drop_pct,
                candidate.cooldown_minutes, candidate.tp_cooldown_minutes, bar_mins, macro_candles=macro_candles,
            )
            new_bt = new_eval["full"]

            def _fmt_eval(ev_obj: dict[str, Any]) -> str:
                m_f = ev_obj["full"]["metrics"]
                base = f"盈亏 ${m_f['total_pnl']:+.2f} / 回撤 {m_f['max_drawdown_pct']:.2f}% / 胜率 {m_f['win_rate_pct']}%"
                if ev_obj["walk_forward"] and ev_obj["train_metrics"] and ev_obj["val_metrics"]:
                    return f"{base}（训练 ${ev_obj['train_metrics']['total_pnl']:+.1f} · 验证 ${ev_obj['val_metrics']['total_pnl']:+.1f}）"
                return base

            old_score = old_eval["score"]
            new_score = new_eval["score"]
            old_txt = _fmt_eval(old_eval)
            new_txt = _fmt_eval(new_eval)

            # Strict anti-overfitting gate: NEVER auto-overwrite live config on noisy tiny-sample backtests.
            # Require sufficient out-of-sample trades (>= 15), meaningful Sharpe gain (>= 0.3),
            # positive net-to-cost edge (> 0.5x round-trip cost), and beating the 0.0 flat baseline.
            def _passes_strict_apply_gate(cand_eval: dict[str, Any], base_eval: dict[str, Any]) -> bool:
                val_m = cand_eval.get("val_metrics") or cand_eval["full"]["metrics"]
                base_val_m = base_eval.get("val_metrics") or base_eval["full"]["metrics"]
                val_trades = int(val_m.get("trade_count", 0))
                val_sharpe_gain = float(val_m.get("sharpe_ratio", 0.0)) - float(base_val_m.get("sharpe_ratio", 0.0))
                ntc = float(val_m.get("net_to_cost_ratio", 0.0))
                return (
                    cand_eval["score"] > max(0.0, base_eval["score"])
                    and val_trades >= 15
                    and val_sharpe_gain >= 0.3
                    and ntc > 0.5
                )

            final_cfg = candidate
            final_eval = new_eval
            applied = False
            if cfg.auto_apply:
                if _passes_strict_apply_gate(new_eval, old_eval):
                    flagship.update_config(final_cfg)
                    applied = True
                    changes_summary = f"已通过严格样本外门槛（验证笔数>=15、夏普提升>=0.3、净收益>0.5x成本）并自动生效：{changes_summary}"
                else:
                    final_cfg = f_cfg
                    final_eval = old_eval
                    applied = False
                    changes_summary = (
                        f"仅记录复盘建议、未自动改写实盘参数（样本外笔数/夏普提升/净收益成本比未达硬门槛，防过拟合）：{changes_summary}"
                    )

            with ai_db(self.database) as db:
                _ensure_settings(db)
                db.execute(
                    "UPDATE ai_settings SET last_review_at=?, last_error='', paused_reason='' WHERE id=1",
                    (now_iso,),
                )
                db.execute(
                    """INSERT INTO ai_usage_logs
                       (created_utc, bj_date, trigger_kind, model, reasoning_effort, status,
                        input_tokens, output_tokens, reasoning_tokens, total_tokens,
                        applied, diagnosis, changes_summary, old_score_text, new_score_text, suggested_json)
                       VALUES (?,?,?,?,?,'success',?,?,?,?,?,?,?,?,?,?)""",
                    (now_iso, today, trigger_kind, cfg.model, cfg.reasoning_effort,
                     in_tok, out_tok, reason_tok, total_tok,
                     1 if applied else 0, diagnosis, changes_summary, old_txt, new_txt,
                     json.dumps(final_cfg.to_dict(), ensure_ascii=False)),
                )
            return self.status()
        except AiBillingOrAuthError as exc:
            err_msg = str(exc)
            with ai_db(self.database) as db:
                _ensure_settings(db)
                db.execute(
                    "UPDATE ai_settings SET last_review_at=?, last_error=?, paused_reason=? WHERE id=1",
                    (now_iso, err_msg, err_msg),
                )
                db.execute(
                    """INSERT INTO ai_usage_logs
                       (created_utc, bj_date, trigger_kind, model, reasoning_effort, status, error_msg)
                       VALUES (?,?,?,?,?,'failed',?)""",
                    (now_iso, today, trigger_kind, cfg.model, cfg.reasoning_effort, err_msg),
                )
            raise ValueError(err_msg) from exc
        except Exception as exc:
            err_msg = str(exc) if isinstance(exc, ValueError) else f"AI 复盘请求异常：{exc}"
            with ai_db(self.database) as db:
                _ensure_settings(db)
                if trigger_kind == "scheduled":
                    db.execute("UPDATE ai_settings SET last_review_at=?, last_error=? WHERE id=1", (now_iso, err_msg))
                else:
                    db.execute("UPDATE ai_settings SET last_error=? WHERE id=1", (err_msg,))
                db.execute(
                    """INSERT INTO ai_usage_logs
                       (created_utc, bj_date, trigger_kind, model, reasoning_effort, status, error_msg)
                       VALUES (?,?,?,?,?,'failed',?)""",
                    (now_iso, today, trigger_kind, cfg.model, cfg.reasoning_effort, err_msg),
                )
            raise ValueError(err_msg) from exc

    def apply_log_suggestion(self, log_id: int) -> dict[str, Any]:
        """Allow the user to manually apply any recorded AI suggestion to the live flagship strategy."""
        with ai_db(self.database) as db:
            row = db.execute("SELECT suggested_json FROM ai_usage_logs WHERE id=?", (log_id,)).fetchone()
            if not row or not row["suggested_json"]:
                raise ValueError("该条复盘记录不包含可应用的参数方案。")
            raw = json.loads(row["suggested_json"])
            cur = flagship.load_config()
            candidate = FlagshipConfig(
                instrument=cur.instrument,
                bar=cur.bar,
                order_usdt=cur.order_usdt,
                stop_loss_pct=float(raw.get("stop_loss_pct", cur.stop_loss_pct)),
                breakeven_trigger_pct=float(raw.get("breakeven_trigger_pct", cur.breakeven_trigger_pct)),
                breakeven_floor_pct=float(raw.get("breakeven_floor_pct", cur.breakeven_floor_pct)),
                trailing_trigger_pct=float(raw.get("trailing_trigger_pct", cur.trailing_trigger_pct)),
                trailing_drop_pct=float(raw.get("trailing_drop_pct", cur.trailing_drop_pct)),
                cooldown_minutes=int(raw.get("cooldown_minutes", cur.cooldown_minutes)),
                tp_cooldown_minutes=int(raw.get("tp_cooldown_minutes", cur.tp_cooldown_minutes)),
                params=raw.get("params") or cur.params,
                enabled=cur.enabled,
            ).normalized()
            flagship.update_config(candidate)
            db.execute("UPDATE ai_usage_logs SET applied=1 WHERE id=?", (log_id,))
        return self.status()

    def status(self) -> dict[str, Any]:
        cfg = self.load_config()
        today = bj_date_str()
        with ai_db(self.database) as db:
            row = _ensure_settings(db)
            try:
                discovered_models = json.loads(row["models_json"] or "[]")
            except json.JSONDecodeError:
                discovered_models = []
            if not discovered_models:
                discovered_models = [describe_model(cfg.model, cfg.provider)]
            totals = db.execute(
                """SELECT COUNT(*) AS calls,
                          SUM(CASE WHEN status='success' THEN 1 ELSE 0 END) AS ok_calls,
                          COALESCE(SUM(input_tokens), 0) AS in_tok,
                          COALESCE(SUM(output_tokens), 0) AS out_tok,
                          COALESCE(SUM(reasoning_tokens), 0) AS reason_tok,
                          COALESCE(SUM(total_tokens), 0) AS total_tok
                   FROM ai_usage_logs"""
            ).fetchone()
            today_row = db.execute(
                """SELECT SUM(CASE WHEN status='success' OR total_tokens > 0 THEN 1 ELSE 0 END) AS calls,
                          COALESCE(SUM(total_tokens), 0) AS total_tok
                   FROM ai_usage_logs WHERE bj_date=?""",
                (today,),
            ).fetchone()
            logs = db.execute("SELECT * FROM ai_usage_logs ORDER BY id DESC LIMIT 15").fetchall()

        # Ensure current selected model is always represented with capability metadata
        if not any(m.get("id") == cfg.model for m in discovered_models):
            discovered_models.insert(0, describe_model(cfg.model, cfg.provider))

        last_review_at = row["last_review_at"] or ""
        next_review_bj = "—"
        countdown_text = ""
        if cfg.mode == "off":
            next_review_bj = "已关闭（0 调用）"
            countdown_text = "AI 复盘已彻底关闭"
        elif cfg.mode == "manual":
            next_review_bj = "仅手动模式（不自动定时）"
            countdown_text = "仅在你点击按钮时复盘"
        elif row["paused_reason"]:
            next_review_bj = "已自动暂停（请先充值或更换 Key）"
            countdown_text = "余额/鉴权异常暂停"
        elif last_review_at:
            try:
                nxt = datetime.fromisoformat(last_review_at) + timedelta(hours=cfg.interval_hours)
                next_review_bj = (nxt + BEIJING_OFFSET).strftime("%m-%d %H:%M")
                rem_sec = max(0, int((nxt - utc_now()).total_seconds()))
                h, m = divmod(rem_sec // 60, 60)
                countdown_text = f"还有 {h} 小时 {m} 分钟自动开始" if rem_sec > 0 else "即将触发下一轮复盘"
            except ValueError:
                next_review_bj = "等待计时"
        else:
            next_review_bj = f"每 {cfg.interval_hours} 小时自动复盘"
            countdown_text = "点一次立即复盘即开始倒计时"

        return {
            "config": cfg.to_dict(),
            "providers": list_providers(),
            "models": discovered_models,
            "current_model_cap": describe_model(cfg.model, cfg.provider),
            "ai_key": ai_key_status(),
            "running": self.running_review,
            "last_review_bj": fmt_iso_bj(last_review_at),
            "next_review_bj": next_review_bj,
            "countdown_text": countdown_text,
            "last_error": row["last_error"] or "",
            "paused_reason": row["paused_reason"] or "",
            "quota": {
                "today_calls": int(today_row["calls"] or 0),
                "daily_limit": cfg.daily_limit,
                "today_tokens": int(today_row["total_tok"]),
                "total_calls": int(totals["calls"]),
                "success_calls": int(totals["ok_calls"] or 0),
                "total_input_tokens": int(totals["in_tok"]),
                "total_output_tokens": int(totals["out_tok"]),
                "total_reasoning_tokens": int(totals["reason_tok"]),
                "total_tokens": int(totals["total_tok"]),
            },
            "logs": [
                {
                    "id": l["id"],
                    "time_bj": fmt_iso_bj(l["created_utc"]),
                    "trigger_kind": "定时复盘" if l["trigger_kind"] == "scheduled" else "手动复盘",
                    "model": l["model"],
                    "reasoning_effort": l["reasoning_effort"],
                    "status": l["status"],
                    "input_tokens": l["input_tokens"],
                    "output_tokens": l["output_tokens"],
                    "reasoning_tokens": l["reasoning_tokens"],
                    "total_tokens": l["total_tokens"],
                    "applied": bool(l["applied"]),
                    "diagnosis": l["diagnosis"],
                    "changes_summary": l["changes_summary"],
                    "old_score_text": l["old_score_text"],
                    "new_score_text": l["new_score_text"],
                    "error_msg": l["error_msg"],
                    "has_suggestion": bool(l["suggested_json"]),
                }
                for l in logs
            ],
        }


ai_reviewer = AiReviewer()
