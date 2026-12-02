"""A single OKX Demo BTC-USDT strategy with a local order journal."""

from contextlib import closing, contextmanager
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN
from hashlib import sha256
from pathlib import Path
import sqlite3
from threading import Event, Lock, Thread
from uuid import uuid4

import ccxt

from okx_reader import (
    OrderProblem, OrderUncertain, closed_candles, demo_client, order_permission,
    latest_closed_hour, order_receipt, problem,
)


INSTRUMENT = "BTC-USDT"
REFERENCE_CNY_PER_USD = Decimal("6.6683")
STARTING_CASH = Decimal("150")
BUY_BUDGET = Decimal("45")
CASH_RESERVE = Decimal("100")
FEE_BUFFER = Decimal("1")
CHECK_SECONDS = 30
TERMINAL = {"filled", "canceled", "mmp_canceled"}
DATABASE = Path(__file__).resolve().parent / ".runtime" / "demo-strategy.sqlite3"


def utc_now():
    return datetime.now(timezone.utc)


def asset_balance(client, currency, field):
    rows = client.private_get_account_balance({"ccy": currency})["data"]
    if not rows:
        raise OrderProblem("OKX 没有返回模拟账户余额。")
    asset = next((item for item in rows[0]["details"] if item["ccy"] == currency), {})
    return Decimal(asset.get(field) or "0")


def trading_sizes(client):
    products = client.private_get_account_instruments({"instType": "SPOT", "instId": INSTRUMENT})["data"]
    product = next((p for p in products if p["instId"] == INSTRUMENT and p["state"] == "live"), None)
    if not product:
        raise OrderProblem("当前 OKX Demo 账户不可交易 BTC-USDT。")
    minimum = Decimal(product["minSz"])
    lot = Decimal(product["lotSz"])
    if minimum <= 0 or lot <= 0:
        raise OrderProblem("无法核对 BTC-USDT 的下单数量规则。")
    return minimum, lot


@contextmanager
def journal(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=5)) as db, db:
        db.row_factory = sqlite3.Row
        db.execute("""CREATE TABLE IF NOT EXISTS accounts(
            account TEXT PRIMARY KEY, protected_btc TEXT NOT NULL
        )""")
        db.execute("""CREATE TABLE IF NOT EXISTS orders(
            account TEXT NOT NULL, candle TEXT NOT NULL, side TEXT NOT NULL,
            client_id TEXT PRIMARY KEY, requested TEXT NOT NULL, status TEXT NOT NULL,
            created TEXT NOT NULL, order_id TEXT NOT NULL DEFAULT '',
            filled TEXT NOT NULL DEFAULT '0', delta_btc TEXT NOT NULL DEFAULT '0',
            avg_price TEXT NOT NULL DEFAULT '', delta_usdt TEXT,
            UNIQUE(account, candle)
        )""")
        if "delta_usdt" not in {col["name"] for col in db.execute("PRAGMA table_info(orders)")}:
            db.execute("BEGIN IMMEDIATE")
            if "delta_usdt" not in {col["name"] for col in db.execute("PRAGMA table_info(orders)")}:
                db.execute("ALTER TABLE orders ADD COLUMN delta_usdt TEXT")
            db.commit()
        yield db


def open_order(db, account):
    return db.execute(
        "SELECT * FROM orders WHERE account=? AND status IN ('待确认','已受理','live','partially_filled')",
        (account,),
    ).fetchone()


def strategy_balances(db, account):
    rows = db.execute("SELECT delta_btc, delta_usdt, filled FROM orders WHERE account=?", (account,)).fetchall()
    btc = sum((Decimal(row["delta_btc"]) for row in rows), Decimal(0))
    if any(row["delta_usdt"] is None and Decimal(row["filled"]) > 0 for row in rows):
        return btc, None
    cash = STARTING_CASH + sum((Decimal(row["delta_usdt"] or "0") for row in rows), Decimal(0))
    return btc, cash


