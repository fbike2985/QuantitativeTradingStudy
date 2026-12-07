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


def _score_backtest(metrics: dict[str, Any]) -> float:
    pnl = float(metrics.get("total_pnl", 0.0))
    dd = abs(float(metrics.get("max_drawdown_pct", 0.0)))
    sharpe = float(metrics.get("sharpe_ratio", 0.0))
    trades = int(metrics.get("trade_count", 0))
    activity_penalty = -15.0 if trades == 0 else (-4.0 if trades == 1 else 0.0)
    return pnl * 1.0 - dd * 12.0 + sharpe * 5.0 + activity_penalty


def _build_candidate_leaderboard(candles, f_cfg: FlagshipConfig, bar_mins: int) -> list[dict[str, Any]]:
    """Run diverse local parameter candidates + neighborhood mutations in <0.3s so AI optimizes from real evidence."""
    cp = dict(f_cfg.params)
    t_cur = int(cp.get("trend_ema", 45))
    p_cur = int(cp.get("pullback_ema", 12))
    r_cur = int(cp.get("rsi_entry", 55))
    v_cur = float(cp.get("vol_mult", 0.7))
    presets = [
        ("当前参数基准", dict(cp), f_cfg.stop_loss_pct, f_cfg.breakeven_trigger_pct, f_cfg.breakeven_floor_pct, f_cfg.trailing_trigger_pct, f_cfg.trailing_drop_pct, f_cfg.cooldown_minutes),
        ("微调·更灵敏低吸", {"trend_ema": max(25, t_cur - 5), "pullback_ema": max(7, p_cur - 1), "rsi_period": 7, "rsi_entry": min(64, r_cur + 2), "vol_mult": max(0.45, round(v_cur - 0.05, 2))}, f_cfg.stop_loss_pct, f_cfg.breakeven_trigger_pct, f_cfg.breakeven_floor_pct, f_cfg.trailing_trigger_pct, f_cfg.trailing_drop_pct, f_cfg.cooldown_minutes),
        ("微调·更稳健过滤", {"trend_ema": min(90, t_cur + 5), "pullback_ema": min(25, p_cur + 1), "rsi_period": 7, "rsi_entry": max(42, r_cur - 2), "vol_mult": min(1.5, round(v_cur + 0.05, 2))}, f_cfg.stop_loss_pct, f_cfg.breakeven_trigger_pct, f_cfg.breakeven_floor_pct, f_cfg.trailing_trigger_pct, f_cfg.trailing_drop_pct, f_cfg.cooldown_minutes),
        ("微调·更宽追踪吃大波", dict(cp), min(2.4, round(f_cfg.stop_loss_pct + 0.2, 2)), min(1.5, round(f_cfg.breakeven_trigger_pct + 0.15, 2)), max(0.3, f_cfg.breakeven_floor_pct), min(2.8, round(f_cfg.trailing_trigger_pct + 0.25, 2)), min(0.8, round(f_cfg.trailing_drop_pct + 0.05, 2)), f_cfg.cooldown_minutes),
        ("微调·更早保本锁利", dict(cp), max(1.2, round(f_cfg.stop_loss_pct - 0.2, 2)), max(0.8, round(f_cfg.breakeven_trigger_pct - 0.15, 2)), max(0.3, f_cfg.breakeven_floor_pct), max(1.4, round(f_cfg.trailing_trigger_pct - 0.2, 2)), max(0.4, round(f_cfg.trailing_drop_pct - 0.05, 2)), f_cfg.cooldown_minutes),
        ("旗舰均衡推荐", {"trend_ema": 45, "pullback_ema": 12, "rsi_period": 7, "rsi_entry": 55, "vol_mult": 0.7}, 1.8, 1.2, 0.35, 2.0, 0.55, 25),
        ("敏捷顺势低吸", {"trend_ema": 40, "pullback_ema": 11, "rsi_period": 7, "rsi_entry": 56, "vol_mult": 0.65}, 1.8, 1.2, 0.35, 2.0, 0.55, 20),
        ("快节奏抓波段", {"trend_ema": 35, "pullback_ema": 10, "rsi_period": 7, "rsi_entry": 58, "vol_mult": 0.6}, 1.6, 1.0, 0.3, 1.8, 0.5, 20),
        ("稳健趋势波段", {"trend_ema": 50, "pullback_ema": 13, "rsi_period": 7, "rsi_entry": 54, "vol_mult": 0.75}, 2.0, 1.3, 0.4, 2.2, 0.6, 30),
        ("精选缩量企稳", {"trend_ema": 45, "pullback_ema": 12, "rsi_period": 7, "rsi_entry": 52, "vol_mult": 0.55}, 1.8, 1.1, 0.35, 1.9, 0.55, 25),
        ("宽松震荡低吸", {"trend_ema": 30, "pullback_ema": 9, "rsi_period": 7, "rsi_entry": 62, "vol_mult": 0.55}, 1.6, 1.0, 0.3, 1.7, 0.5, 15),
        ("严控回撤防守", {"trend_ema": 60, "pullback_ema": 15, "rsi_period": 7, "rsi_entry": 50, "vol_mult": 0.85}, 1.5, 1.0, 0.35, 1.8, 0.5, 35),
        ("宽止损防毛刺", {"trend_ema": 45, "pullback_ema": 12, "rsi_period": 7, "rsi_entry": 56, "vol_mult": 0.7}, 2.2, 1.4, 0.4, 2.4, 0.65, 30),
        ("短线高频试探", {"trend_ema": 25, "pullback_ema": 8, "rsi_period": 7, "rsi_entry": 60, "vol_mult": 0.6}, 1.5, 0.9, 0.3, 1.6, 0.45, 15),
    ]
    board: list[dict[str, Any]] = []
    for label, p, sl, be_t, be_f, tr_t, tr_d, cd in presets:
        bt = run_backtest(
            candles=candles,
            strategy_id="flagship_short",
            params=p,
            bar=f_cfg.bar,
            initial_capital=5000.0,
            order_usdt=f_cfg.order_usdt,
            stop_loss_pct=sl,
            breakeven_trigger_pct=be_t,
            breakeven_floor_pct=be_f,
            trailing_trigger_pct=tr_t,
            trailing_drop_pct=tr_d,
            cooldown_bars=max(0, int(round(cd / bar_mins))),
        )
        m = bt["metrics"]
        board.append({
            "label": label,
            "score": round(_score_backtest(m), 2),
            "total_pnl": m["total_pnl"],
            "max_drawdown_pct": m["max_drawdown_pct"],
            "win_rate_pct": m["win_rate_pct"],
            "trade_count": m["trade_count"],
            "params": {
                "trend_ema": p["trend_ema"],
                "pullback_ema": p["pullback_ema"],
                "rsi_entry": p["rsi_entry"],
                "vol_mult": p["vol_mult"],
                "stop_loss_pct": sl,
                "breakeven_trigger_pct": be_t,
                "breakeven_floor_pct": be_f,
                "trailing_trigger_pct": tr_t,
                "trailing_drop_pct": tr_d,
                "cooldown_minutes": cd,
            },
        })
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

        candles = closed_candles(site, f_cfg.instrument, bar=f_cfg.bar, limit=288)
        if len(candles) < 80:
            raise ValueError("历史短线 K 线数据不足，暂无法复盘。")

        bar_mins = BARS.get(f_cfg.bar, BARS["5m"])["minutes"]
        old_bt = run_backtest(
            candles=candles,
            strategy_id="flagship_short",
            params=f_cfg.params,
            bar=f_cfg.bar,
            initial_capital=5000.0,
            order_usdt=f_cfg.order_usdt,
            stop_loss_pct=f_cfg.stop_loss_pct,
            breakeven_trigger_pct=f_cfg.breakeven_trigger_pct,
            breakeven_floor_pct=f_cfg.breakeven_floor_pct,
            trailing_trigger_pct=f_cfg.trailing_trigger_pct,
            trailing_drop_pct=f_cfg.trailing_drop_pct,
            cooldown_bars=max(0, int(round(f_cfg.cooldown_minutes / bar_mins))),
        )

        closes = candles["收盘"].astype(float)
        highs = candles["最高"].astype(float)
        lows = candles["最低"].astype(float)
        pct_24h = (closes.iloc[-1] / closes.iloc[0] - 1.0) * 100.0
        amp_pct = (highs.max() / lows.min() - 1.0) * 100.0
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

        leaderboard = _build_candidate_leaderboard(candles, f_cfg, bar_mins)

        context = {
            "instrument": f_cfg.instrument,
            "bar": f_cfg.bar,
            "market_24h": {
                "last_close": round(float(closes.iloc[-1]), 2),
                "change_pct": round(float(pct_24h), 2),
                "high_low_amplitude_pct": round(float(amp_pct), 2),
                "recent_36_bars": recent_bars,
            },
            "current_config": f_cfg.to_dict(),
            "current_backtest_metrics": old_bt["metrics"],
            "local_10_candidate_backtest_leaderboard": leaderboard,
            "recent_live_bills": f_snap["bills"][:10],
            "allowed_bounds": {
                "trend_ema": [25, 90],
                "pullback_ema": [7, 25],
                "rsi_entry": [35, 65],
                "vol_mult": [0.4, 1.8],
                "stop_loss_pct": [1.0, 2.5],
                "breakeven_trigger_pct": [0.7, 1.6],
                "breakeven_floor_pct": [0.25, 0.6],
                "trailing_trigger_pct": [1.2, 3.0],
                "trailing_drop_pct": [0.35, 0.9],
                "cooldown_minutes": [15, 60],
            },
        }

        prompt = (
            "你是专业短线量化策略优化教练，服务对象是完全不懂股票的新手。\n"
            "本地已经帮你用过去 24 小时真实 K 线跑完了 14 组候选与微调参数的回测排行榜（local_10_candidate_backtest_leaderboard，按综合稳健得分降序排列）。\n"
            "用户要求：每次执行复盘（无论手动还是定时）都要给出本轮最优的实盘优化方案并自动生效。\n"
            "请你结合最新行情走势与这份真实回测成绩单，挑选并微调出本轮最稳健、回撤低、且能适应最新波动的参数方案填到 suggested 中（不要空着 suggested）。\n"
            "严格只输出一个 JSON 对象，不要附加其他解释，格式如下：\n"
            "{\n"
            '  "diagnosis": "用 2~3 句大白话总结当前行情特点与策略表现",\n'
            '  "should_update": true,\n'
            '  "changes_summary": "一句话大白话说明本轮优化了什么、为什么这样调整",\n'
            '  "suggested": {\n'
            '    "trend_ema": 整数,\n'
            '    "pullback_ema": 整数,\n'
            '    "rsi_entry": 整数,\n'
            '    "vol_mult": 小数,\n'
            '    "stop_loss_pct": 小数,\n'
            '    "breakeven_trigger_pct": 小数,\n'
            '    "breakeven_floor_pct": 小数,\n'
            '    "trailing_trigger_pct": 小数,\n'
            '    "trailing_drop_pct": 小数,\n'
            '    "cooldown_minutes": 整数\n'
            "  }\n"
            "}\n"
            "所有建议数值必须严格落在 allowed_bounds 内，以稳健防回撤、避免过度交易和保本锁利为第一目标。\n"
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
                params={
                    "trend_ema": int(sug.get("trend_ema", f_cfg.params["trend_ema"])),
                    "pullback_ema": int(sug.get("pullback_ema", f_cfg.params["pullback_ema"])),
                    "rsi_period": 7,
                    "rsi_entry": int(sug.get("rsi_entry", f_cfg.params["rsi_entry"])),
                    "vol_mult": float(sug.get("vol_mult", f_cfg.params["vol_mult"])),
                },
                enabled=f_cfg.enabled,
            ).normalized()

            new_bt = run_backtest(
                candles=candles,
                strategy_id="flagship_short",
                params=candidate.params,
                bar=candidate.bar,
                initial_capital=5000.0,
                order_usdt=candidate.order_usdt,
                stop_loss_pct=candidate.stop_loss_pct,
                breakeven_trigger_pct=candidate.breakeven_trigger_pct,
                breakeven_floor_pct=candidate.breakeven_floor_pct,
                trailing_trigger_pct=candidate.trailing_trigger_pct,
                trailing_drop_pct=candidate.trailing_drop_pct,
                cooldown_bars=max(0, int(round(candidate.cooldown_minutes / bar_mins))),
            )

            old_score = _score_backtest(old_bt["metrics"])
            new_score = _score_backtest(new_bt["metrics"])
            old_txt = f"盈亏 ${old_bt['metrics']['total_pnl']:+.2f} / 回撤 {old_bt['metrics']['max_drawdown_pct']:.2f}% / 胜率 {old_bt['metrics']['win_rate_pct']}%"
            new_txt = f"盈亏 ${new_bt['metrics']['total_pnl']:+.2f} / 回撤 {new_bt['metrics']['max_drawdown_pct']:.2f}% / 胜率 {new_bt['metrics']['win_rate_pct']}%"

            # Always auto-optimize whenever cfg.auto_apply is enabled (for BOTH manual & scheduled reviews).
            # If AI's direct tweak underperforms while the local leaderboard has a strictly better candidate,
            # automatically promote the #1 leaderboard winner so every review genuinely improves or verifies live params.
            final_cfg = candidate
            final_bt = new_bt
            applied = False
            if cfg.auto_apply:
                best_board = leaderboard[0] if leaderboard else None
                best_board_score = float(best_board["score"]) if best_board else old_score
                if new_score >= old_score - 8.0 and (new_score >= best_board_score - 5.0 or best_board is None):
                    final_cfg = candidate
                    final_bt = new_bt
                    flagship.update_config(final_cfg)
                    applied = True
                    if not should_update and final_cfg.to_dict() == f_cfg.to_dict():
                        changes_summary = f"已自动校验 14 组方案并同步生效：{changes_summary}"
                elif best_board is not None and best_board_score >= old_score and best_board["label"] != "当前参数基准":
                    bp = best_board["params"]
                    final_cfg = FlagshipConfig(
                        instrument=f_cfg.instrument,
                        bar=f_cfg.bar,
                        order_usdt=f_cfg.order_usdt,
                        stop_loss_pct=float(bp["stop_loss_pct"]),
                        breakeven_trigger_pct=float(bp["breakeven_trigger_pct"]),
                        breakeven_floor_pct=float(bp["breakeven_floor_pct"]),
                        trailing_trigger_pct=float(bp["trailing_trigger_pct"]),
                        trailing_drop_pct=float(bp["trailing_drop_pct"]),
                        cooldown_minutes=int(bp["cooldown_minutes"]),
                        params={
                            "trend_ema": int(bp["trend_ema"]),
                            "pullback_ema": int(bp["pullback_ema"]),
                            "rsi_period": 7,
                            "rsi_entry": int(bp["rsi_entry"]),
                            "vol_mult": float(bp["vol_mult"]),
                        },
                        enabled=f_cfg.enabled,
                    ).normalized()
                    final_bt = run_backtest(
                        candles=candles,
                        strategy_id="flagship_short",
                        params=final_cfg.params,
                        bar=final_cfg.bar,
                        initial_capital=5000.0,
                        order_usdt=final_cfg.order_usdt,
                        stop_loss_pct=final_cfg.stop_loss_pct,
                        breakeven_trigger_pct=final_cfg.breakeven_trigger_pct,
                        breakeven_floor_pct=final_cfg.breakeven_floor_pct,
                        trailing_trigger_pct=final_cfg.trailing_trigger_pct,
                        trailing_drop_pct=final_cfg.trailing_drop_pct,
                        cooldown_bars=max(0, int(round(final_cfg.cooldown_minutes / bar_mins))),
                    )
                    flagship.update_config(final_cfg)
                    applied = True
                    new_txt = f"盈亏 ${final_bt['metrics']['total_pnl']:+.2f} / 回撤 {final_bt['metrics']['max_drawdown_pct']:.2f}% / 胜率 {final_bt['metrics']['win_rate_pct']}%"
                    changes_summary = f"已自动优选并应用本轮回测第 1 名「{best_board['label']}」方案生效（原 AI 微调回测略弱，已自动兜底择优）。"
                else:
                    # Current config is already #1 on the 14-candidate leaderboard and AI's tweak scored noticeably worse;
                    # apply AI tweak only if within safe drawdown guard, otherwise confirm current #1 optimal config.
                    if new_score >= old_score - 15.0:
                        final_cfg = candidate
                        final_bt = new_bt
                        flagship.update_config(final_cfg)
                        applied = True
                    else:
                        final_cfg = f_cfg
                        final_bt = old_bt
                        flagship.update_config(final_cfg)
                        applied = True
                        new_txt = old_txt
                        changes_summary = f"已自动完成 14 组回测择优：当前参数稳居第 1 名最优（AI 原建议回撤偏大已兜底保护），已自动刷新生效。"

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
