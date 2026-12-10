"""Single flagship short-term auto-trading engine with 3-tier exit & stop-loss cooldown."""

from __future__ import annotations

from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_DOWN
import json
from pathlib import Path
import sqlite3
from threading import Event, Lock, Thread
from typing import Any
from uuid import uuid4

import ccxt

from config_store import load_site_and_credentials
from okx_reader import (
    BARS, INSTRUMENTS, OrderProblem, OrderUncertain, closed_candles, demo_client,
    order_permission, order_receipt, problem,
)
from strategies import evaluate_strategy, normalize_params


CHECK_SECONDS = 10
FEE_BUFFER = Decimal("2")
TERMINAL = {"filled", "canceled", "mmp_canceled"}
DATABASE = Path(__file__).resolve().parent / ".runtime" / "demo-strategy.sqlite3"
FLAGSHIP_ACCOUNT = "flagship_v1"
BEIJING_OFFSET = timedelta(hours=8)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def bj_now_str() -> str:
    return (utc_now() + BEIJING_OFFSET).strftime("%H:%M:%S")


def fmt_iso_bj(iso_str: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return (dt + BEIJING_OFFSET).strftime("%m-%d %H:%M:%S")
    except Exception:
        return iso_str[:16]


@dataclass
class FlagshipConfig:
    instrument: str = "BTC-USDT"
    bar: str = "15m"
    order_usdt: float = 1000.0
    stop_loss_pct: float = 2.0
    breakeven_trigger_pct: float = 0.0
    breakeven_floor_pct: float = 0.0
    trailing_trigger_pct: float = 3.2
    trailing_drop_pct: float = 1.8
    cooldown_minutes: int = 90
    tp_cooldown_minutes: int = 0
    params: dict[str, Any] = field(default_factory=lambda: {
        "donchian_period": 30,
        "trend_ema": 100,
        "slope_bars": 8,
        "adx_min": 15.0,
        "vol_mult": 1.2,
        "max_bias_atr": 5.0,
        "atr_period": 14,
        "sl_atr_mult": 2.2,
        "trail_arm_atr_mult": 3.2,
        "trail_drop_atr_mult": 1.8,
    })
    enabled: bool = True

    def normalized(self) -> "FlagshipConfig":
        if self.instrument not in INSTRUMENTS:
            raise OrderProblem("不支持的现货交易对。")
        if self.bar not in BARS:
            raise OrderProblem("不支持的 K 线周期。")
        self.params = normalize_params("flagship_short", self.params)
        self.order_usdt = max(10.0, round(float(self.order_usdt), 2))
        self.stop_loss_pct = max(0.3, min(20.0, round(float(self.stop_loss_pct), 2)))
        self.breakeven_trigger_pct = max(0.0, min(15.0, round(float(self.breakeven_trigger_pct), 2)))
        if self.breakeven_trigger_pct <= 0.0:
            self.breakeven_floor_pct = 0.0
        else:
            self.breakeven_floor_pct = max(0.0, min(self.breakeven_trigger_pct - 0.1, round(float(self.breakeven_floor_pct), 2)))
        self.trailing_trigger_pct = max(max(0.5, self.breakeven_trigger_pct), min(25.0, round(float(self.trailing_trigger_pct), 2)))
        self.trailing_drop_pct = max(0.15, min(10.0, round(float(self.trailing_drop_pct), 2)))
        self.cooldown_minutes = max(0, min(2880, int(self.cooldown_minutes)))
        self.tp_cooldown_minutes = max(0, min(1440, int(self.tp_cooldown_minutes)))
        return self

    def to_dict(self) -> dict[str, Any]:
        return {
            "instrument": self.instrument,
            "bar": self.bar,
            "bar_label": BARS.get(self.bar, {}).get("label", self.bar),
            "order_usdt": self.order_usdt,
            "stop_loss_pct": self.stop_loss_pct,
            "breakeven_trigger_pct": self.breakeven_trigger_pct,
            "breakeven_floor_pct": self.breakeven_floor_pct,
            "trailing_trigger_pct": self.trailing_trigger_pct,
            "trailing_drop_pct": self.trailing_drop_pct,
            "cooldown_minutes": self.cooldown_minutes,
            "tp_cooldown_minutes": self.tp_cooldown_minutes,
            "params": self.params,
            "enabled": self.enabled,
        }


def asset_balance(client, currency: str, field_name: str) -> Decimal:
    rows = client.private_get_account_balance({"ccy": currency})["data"]
    if not rows:
        raise OrderProblem("OKX 没有返回模拟账户余额。")
    asset = next((item for item in rows[0]["details"] if item["ccy"] == currency), {})
    return Decimal(asset.get(field_name) or "0")


def trading_sizes(client, instrument: str) -> tuple[Decimal, Decimal]:
    products = client.private_get_account_instruments({"instType": "SPOT", "instId": instrument})["data"]
    product = next((p for p in products if p["instId"] == instrument and p["state"] == "live"), None)
    if not product:
        raise OrderProblem(f"当前 OKX 模拟账户不可交易 {instrument}。")
    minimum = Decimal(product["minSz"])
    lot = Decimal(product["lotSz"])
    if minimum <= 0 or lot <= 0:
        raise OrderProblem(f"无法核对 {instrument} 的下单数量规则。")
    return minimum, lot


@contextmanager
def journal(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS flagship_state(
            id INTEGER PRIMARY KEY CHECK (id = 1),
            config_json TEXT NOT NULL,
            peak_price REAL NOT NULL DEFAULT 0,
            cooldown_until TEXT NOT NULL DEFAULT '',
            last_buy_candle TEXT NOT NULL DEFAULT '',
            entry_atr_abs REAL NOT NULL DEFAULT 0
        )""")
        state_cols = {col["name"] for col in db.execute("PRAGMA table_info(flagship_state)")}
        if "entry_atr_abs" not in state_cols:
            db.execute("ALTER TABLE flagship_state ADD COLUMN entry_atr_abs REAL NOT NULL DEFAULT 0")
        db.execute("""CREATE TABLE IF NOT EXISTS orders(
            account TEXT NOT NULL, candle TEXT NOT NULL, side TEXT NOT NULL,
            client_id TEXT PRIMARY KEY, requested TEXT NOT NULL, status TEXT NOT NULL,
            created TEXT NOT NULL, order_id TEXT NOT NULL DEFAULT '',
            filled TEXT NOT NULL DEFAULT '0', delta_btc TEXT NOT NULL DEFAULT '0',
            avg_price TEXT NOT NULL DEFAULT '', delta_usdt TEXT,
            UNIQUE(account, candle)
        )""")
        cols = {col["name"] for col in db.execute("PRAGMA table_info(orders)")}
        for col_name, col_def in (
            ("delta_usdt", "TEXT"),
            ("instrument", "TEXT NOT NULL DEFAULT 'BTC-USDT'"),
            ("strategy_id", "TEXT NOT NULL DEFAULT 'flagship_short'"),
            ("reason", "TEXT NOT NULL DEFAULT ''"),
            ("bot_id", "TEXT NOT NULL DEFAULT ''"),
        ):
            if col_name not in cols:
                db.execute(f"ALTER TABLE orders ADD COLUMN {col_name} {col_def}")
        yield db


def _ensure_state_row(db) -> sqlite3.Row:
    row = db.execute("SELECT * FROM flagship_state WHERE id=1").fetchone()
    if row is None:
        cfg = FlagshipConfig().normalized()
        db.execute(
            "INSERT INTO flagship_state (id, config_json, peak_price, cooldown_until, last_buy_candle) VALUES (1, ?, 0, '', '')",
            (json.dumps(cfg.to_dict(), ensure_ascii=False),),
        )
        row = db.execute("SELECT * FROM flagship_state WHERE id=1").fetchone()
    return row


def _open_order(db):
    return db.execute(
        "SELECT * FROM orders WHERE account=? AND status IN ('待确认','已受理','live','partially_filled')",
        (FLAGSHIP_ACCOUNT,),
    ).fetchone()


def compute_ledger(db, instrument: str) -> dict[str, Any]:
    """Compute exact position, cost basis, realized PnL, win rate, and clean bill rows for flagship."""
    rows = db.execute(
        """SELECT side, delta_btc, delta_usdt, avg_price, filled, status, reason, created, order_id, client_id, instrument
           FROM orders WHERE account=? AND instrument=? ORDER BY created ASC""",
        (FLAGSHIP_ACCOUNT, instrument),
    ).fetchall()

    qty = Decimal("0")
    cost_basis = Decimal("0")
    realized_pnl = Decimal("0")
    buy_count = 0
    sell_count = 0
    closed_trades = 0
    win_trades = 0
    entry_time_utc: str = ""
    bills: list[dict[str, Any]] = []

    for row in rows:
        filled = Decimal(row["filled"] or "0")
        avg_px = float(row["avg_price"] or 0)
        delta_base = Decimal(row["delta_btc"] or "0")
        delta_usdt = Decimal(row["delta_usdt"] or "0")
        trade_pnl: float | None = None
        trade_pnl_pct: float | None = None
        usdt_amount = abs(float(delta_usdt))

        if filled > 0:
            if row["side"] == "buy":
                if qty <= 0:
                    entry_time_utc = row["created"] or ""
                buy_count += 1
                bought = max(delta_base, Decimal("0"))
                spent = max(-delta_usdt, Decimal("0"))
                qty += bought
                cost_basis += spent
                usdt_amount = float(spent)
            else:
                sell_count += 1
                sold = min(qty, abs(delta_base))
                proceeds = max(delta_usdt, Decimal("0"))
                usdt_amount = float(proceeds)
                if qty > 0 and sold > 0:
                    avg_cost = cost_basis / qty
                    sold_cost = avg_cost * sold
                    pnl_d = proceeds - sold_cost
                    realized_pnl += pnl_d
                    closed_trades += 1
                    if pnl_d > 0:
                        win_trades += 1
                    trade_pnl = round(float(pnl_d), 2)
                    trade_pnl_pct = round(float(pnl_d / sold_cost * 100), 2) if sold_cost > 0 else 0.0
                    qty -= sold
                    cost_basis = max(Decimal("0"), cost_basis - sold_cost)
                if qty <= Decimal("0.00000001") or cost_basis < Decimal("1.0"):
                    qty = Decimal("0")
                    cost_basis = Decimal("0")
                    entry_time_utc = ""

        bills.append({
            "time_bj": fmt_iso_bj(row["created"]),
            "side": row["side"],
            "side_text": "买入" if row["side"] == "buy" else "卖出",
            "status": row["status"],
            "qty": round(float(filled), 6),
            "price_usd": round(avg_px, 2),
            "amount_usd": round(usdt_amount, 2),
            "pnl_usd": trade_pnl,
            "pnl_pct": trade_pnl_pct,
            "reason": row["reason"] or ("自动买入" if row["side"] == "buy" else "自动卖出"),
            "order_id": row["order_id"],
            "client_id": row["client_id"],
        })

    avg_entry = (cost_basis / qty) if qty > 0 else None
    win_rate = round(win_trades / closed_trades * 100.0, 1) if closed_trades > 0 else None
    return {
        "qty": qty,
        "cost_basis": cost_basis,
        "avg_entry": avg_entry,
        "realized_pnl": realized_pnl,
        "buy_count": buy_count,
        "sell_count": sell_count,
        "closed_trades": closed_trades,
        "win_rate_pct": win_rate,
        "entry_time_utc": entry_time_utc,
        "bills": list(reversed(bills))[:40],
    }


def evaluate_exit_decision(
    cfg: FlagshipConfig,
    entry_price: float,
    live_price: float,
    peak_price: float,
    trend_break: bool,
    trend_reason: str = "",
    hold_minutes: float = 0.0,
    time_stop_minutes: int = 0,
    entry_atr_abs: float = 0.0,
) -> tuple[bool, bool, str]:
    """Pure function for exit check: ATR Right-Tail SL/Trailing (primary) or fixed-% fallback."""
    if entry_price <= 0 or live_price <= 0:
        return False, False, ""
    effective_peak = max(peak_price, live_price, entry_price)
    gain_pct = (live_price - entry_price) / entry_price * 100.0
    peak_gain_pct = (effective_peak - entry_price) / entry_price * 100.0
    drop_from_peak_pct = (effective_peak - live_price) / effective_peak * 100.0

    sl_atr_mult = float((cfg.params or {}).get("sl_atr_mult", 0.0))
    tr_arm_mult = float((cfg.params or {}).get("trail_arm_atr_mult", 0.0))
    tr_drop_mult = float((cfg.params or {}).get("trail_drop_atr_mult", 0.0))

    # Primary mode: Pure ATR Right-Tail Exit (no tight breakeven choking)
    if entry_atr_abs > 0 and sl_atr_mult > 0:
        sl_price = entry_price - sl_atr_mult * entry_atr_abs
        tr_arm_price = entry_price + tr_arm_mult * entry_atr_abs
        tr_stop_price = effective_peak - tr_drop_mult * entry_atr_abs
        if live_price <= sl_price:
            return True, True, (
                f"跌破 {sl_atr_mult:.1f}×ATR 硬止损线（${sl_price:,.2f}，当前 {gain_pct:.2f}%），"
                f"止损离场并进入 {cfg.cooldown_minutes} 分钟冷静期"
            )
        if tr_arm_mult > 0 and tr_drop_mult > 0 and effective_peak >= tr_arm_price and live_price <= tr_stop_price:
            return True, False, (
                f"ATR 右尾追踪止盈落袋（最高曾赚 +{peak_gain_pct:.2f}%，从高点回撤 {tr_drop_mult:.1f}×ATR 触及 ${tr_stop_price:,.2f}）"
            )
        return False, False, ""

    # Fallback fixed-% mode (for legacy configs / unit tests)
    # Tier 1: Hard Stop-Loss
    if cfg.stop_loss_pct > 0 and gain_pct <= -cfg.stop_loss_pct:
        return True, True, f"跌破止损线（{gain_pct:.2f}%），立刻割肉并进入 {cfg.cooldown_minutes} 分钟冷静期"
    # Tier 2: Trailing Take-Profit
    if cfg.trailing_trigger_pct > 0 and peak_gain_pct >= cfg.trailing_trigger_pct and drop_from_peak_pct >= cfg.trailing_drop_pct:
        return True, False, f"移动追踪止盈落袋（最高曾赚 +{peak_gain_pct:.2f}%，回撤 {drop_from_peak_pct:.2f}% 锁利）"
    # Tier 3: Breakeven Shield (only when explicitly enabled > 0)
    if cfg.breakeven_trigger_pct > 0 and peak_gain_pct >= cfg.breakeven_trigger_pct and gain_pct <= cfg.breakeven_floor_pct:
        return True, False, f"触发保本锁利（曾赚 +{peak_gain_pct:.2f}%，守住 +{cfg.breakeven_floor_pct:.2f}% 绝不变亏）"
    # Tier 4: Stall Time-Stop (only when explicitly enabled > 0)
    if time_stop_minutes > 0 and hold_minutes >= time_stop_minutes and peak_gain_pct < 0.5 and gain_pct < 0.0:
        return True, True, f"持仓满 {int(hold_minutes)} 分钟滞涨未启动（最高仅 +{peak_gain_pct:.2f}%，当前 {gain_pct:.2f}%），时间止损提前小亏撤退"
    # Tier 5: Trend Break
    if trend_break:
        return True, False, trend_reason or "价格跌破生命线，趋势转弱离场"
    return False, False, ""


class FlagshipEngine:
    def __init__(self, database: Path = DATABASE):
        self.database = database
        self.lock = Lock()
        self.stop_event = Event()
        self.thread: Thread | None = None
        self.runtime: dict[str, Any] = {
            "status_text": "等待启动检查…",
            "summary": None,
            "last_close": None,
            "checked_bj": None,
            "candle": None,
        }

    def load_config(self) -> FlagshipConfig:
        defaults = FlagshipConfig()
        with journal(self.database) as db:
            row = _ensure_state_row(db)
            raw = json.loads(row["config_json"])
        return FlagshipConfig(
            instrument=raw.get("instrument", defaults.instrument),
            bar=raw.get("bar", defaults.bar),
            order_usdt=float(raw.get("order_usdt", defaults.order_usdt)),
            stop_loss_pct=float(raw.get("stop_loss_pct", defaults.stop_loss_pct)),
            breakeven_trigger_pct=float(raw.get("breakeven_trigger_pct", defaults.breakeven_trigger_pct)),
            breakeven_floor_pct=float(raw.get("breakeven_floor_pct", defaults.breakeven_floor_pct)),
            trailing_trigger_pct=float(raw.get("trailing_trigger_pct", defaults.trailing_trigger_pct)),
            trailing_drop_pct=float(raw.get("trailing_drop_pct", defaults.trailing_drop_pct)),
            cooldown_minutes=int(raw.get("cooldown_minutes", defaults.cooldown_minutes)),
            tp_cooldown_minutes=int(raw.get("tp_cooldown_minutes", defaults.tp_cooldown_minutes)),
            params=raw.get("params") or {},
            enabled=bool(raw.get("enabled", defaults.enabled)),
        ).normalized()

    def save_config(self, cfg: FlagshipConfig) -> FlagshipConfig:
        cfg.normalized()
        with journal(self.database) as db:
            _ensure_state_row(db)
            db.execute("UPDATE flagship_state SET config_json=? WHERE id=1", (json.dumps(cfg.to_dict(), ensure_ascii=False),))
        return cfg

    def auto_resume(self) -> None:
        cfg = self.load_config()
        _, creds = load_site_and_credentials()
        if cfg.enabled and creds is not None:
            self._start_thread()

    def start(self) -> dict[str, Any]:
        site, creds = load_site_and_credentials()
        if creds is None:
            raise OrderProblem("请先连接 OKX 模拟盘凭证。")
        with closing(demo_client(site, creds)) as client:
            order_permission(client)
        cfg = self.load_config()
        cfg.enabled = True
        self.save_config(cfg)
        self._start_thread()
        return self.snapshot()

    def stop(self) -> dict[str, Any]:
        cfg = self.load_config()
        cfg.enabled = False
        self.save_config(cfg)
        with self.lock:
            self.stop_event.set()
            self.runtime["status_text"] = "自动交易已暂停（随时可重新开启）。"
        return self.snapshot()

    def update_config(self, new_cfg: FlagshipConfig) -> dict[str, Any]:
        old = self.load_config()
        new_cfg.enabled = old.enabled
        self.save_config(new_cfg)
        with self.lock:
            self.runtime["status_text"] = "新参数已保存并生效，下一轮检查（10 秒内）按新参数运行。"
        return self.snapshot()

    def manual_close_now(self) -> dict[str, Any]:
        site, creds = load_site_and_credentials()
        if creds is None:
            raise OrderProblem("尚未连接 OKX 模拟盘凭证。")
        cfg = self.load_config()
        with journal(self.database) as db:
            ledger = compute_ledger(db, cfg.instrument)
            qty = ledger["qty"]
        if qty <= 0:
            raise OrderProblem("当前策略是空仓，没有需要卖出的持仓。")
        self._submit_order(
            site=site,
            credentials=creds,
            cfg=cfg,
            side="sell",
            candle_key=f"manual:{utc_now().strftime('%Y%m%dT%H%M%S')}",
            owned=qty,
            reason="你点击了「立刻全部卖出」手动落袋/止损",
            is_stop_loss=False,
        )
        return self.snapshot()

    def reset_ledger(self) -> dict[str, Any]:
        """Archive historical strategy orders so cards and bills track only the latest strategy version."""
        cfg = self.load_config()
        with journal(self.database) as db:
            ledger = compute_ledger(db, cfg.instrument)
            if ledger["qty"] > 0:
                raise OrderProblem("当前策略仍有持仓，请先平仓后再重置账本统计。")
            archive_tag = f"{FLAGSHIP_ACCOUNT}_archive_{utc_now().strftime('%Y%m%dT%H%M%S')}"
            db.execute("UPDATE orders SET account=? WHERE account=?", (archive_tag, FLAGSHIP_ACCOUNT))
            db.execute("UPDATE flagship_state SET peak_price=0, cooldown_until='', last_buy_candle='' WHERE id=1")
        with self.lock:
            self.runtime["status_text"] = "已归档历史版本账单，现从 0 开始纯粹记录最新策略实盘战绩。"
        return self.snapshot()

    def _start_thread(self) -> None:
        with self.lock:
            if self.thread is not None and self.thread.is_alive():
                return
            self.stop_event.clear()
            self.runtime["status_text"] = "自动交易已启动，正在等待清晰买点（绝不盲目追高）…"
            self.thread = Thread(target=self._loop, daemon=True, name="okx-flagship-engine")
            self.thread.start()

    def _update_runtime(self, **fields) -> None:
        with self.lock:
            self.runtime.update(fields)

    def _loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self._step()
            except (ccxt.BaseError, ValueError, ArithmeticError, TypeError, KeyError) as exc:
                self._update_runtime(status_text=problem(exc))
            except sqlite3.Error:
                self._update_runtime(status_text="本地账本暂忙，10 秒后重试。")
            self._update_runtime(checked_bj=bj_now_str())
            self.stop_event.wait(CHECK_SECONDS)
        self._update_runtime(status_text="自动交易已暂停。")

    def _step(self) -> None:
        site, creds = load_site_and_credentials()
        if creds is None:
            self._update_runtime(status_text="尚未连接 OKX 模拟盘，请先在右上角填入凭证。")
            return
        cfg = self.load_config()

        with journal(self.database) as db:
            pending = _open_order(db)
        if pending:
            self._reconcile(site, creds, pending)
            return

        candles = closed_candles(site, cfg.instrument, bar=cfg.bar, limit=260)
        if len(candles) < 120:
            self._update_runtime(status_text="历史 K 线样本不足，等待交易所补充数据。")
            return

        ev = evaluate_strategy(candles, "flagship_short", cfg.params, bar=cfg.bar)
        last_ts = candles.index[-1]
        candle_key = f"{cfg.bar}:{last_ts.strftime('%Y-%m-%dT%H:%MZ')}"
        last_close = float(candles["收盘"].iloc[-1])
        latest_event = ev["events"][-1]
        latest_reason = ev["event_reasons"][-1]
        latest_atr_abs = float(ev["atr_abs"][-1]) if ev.get("atr_abs") else 0.0
        summary = ev["summary"]

        self._update_runtime(candle=candle_key, last_close=last_close, summary=summary)

        with journal(self.database) as db:
            state_row = _ensure_state_row(db)
            peak_price = float(state_row["peak_price"] or 0.0)
            entry_atr_abs = float(state_row["entry_atr_abs"] or 0.0)
            cooldown_str = state_row["cooldown_until"] or ""
            last_buy_candle = state_row["last_buy_candle"] or ""
            ledger = compute_ledger(db, cfg.instrument)

        owned = ledger["qty"]
        entry_price = float(ledger["avg_entry"]) if ledger["avg_entry"] is not None else 0.0

        # Live tick price for real-time ATR SL / trailing exit
        live_price = last_close
        try:
            with closing(demo_client(site)) as pub_client:
                tk = pub_client.public_get_market_ticker({"instId": cfg.instrument})["data"]
                if tk and tk[0].get("last"):
                    live_price = float(tk[0]["last"])
        except Exception:
            pass

        # --- CASE 1: HOLDING POSITION ---
        if owned > 0 and entry_price > 0:
            if entry_atr_abs <= 0 and latest_atr_abs > 0:
                entry_atr_abs = latest_atr_abs
                with journal(self.database) as db:
                    db.execute("UPDATE flagship_state SET entry_atr_abs=? WHERE id=1", (entry_atr_abs,))
            if live_price > peak_price:
                peak_price = live_price
                with journal(self.database) as db:
                    db.execute("UPDATE flagship_state SET peak_price=? WHERE id=1", (peak_price,))

            hold_minutes = 0.0
            entry_iso = ledger.get("entry_time_utc") or ""
            if entry_iso:
                try:
                    entry_dt = datetime.fromisoformat(entry_iso.replace("Z", "+00:00"))
                    if entry_dt.tzinfo is None:
                        entry_dt = entry_dt.replace(tzinfo=timezone.utc)
                    hold_minutes = max(0.0, (utc_now() - entry_dt).total_seconds() / 60.0)
                except ValueError:
                    pass

            should_sell, is_sl, sell_reason = evaluate_exit_decision(
                cfg=cfg,
                entry_price=entry_price,
                live_price=live_price,
                peak_price=peak_price,
                trend_break=(latest_event == -1),
                trend_reason=latest_reason,
                hold_minutes=hold_minutes,
                time_stop_minutes=0,
                entry_atr_abs=entry_atr_abs,
            )
            if should_sell:
                exit_key = f"{candle_key}:exit:{utc_now().strftime('%H%M%S')}"
                is_tp = (not is_sl) and ("追踪止盈" in sell_reason or "保本" in sell_reason)
                is_loss_exit = is_sl or (not is_tp and live_price <= entry_price * 1.002)
                self._submit_order(
                    site=site,
                    credentials=creds,
                    cfg=cfg,
                    side="sell",
                    candle_key=exit_key,
                    owned=owned,
                    reason=sell_reason,
                    is_stop_loss=is_loss_exit,
                    is_take_profit=is_tp,
                )
                return

            gain_pct = (live_price - entry_price) / entry_price * 100.0
            eff_peak = max(peak_price, live_price)
            peak_gain_pct = (eff_peak - entry_price) / entry_price * 100.0
            sl_m = float(cfg.params.get("sl_atr_mult", 1.5))
            arm_m = float(cfg.params.get("trail_arm_atr_mult", 2.5))
            drop_m = float(cfg.params.get("trail_drop_atr_mult", 1.5))
            if entry_atr_abs > 0 and sl_m > 0:
                sl_px = entry_price - sl_m * entry_atr_abs
                arm_px = entry_price + arm_m * entry_atr_abs
                tr_px = eff_peak - drop_m * entry_atr_abs
                if eff_peak >= arm_px:
                    self._update_runtime(
                        status_text=f"ATR 右尾追踪已启动！最高 +{peak_gain_pct:.2f}%，当前动态止盈线 ${tr_px:,.2f}（回撤 {drop_m:.1f}×ATR 锁利）。"
                    )
                else:
                    self._update_runtime(
                        status_text=f"波段持仓中（当前 {gain_pct:+.2f}%）。硬止损 ${sl_px:,.2f}（{sl_m:.1f}×ATR），涨过 ${arm_px:,.2f}（+{arm_m:.1f}×ATR）启动右尾追踪。"
                    )
            else:
                self._update_runtime(
                    status_text=f"持仓观察中（当前 {gain_pct:+.2f}%）。跌破 -{cfg.stop_loss_pct:.1f}% 止损。"
                )
            return

        # --- CASE 2: FLAT (NO POSITION) ---
        if peak_price > 0 or entry_atr_abs > 0:
            with journal(self.database) as db:
                db.execute("UPDATE flagship_state SET peak_price=0, entry_atr_abs=0 WHERE id=1")

        # Check stop-loss / take-profit cooldown
        if cooldown_str:
            cd_kind, cd_iso = ("sl", cooldown_str)
            if "|" in cooldown_str:
                cd_kind, cd_iso = cooldown_str.split("|", 1)
            try:
                cd_dt = datetime.fromisoformat(cd_iso)
                remaining = (cd_dt - utc_now()).total_seconds()
                if remaining > 0:
                    mins = int((remaining + 59) // 60)
                    if cd_kind == "tp":
                        self._update_runtime(
                            status_text=f"刚止盈落袋，休整冷静期还剩 {mins} 分钟（防止高位立刻接回筹码）。"
                        )
                    else:
                        self._update_runtime(
                            status_text=f"刚触发过止损，冷静期还剩 {mins} 分钟（期间禁止买入，防止假突破连续扫损）。"
                        )
                    return
            except ValueError:
                pass

        # Strictly event-driven entry: only buy when THIS newly closed candle emitted event == 1
        if latest_event == 1 and candle_key != last_buy_candle:
            self._submit_order(
                site=site,
                credentials=creds,
                cfg=cfg,
                side="buy",
                candle_key=candle_key,
                owned=Decimal("0"),
                reason=latest_reason or f"{cfg.bar} 五因子放量突破，顺势短线做多",
                is_stop_loss=False,
                entry_atr_abs=latest_atr_abs,
            )
            return

        self._update_runtime(status_text=summary["headline"])

    def _submit_order(
        self,
        site: str,
        credentials,
        cfg: FlagshipConfig,
        side: str,
        candle_key: str,
        owned: Decimal,
        reason: str,
        is_stop_loss: bool,
        is_take_profit: bool = False,
        entry_atr_abs: float = 0.0,
    ) -> None:
        base_ccy, quote_ccy = cfg.instrument.split("-")
        with closing(demo_client(site, credentials)) as client:
            order_permission(client)
            minimum, lot = trading_sizes(client, cfg.instrument)
            if side == "buy":
                budget = Decimal(str(cfg.order_usdt))
                avail_quote = asset_balance(client, quote_ccy, "availBal")
                if avail_quote < budget + FEE_BUFFER:
                    raise OrderProblem(f"模拟盘可用 {quote_ccy} 不足 {budget + FEE_BUFFER:f}。")
                amount = budget
            else:
                avail_base = asset_balance(client, base_ccy, "availBal")
                sellable = min(owned, avail_base)
                amount = (sellable / lot).to_integral_value(rounding=ROUND_DOWN) * lot
                if amount < minimum:
                    dust_id = "DUST" + uuid4().hex[:28]
                    dust_candle = f"dust:{utc_now().strftime('%Y%m%dT%H%M%S.%f')}"
                    with journal(self.database) as db:
                        if owned > 0:
                            db.execute(
                                """INSERT OR IGNORE INTO orders
                                   (account,candle,side,client_id,requested,status,created,order_id,filled,delta_btc,avg_price,delta_usdt,instrument,strategy_id,reason,bot_id)
                                   VALUES (?,?,?,?,?,'filled',?,'',?,?, '0','0',?,?,?,?)""",
                                (FLAGSHIP_ACCOUNT, dust_candle, "sell", dust_id, str(owned), utc_now().isoformat(),
                                 str(owned), str(-owned), cfg.instrument, "flagship_short",
                                 "剩余零头低于最小下单量，自动核销清仓", FLAGSHIP_ACCOUNT),
                            )
                        db.execute("UPDATE flagship_state SET peak_price=0 WHERE id=1")
                    self._update_runtime(status_text="剩余零头低于最小下单量，已核销账本并视为清仓。")
                    return

            client_id = "FLG" + uuid4().hex[:29]
            with journal(self.database) as db:
                db.execute("BEGIN IMMEDIATE")
                if _open_order(db):
                    return
                reserved = db.execute(
                    """INSERT OR IGNORE INTO orders
                       (account,candle,side,client_id,requested,status,created,instrument,strategy_id,reason,bot_id)
                       VALUES (?,?,?,?,?,'待确认',?,?,?,?,?)""",
                    (FLAGSHIP_ACCOUNT, candle_key, side, client_id, str(amount), utc_now().isoformat(),
                     cfg.instrument, "flagship_short", reason, FLAGSHIP_ACCOUNT),
                ).rowcount
            if not reserved:
                return

            params = {
                "instId": cfg.instrument,
                "tdMode": "cash",
                "ordType": "market",
                "side": side,
                "sz": format(amount, "f"),
                "clOrdId": client_id,
                "tgtCcy": "quote_ccy" if side == "buy" else "base_ccy",
            }
            try:
                order_id = order_receipt(client.private_post_trade_order, params)
            except OrderUncertain:
                self._update_runtime(status_text="下单结果待确认，10 秒后自动查单核对。")
                return
            except (ccxt.BaseError, OrderProblem):
                with journal(self.database) as db:
                    db.execute("UPDATE orders SET status='已拒绝' WHERE client_id=?", (client_id,))
                raise

            with journal(self.database) as db:
                db.execute("UPDATE orders SET status='已受理',order_id=? WHERE client_id=?", (order_id, client_id))
                if side == "buy":
                    db.execute(
                        "UPDATE flagship_state SET last_buy_candle=?, peak_price=0, entry_atr_abs=? WHERE id=1",
                        (candle_key, float(entry_atr_abs)),
                    )
                else:
                    if is_stop_loss and cfg.cooldown_minutes > 0:
                        cd_until = f"sl|{(utc_now() + timedelta(minutes=cfg.cooldown_minutes)).isoformat()}"
                    elif is_take_profit and cfg.tp_cooldown_minutes > 0:
                        cd_until = f"tp|{(utc_now() + timedelta(minutes=cfg.tp_cooldown_minutes)).isoformat()}"
                    else:
                        cd_until = ""
                    db.execute("UPDATE flagship_state SET peak_price=0, entry_atr_abs=0, cooldown_until=? WHERE id=1", (cd_until,))
                pending = _open_order(db)

        self._reconcile(site, credentials, pending)

    def _reconcile(self, site: str, credentials, pending) -> None:
        if pending is None:
            return
        inst = pending["instrument"] or "BTC-USDT"
        base_ccy, quote_ccy = inst.split("-")
        with closing(demo_client(site, credentials)) as client:
            try:
                rows = client.private_get_trade_order({"instId": inst, "clOrdId": pending["client_id"]})["data"]
            except ccxt.OrderNotFound:
                rows = []
        if not rows:
            self._update_runtime(status_text="等待 OKX 返回成交回执…")
            return
        order = rows[0]
        status = order["state"]
        filled = Decimal(order.get("accFillSz") or "0")
        avg_price = Decimal(order.get("avgPx") or "0")
        fee = Decimal(order.get("fee") or "0")
        fee_currency = order.get("feeCcy")
        delta = filled if pending["side"] == "buy" else -filled
        delta_usdt = -delta * avg_price
        if filled and fee_currency == base_ccy:
            delta += fee
        if filled and fee_currency == quote_ccy:
            delta_usdt += fee
        with journal(self.database) as db:
            db.execute(
                """UPDATE orders SET status=?, order_id=?, filled=?, delta_btc=?, avg_price=?, delta_usdt=?
                   WHERE client_id=?""",
                (status, order["ordId"], str(filled), str(delta), order.get("avgPx", ""),
                 str(delta_usdt), pending["client_id"]),
            )
            if pending["side"] == "buy" and avg_price > 0:
                db.execute("UPDATE flagship_state SET peak_price=? WHERE id=1 AND peak_price < ?", (float(avg_price), float(avg_price)))

        action_cn = "买入" if pending["side"] == "buy" else "卖出"
        if status in TERMINAL:
            self._update_runtime(status_text=f"刚刚自动{action_cn}成交：{filled:f} {base_ccy}，成交均价 ${float(avg_price):,.2f}。")

    def snapshot(self, live_price: float | None = None) -> dict[str, Any]:
        cfg = self.load_config()
        with self.lock:
            alive = self.thread is not None and self.thread.is_alive()
            rt = dict(self.runtime)

        with journal(self.database) as db:
            state_row = _ensure_state_row(db)
            peak_price = float(state_row["peak_price"] or 0.0)
            entry_atr_abs = float(state_row["entry_atr_abs"] or 0.0)
            cooldown_str = state_row["cooldown_until"] or ""
            ledger = compute_ledger(db, cfg.instrument)

        cooldown_remaining_min = 0
        cooldown_kind = ""
        if cooldown_str:
            raw_kind, raw_iso = ("sl", cooldown_str)
            if "|" in cooldown_str:
                raw_kind, raw_iso = cooldown_str.split("|", 1)
            try:
                rem = (datetime.fromisoformat(raw_iso) - utc_now()).total_seconds()
                if rem > 0:
                    cooldown_remaining_min = int((rem + 59) // 60)
                    cooldown_kind = raw_kind
            except ValueError:
                pass

        qty = float(ledger["qty"])
        cost_basis = float(ledger["cost_basis"])
        entry_price = float(ledger["avg_entry"]) if ledger["avg_entry"] is not None else None
        realized_pnl = float(ledger["realized_pnl"])

        mark_price = live_price or rt.get("last_close") or entry_price
        pos_value = (qty * mark_price) if (qty > 0 and mark_price) else 0.0
        unrealized_pnl = (pos_value - cost_basis) if (qty > 0 and cost_basis > 0) else 0.0
        unrealized_pct = (unrealized_pnl / cost_basis * 100.0) if (qty > 0 and cost_basis > 0) else 0.0
        total_pnl = realized_pnl + unrealized_pnl
        denom = max(cost_basis, float(cfg.order_usdt))
        total_pnl_pct = (total_pnl / denom * 100.0) if ((ledger["buy_count"] + ledger["sell_count"]) > 0 and denom > 0) else 0.0

        # Protection levels when holding (ATR right-tail primary, fixed-% fallback)
        protection = None
        if qty > 0 and entry_price:
            eff_peak = max(peak_price, mark_price or entry_price, entry_price)
            peak_gain_pct = (eff_peak - entry_price) / entry_price * 100.0
            sl_m = float(cfg.params.get("sl_atr_mult", 1.5))
            arm_m = float(cfg.params.get("trail_arm_atr_mult", 2.5))
            drop_m = float(cfg.params.get("trail_drop_atr_mult", 1.5))
            if entry_atr_abs > 0 and sl_m > 0:
                stop_price = entry_price - sl_m * entry_atr_abs
                trailing_trigger_price = entry_price + arm_m * entry_atr_abs
                trailing_stop_price = eff_peak - drop_m * entry_atr_abs
                breakeven_trigger_price = trailing_trigger_price
                stage = "normal"
                active_exit_price = stop_price
                active_exit_label = f"ATR 硬止损 ({sl_m:.1f}×ATR)"
                if eff_peak >= trailing_trigger_price:
                    stage = "trailing"
                    active_exit_price = trailing_stop_price
                    active_exit_label = f"ATR 右尾追踪线（回撤 {drop_m:.1f}×ATR）"
            else:
                stop_price = entry_price * (1.0 - cfg.stop_loss_pct / 100.0)
                breakeven_trigger_price = entry_price * (1.0 + cfg.breakeven_trigger_pct / 100.0)
                breakeven_floor_price = entry_price * (1.0 + cfg.breakeven_floor_pct / 100.0)
                trailing_trigger_price = entry_price * (1.0 + cfg.trailing_trigger_pct / 100.0)
                trailing_stop_price = eff_peak * (1.0 - cfg.trailing_drop_pct / 100.0)

                stage = "normal"
                active_exit_price = stop_price
                active_exit_label = f"硬止损 (-{cfg.stop_loss_pct}%)"
                if peak_gain_pct >= cfg.trailing_trigger_pct:
                    stage = "trailing"
                    active_exit_price = trailing_stop_price
                    active_exit_label = f"追踪止盈线（最高回撤 {cfg.trailing_drop_pct}%）"
                elif cfg.breakeven_trigger_pct > 0 and peak_gain_pct >= cfg.breakeven_trigger_pct:
                    stage = "breakeven"
                    active_exit_price = breakeven_floor_price
                    active_exit_label = f"保本锁利线 (+{cfg.breakeven_floor_pct}%)"

            protection = {
                "stage": stage,
                "entry_price": round(entry_price, 2),
                "peak_price": round(eff_peak, 2),
                "peak_gain_pct": round(peak_gain_pct, 2),
                "stop_price": round(stop_price, 2),
                "breakeven_trigger_price": round(breakeven_trigger_price, 2),
                "trailing_trigger_price": round(trailing_trigger_price, 2),
                "active_exit_price": round(active_exit_price, 2),
                "active_exit_label": active_exit_label,
            }

        return {
            "active": alive,
            "config": cfg.to_dict(),
            "status_text": rt["status_text"],
            "checked_bj": rt["checked_bj"],
            "summary": rt["summary"],
            "cooldown_remaining_min": cooldown_remaining_min,
            "cooldown_kind": cooldown_kind,
            "holding": qty > 0,
            "position_qty": round(qty, 6),
            "cost_basis_usd": round(cost_basis, 2),
            "entry_price": round(entry_price, 2) if entry_price else None,
            "mark_price": round(mark_price, 2) if mark_price else None,
            "position_value_usd": round(pos_value, 2),
            "unrealized_pnl_usd": round(unrealized_pnl, 2),
            "unrealized_pnl_pct": round(unrealized_pct, 2),
            "realized_pnl_usd": round(realized_pnl, 2),
            "total_pnl_usd": round(total_pnl, 2),
            "total_pnl_pct": round(total_pnl_pct, 2),
            "buy_count": ledger["buy_count"],
            "sell_count": ledger["sell_count"],
            "closed_trades": ledger["closed_trades"],
            "win_rate_pct": ledger["win_rate_pct"],
            "protection": protection,
            "bills": ledger["bills"],
        }


flagship = FlagshipEngine()