class DemoStrategy:
    def __init__(self, database=DATABASE):
        self.database = database
        self.lock = Lock()
        self.stop_event = Event()
        self.worker = None
        self.owner = None
        self.account = None
        self.report = {"message": "自动策略未启动。"}

    def start(self, site, credentials):
        with self.lock:
            if self.worker is not None and self.worker.is_alive():
                raise OrderProblem("已有一个自动策略在运行。")
            with closing(demo_client(site, credentials)) as client:
                config = order_permission(client)
                if not config.get("uid"):
                    raise OrderProblem("无法识别 OKX 模拟交易账户。")
                account = sha256(f"{site}:{config['uid']}".encode()).hexdigest()
                minimum, _ = trading_sizes(client)
                initial = asset_balance(client, "BTC", "cashBal")
            with journal(self.database) as db:
                db.execute("INSERT OR IGNORE INTO accounts VALUES (?,?)", (account, str(initial)))
            self.owner = (site, credentials.key)
            self.account = account
            self.report = {"message": "自动策略正在检查最新小时线。"}
            self.stop_event.clear()
            self.worker = Thread(target=self.run, args=(site, credentials, account, minimum), daemon=True)
            self.worker.start()

    def stop(self, site, credentials):
        with self.lock:
            if self.owner == (site, credentials.key):
                self.stop_event.set()

    def snapshot(self, site, credentials):
        with self.lock:
            if self.owner != (site, credentials.key):
                active = self.worker is not None and self.worker.is_alive()
                return {"active": active, "owned": False, "message": (
                    "另一会话已启动策略。" if active else "自动策略未启动。"
                ), "orders": []}
            account = self.account
            status = dict(self.report)
            status.update(active=self.worker.is_alive(), owned=True, stopping=self.stop_event.is_set())
        with journal(self.database) as db:
            rows = db.execute(
                """SELECT candle, side, requested, status, order_id, filled, avg_price, client_id
                   FROM orders WHERE account=? ORDER BY created DESC LIMIT 20""", (account,),
            ).fetchall()
            status["orders"] = [dict(r) for r in rows]
            status["btc"], status["cash"] = strategy_balances(db, account)
        return status

    def update(self, **fields):
        with self.lock:
            self.report.update(fields)

    def run(self, site, credentials, account, minimum):
        while not self.stop_event.is_set():
            try:
                self.step(site, credentials, account, minimum)
            except (ccxt.BaseError, ValueError, ArithmeticError, TypeError, KeyError) as exc:
                self.update(message=problem(exc))
            except sqlite3.Error:
                self.update(message="本地订单记录不可用，本轮没有继续操作。")
            self.update(checked=utc_now().strftime("%Y-%m-%d %H:%M:%S UTC"))
            self.stop_event.wait(CHECK_SECONDS)
        self.update(message="自动策略已暂停。已经发出的订单仍由 OKX 处理。")

    def step(self, site, credentials, account, minimum):
        with journal(self.database) as db:
            pending = open_order(db, account)
        if pending:
            self.reconcile(site, credentials, pending)
            return

        candles = closed_candles(site, INSTRUMENT)
        hour = latest_closed_hour(candles, utc_now())
        if hour is None:
            self.update(signal=None, message="等待最新小时线收盘确认和连续的 20 根历史 K 线。")
            return
        candle = hour.strftime("1H:%Y-%m-%dT%H:%MZ")
        last = candles.iloc[-1]
        want_btc = last["MA5"] > last["MA20"]
        self.update(candle=candle, signal="持有" if want_btc else "空仓",
                    ma5=float(last["MA5"]), ma20=float(last["MA20"]),
                    close=Decimal(str(last["收盘"])))
        with journal(self.database) as db:
            owned, cash = strategy_balances(db, account)
            previous = db.execute("SELECT status FROM orders WHERE account=? AND candle=?", (account, candle)).fetchone()
            protected = Decimal(db.execute("SELECT protected_btc FROM accounts WHERE account=?", (account,)).fetchone()[0])
        if previous:
            self.update(message="这根小时线已有自动订单，等待下一根小时线。")
            return
        if not want_btc and owned <= 0:
            self.update(message="信号是空仓，策略也没有 BTC。本轮没有下单。")
            return
        if want_btc and owned >= minimum:
            self.update(message="信号是持有。继续持有策略买入的 BTC。")
            return

        side = "buy" if want_btc else "sell"
        if side == "buy" and cash is None:
            self.update(message="历史成交缺少 USDT 记账数据，暂停新买入，避免超出预算。")
            return
        if side == "buy" and cash < CASH_RESERVE + BUY_BUDGET + FEE_BUFFER:
            self.update(message=f"买入后可能低于 {CASH_RESERVE:f} U 的现金储备，本轮跳过。")
            return
        with closing(demo_client(site, credentials)) as client:
            order_permission(client)
            amount = self.order_size(client, side, owned, protected)
            if amount is None:
                self.update(message="策略可用 BTC 低于最小交易量，等待人工处理剩余零头。")
                return
            # Commit the intent before sending anything. A retry always queries this ID.
            client_id = "DMA" + uuid4().hex[:29]
            with self.lock:
                if self.stop_event.is_set():
                    return
                if latest_closed_hour(candles, utc_now()) != hour:
                    self.report.update(signal=None, message="已进入新的整点，等待最新小时线确认。")
                    return
                with journal(self.database) as db:
                    db.execute("BEGIN IMMEDIATE")
                    if open_order(db, account):
                        return
                    reserved = db.execute(
                        """INSERT OR IGNORE INTO orders
                           (account,candle,side,client_id,requested,status,created)
                           VALUES (?,?,?,?,?,'待确认',?)""",
                        (account, candle, side, client_id, str(amount), utc_now().isoformat()),
                    ).rowcount
            if not reserved:
                return
            params = {
                "instId": INSTRUMENT, "tdMode": "cash", "ordType": "market",
                "side": side, "sz": format(amount, "f"), "clOrdId": client_id,
                "tgtCcy": "quote_ccy" if side == "buy" else "base_ccy",
            }
            try:
                order_id = order_receipt(client.private_post_trade_order, params)
            except OrderUncertain:
                self.update(message="下单结果待确认。下次只查原订单。")
                return
            except (ccxt.AuthenticationError, ccxt.InvalidOrder, ccxt.InsufficientFunds, OrderProblem):
                with journal(self.database) as db:
                    db.execute("UPDATE orders SET status='已拒绝' WHERE client_id=?", (client_id,))
                raise
            with journal(self.database) as db:
                db.execute("UPDATE orders SET status='已受理',order_id=? WHERE client_id=?", (order_id, client_id))
                pending = open_order(db, account)
        self.reconcile(site, credentials, pending)

    def order_size(self, client, side, owned, protected):
        minimum, lot = trading_sizes(client)
        if side == "buy":
            if asset_balance(client, "USDT", "availBal") < BUY_BUDGET + FEE_BUFFER:
                raise OrderProblem(f"模拟账户可用 USDT 不足 {BUY_BUDGET + FEE_BUFFER:f}（含费用缓冲）。")
            ticker = client.public_get_market_ticker({"instId": INSTRUMENT})["data"][0]
            offer = Decimal(ticker["askPx"])
            if offer <= 0 or BUY_BUDGET / offer < minimum:
                raise OrderProblem(f"{BUY_BUDGET:f} USDT 未达到当前模拟市场的最小交易量。")
            return BUY_BUDGET

        available = asset_balance(client, "BTC", "availBal")
        sellable = min(owned, available - protected)
        if sellable < minimum:
            return None
        amount = (sellable / lot).to_integral_value(rounding=ROUND_DOWN) * lot
        return amount if amount >= minimum else None

    def reconcile(self, site, credentials, pending):
        if pending is None:
            return
        with closing(demo_client(site, credentials)) as client:
            try:
                rows = client.private_get_trade_order({
                    "instId": INSTRUMENT, "clOrdId": pending["client_id"],
                })["data"]
            except ccxt.OrderNotFound:
                rows = []
        if not rows:
            self.update(message="交易所还没返回这笔单。只按原客户端订单号查询，不重发。")
            return
        order = rows[0]
        if order.get("clOrdId") != pending["client_id"] or order.get("side") != pending["side"]:
            raise OrderProblem("查单回执和本地订单不匹配，暂停对该订单的记账。")
        status = order["state"]
        filled = Decimal(order.get("accFillSz") or "0")
        if status not in TERMINAL | {"live", "partially_filled"} or filled < 0:
            raise OrderProblem("收到未知订单状态，保留原订单等待核对。")
        avg_price = Decimal(order.get("avgPx") or "0")
        if filled and (avg_price <= 0 or order.get("fee") in (None, "")):
            raise OrderProblem("成交均价或手续费尚未返回，等待再次查单。")
        fee = Decimal(order.get("fee") or "0")
        fee_currency = order.get("feeCcy")
        if filled and fee and fee_currency not in {"BTC", "USDT"}:
            raise OrderProblem("收到其他币种的手续费，暂停对该订单的记账。")
        delta = filled if pending["side"] == "buy" else -filled
        delta_usdt = -delta * avg_price
        if filled and fee_currency == "BTC":
            delta += fee
        if filled and fee_currency == "USDT":
            delta_usdt += fee
        with journal(self.database) as db:
            db.execute(
                """UPDATE orders SET status=?, order_id=?, filled=?, delta_btc=?, avg_price=?, delta_usdt=?
                   WHERE client_id=?""",
                (status, order["ordId"], str(filled), str(delta), order.get("avgPx", ""),
                 str(delta_usdt), pending["client_id"]),
            )
        if status in TERMINAL:
            self.update(message=f"已核对自动订单，成交 {filled:f} BTC。")
        else:
            self.update(message=f"正在核对自动订单，累计成交 {filled:f} BTC。")


strategy = DemoStrategy()
