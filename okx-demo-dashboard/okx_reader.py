"""OKX Demo spot data, account overview, and orders."""

from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re
from threading import Lock
import time
import urllib.request
import json

import ccxt
import pandas as pd


SITES = {
    "全球站 · www.okx.com": ccxt.okx,
    "欧洲站 · my.okx.com": ccxt.myokx,
    "美国站 · app.okx.com": ccxt.okxus,
}
INSTRUMENTS = ("BTC-USDT", "ETH-USDT", "SOL-USDT", "BTC-USDC", "ETH-USDC", "SOL-USDC")
BARS = {
    "1m": {"label": "1 分钟", "minutes": 1, "periods_per_year": 365 * 1440},
    "3m": {"label": "3 分钟", "minutes": 3, "periods_per_year": 365 * 480},
    "5m": {"label": "5 分钟", "minutes": 5, "periods_per_year": 365 * 288},
    "15m": {"label": "15 分钟（短线旗舰推荐）", "minutes": 15, "periods_per_year": 365 * 96},
    "1H": {"label": "1 小时", "minutes": 60, "periods_per_year": 365 * 24},
    "4H": {"label": "4 小时（长波段）", "minutes": 240, "periods_per_year": 365 * 6},
}
INTERNAL_BARS = set(BARS) | {"1D", "1Dutc"}

_FX_CACHE = {"rate": 7.25, "ts": 0.0, "source": "参考汇率"}
_CANDLE_CACHE: dict[tuple[str, str, str, int], tuple[float, pd.DataFrame]] = {}
_CACHE_LOCK = Lock()


def usd_cny_rate() -> dict:
    """Fetch and cache USD/CNY exchange rate (hourly), safely falling back to 7.25."""
    now = time.time()
    if now - _FX_CACHE["ts"] < 3600 and _FX_CACHE["ts"] > 0:
        return {"rate": _FX_CACHE["rate"], "source": _FX_CACHE["source"]}
    try:
        req = urllib.request.Request(
            "https://open.er-api.com/v6/latest/USD",
            headers={"User-Agent": "okx-demo-dashboard/3.0"},
        )
        with urllib.request.urlopen(req, timeout=4) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        cny = float(payload.get("rates", {}).get("CNY") or 0)
        if 5.5 < cny < 9.5:
            _FX_CACHE["rate"] = round(cny, 4)
            _FX_CACHE["ts"] = now
            _FX_CACHE["source"] = "实时汇率"
            return {"rate": _FX_CACHE["rate"], "source": _FX_CACHE["source"]}
    except Exception:
        pass
    _FX_CACHE["ts"] = now - 3000  # retry again in ~10 minutes if failed
    return {"rate": _FX_CACHE["rate"], "source": _FX_CACHE["source"]}


def daily_market_stats(site: str, instrument: str) -> dict:
    """Return intuitive daily market metrics (last, today open, prev close, today high/low, change)."""
    with closing(demo_client(site)) as client:
        ticker_rows = client.public_get_market_ticker({"instId": instrument})["data"]
        if not ticker_rows:
            raise ValueError("暂未获取到实时行情。")
        t = ticker_rows[0]
        last_price = float(t.get("last") or 0)
        high_24h = float(t.get("high24h") or last_price)
        low_24h = float(t.get("low24h") or last_price)
        open_24h = float(t.get("open24h") or last_price)
        sod_utc8 = float(t.get("sodUtc8") or open_24h)
        vol_ccy_24h = float(t.get("volCcy24h") or 0)

        # Fetch today & yesterday Beijing-time daily candles for exact open / prev_close / today high & low
        today_open = sod_utc8
        prev_close = sod_utc8
        today_high = high_24h
        today_low = low_24h
        try:
            d_rows = client.public_get_market_candles({"instId": instrument, "bar": "1D", "limit": "2"})["data"]
            if d_rows:
                # OKX returns newest candle first
                today_row = d_rows[0]
                today_open = float(today_row[1])
                today_high = float(today_row[2])
                today_low = float(today_row[3])
                if len(d_rows) >= 2:
                    prev_close = float(d_rows[1][4])
                else:
                    prev_close = today_open
        except Exception:
            pass

    ref_base = prev_close if prev_close > 0 else today_open
    change_usd = last_price - ref_base
    change_pct = (change_usd / ref_base * 100.0) if ref_base > 0 else 0.0

    return {
        "instrument": instrument,
        "last_price": round(last_price, 2),
        "today_open": round(today_open, 2),
        "prev_close": round(prev_close, 2),
        "today_high": round(today_high, 2),
        "today_low": round(today_low, 2),
        "change_usd": round(change_usd, 2),
        "change_pct": round(change_pct, 2),
        "vol_usd_24h": round(vol_ccy_24h * last_price if vol_ccy_24h < 1e7 else vol_ccy_24h, 2),
    }


class OrderProblem(ValueError):
    """An error safe to display in the local panel."""


class OrderUncertain(OrderProblem):
    """A mutation was attempted but the exchange result is unknown."""


@dataclass(frozen=True, repr=False)
class DemoCredentials:
    key: str
    secret: str
    passphrase: str


def demo_client(site, credentials=None):
    options = {
        "timeout": 10000,
        "enableRateLimit": True,
        "requests_trust_env": True,
    }
    if credentials is not None:
        options.update(apiKey=credentials.key, secret=credentials.secret,
                       password=credentials.passphrase)
    client = SITES[site](options)
    client.set_sandbox_mode(True)
    return client


def closed_candles(site, instrument, bar="15m", limit=120):
    """Fetch up to `limit` confirmed closed candles (supports up to 2200 via history pagination + retry/cache)."""
    if bar not in INTERNAL_BARS:
        bar = "15m"
    target = max(20, min(int(limit), 2200))
    cache_key = (site, instrument, bar, target)
    cache_ttl = 60.0 if bar in ("1H", "4H", "1D", "1Dutc") else 6.0
    now = time.time()
    with _CACHE_LOCK:
        cached = _CANDLE_CACHE.get(cache_key)
        if cached and (now - cached[0]) < cache_ttl:
            return cached[1].copy()

    last_exc = None
    for attempt in range(2):
        try:
            collected = []
            after = None
            page = 0
            with closing(demo_client(site)) as client:
                while len(collected) < target and page < 40:
                    batch = min(100, target - len(collected) + 5)
                    params = {"instId": instrument, "bar": bar, "limit": str(batch)}
                    if after is not None:
                        params["after"] = str(after)
                    if page == 0:
                        reply = client.public_get_market_candles(params)
                    else:
                        reply = client.public_get_market_history_candles(params)
                    page += 1
                    data = reply.get("data") or []
                    if not data:
                        break
                    for row in data:
                        if len(row) >= 9 and str(row[8]) == "1":
                            collected.append([
                                int(row[0]),
                                *(float(value) for value in row[1:5]),
                                float(row[5]),
                                float(row[7]),
                            ])
                    oldest_ts = min(int(row[0]) for row in data)
                    if after is not None and oldest_ts >= after:
                        break
                    after = oldest_ts
                    if len(data) < batch:
                        break
            candles = pd.DataFrame(collected, columns=["日期", "开盘", "最高", "最低", "收盘", "volume", "amount"])
            if candles.empty:
                return candles
            candles["日期"] = pd.to_datetime(candles["日期"], unit="ms", utc=True)
            candles = candles.sort_values("日期").drop_duplicates("日期").tail(target).set_index("日期")
            candles["MA5"] = candles["收盘"].rolling(5).mean()
            candles["MA20"] = candles["收盘"].rolling(20).mean()
            with _CACHE_LOCK:
                _CANDLE_CACHE[cache_key] = (time.time(), candles.copy())
            return candles
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(0.5)

    # Fallback to slightly stale cache (<=120s) on transient OKX 502 / network hiccups
    with _CACHE_LOCK:
        cached = _CANDLE_CACHE.get(cache_key)
        if cached and (time.time() - cached[0]) <= 120.0:
            return cached[1].copy()
    raise last_exc


def latest_closed_hour(candles, now, count=20):
    expected = pd.Timestamp(now).floor("h") - pd.Timedelta(hours=1)
    if len(candles) < count:
        return None
    window = candles.tail(count)
    if not window.index.equals(pd.date_range(end=expected, periods=count, freq="h")):
        return None
    if not window["收盘"].map(lambda price: 0 < price < float("inf")).all():
        return None
    return expected


def account_snapshot(site, credentials, instrument):
    filters = {"instType": "SPOT", "instId": instrument, "limit": 30}
    with closing(demo_client(site, credentials)) as client:
        balance = client.private_get_account_balance()["data"]
        if not balance:
            raise ValueError("账户余额接口没有返回账户记录。")
        orders = client.private_get_trade_orders_pending(filters)["data"]
        fills = client.private_get_trade_fills(filters)["data"]
    return balance[0].get("details", []), orders, fills


def account_overview(site, credentials):
    """Full OKX Demo account snapshot: total equity, all non-zero spot assets, all open orders, recent fills."""
    with closing(demo_client(site, credentials)) as client:
        config = client.private_get_account_config()["data"]
        permissions = []
        uid = ""
        if config:
            uid = str(config[0].get("uid", ""))
            permissions = [p.strip().lower() for p in config[0].get("perm", "").split(",") if p.strip()]
        balance_rows = client.private_get_account_balance()["data"]
        if not balance_rows:
            raise ValueError("账户余额接口没有返回账户记录。")
        account = balance_rows[0]
        total_eq = float(account.get("totalEq") or 0)
        details = account.get("details", [])

        assets = []
        usdt_avail = 0.0
        usdt_total = 0.0
        holdings_usd = 0.0
        for item in details:
            ccy = item.get("ccy", "")
            cash_bal = float(item.get("cashBal") or 0)
            avail_bal = float(item.get("availBal") or 0)
            frozen_bal = float(item.get("frozenBal") or 0)
            eq_usd = float(item.get("eqUsd") or 0)
            upl = float(item.get("upl") or 0)
            if ccy == "USDT":
                usdt_avail = avail_bal
                usdt_total = cash_bal
            if cash_bal <= 0 and eq_usd <= 0.01:
                continue
            if ccy not in ("USDT", "USDC", "USD"):
                holdings_usd += eq_usd
            unit_price = (eq_usd / cash_bal) if cash_bal > 0 else 0.0
            assets.append({
                "ccy": ccy,
                "cash_bal": cash_bal,
                "avail_bal": avail_bal,
                "frozen_bal": frozen_bal,
                "eq_usd": round(eq_usd, 2),
                "unit_price": round(unit_price, 4),
                "upl": round(upl, 2),
                "pct": round((eq_usd / total_eq * 100) if total_eq > 0 else 0.0, 2),
            })
        assets.sort(key=lambda a: a["eq_usd"], reverse=True)

        open_orders = client.private_get_trade_orders_pending({"instType": "SPOT", "limit": 50})["data"]
        fills = client.private_get_trade_fills({"instType": "SPOT", "limit": 50})["data"]

    return {
        "uid": uid,
        "permissions": permissions,
        "can_trade": "trade" in permissions and "withdraw" not in permissions,
        "total_eq_usd": round(total_eq, 2),
        "usdt_avail": round(usdt_avail, 2),
        "usdt_total": round(usdt_total, 2),
        "holdings_usd": round(holdings_usd, 2),
        "assets": assets,
        "open_orders": open_orders,
        "fills": fills,
    }


def order_permission(client):
    if client.headers.get("x-simulated-trading") != "1":
        raise OrderProblem("模拟盘请求头缺失，操作已停止。")
    records = client.private_get_account_config()["data"]
    permissions = {p.strip().lower() for p in records[0].get("perm", "").split(",")} if records else set()
    if "withdraw" in permissions:
        raise OrderProblem("这把 Key 带有提现权限。请换成只启用读取和交易的模拟盘 Key。")
    if "trade" not in permissions:
        raise OrderProblem("这把模拟盘 Key 没有交易权限。")
    return records[0]


def positive_decimal(text, label):
    text = str(text).strip()
    if not re.fullmatch(r"(?:\d{1,16}(?:\.\d{1,18})?|\.\d{1,18})", text):
        raise OrderProblem(f"{label}请输入普通小数。")
    value = Decimal(text)
    if value <= 0:
        raise OrderProblem(f"{label}必须大于 0。")
    return value


def checked_order(client, instrument, side, price_text, amount_text, client_id):
    if instrument not in INSTRUMENTS or side not in ("buy", "sell"):
        raise OrderProblem("请选择支持的现货交易对和买卖方向。")
    price = positive_decimal(price_text, "限价")
    amount = positive_decimal(amount_text, "数量")
    products = client.private_get_account_instruments({"instType": "SPOT", "instId": instrument})["data"]
    product = next((p for p in products if p["instId"] == instrument and p["state"] == "live"), None)
    if not product:
        raise OrderProblem("这个品种在当前模拟账户不可交易，请更换交易对。")
    try:
        tick, lot, minimum = (Decimal(product[key]) for key in ("tickSz", "lotSz", "minSz"))
        if tick <= 0 or lot <= 0 or minimum <= 0:
            raise InvalidOperation
        if price % tick:
            raise OrderProblem(f"限价必须是 {tick:f} 的整数倍。")
        if amount < minimum or amount % lot:
            raise OrderProblem(f"数量至少 {minimum:f}，并按 {lot:f} 的整数倍填写。")
    except (InvalidOperation, KeyError) as exc:
        raise OrderProblem("无法核对 OKX 的现货价格和数量规则。") from exc
    return {
        "instId": instrument, "tdMode": "cash", "ordType": "limit",
        "side": side, "px": format(price, "f"), "sz": format(amount, "f"), "clOrdId": client_id,
    }


def order_receipt(method, params):
    try:
        records = method(params)["data"]
        if not records:
            raise OrderUncertain("OKX 暂未给出订单回执。请先查单。")
        record = records[0]
        code = str(record.get("sCode", ""))
        if code.isdigit() and code != "0":
            msg = record.get("sMsg") or "请核对价格、数量和可用余额。"
            raise OrderProblem(f"OKX 拒绝了请求（错误码 {code}）：{msg}")
        if code != "0" or not record.get("ordId"):
            raise OrderUncertain("OKX 回执不完整。请先查单。")
        return record["ordId"]
    except (ccxt.NetworkError, KeyError, TypeError) as exc:
        raise OrderUncertain("网络异常或响应不完整，结果待确认。请先查单。") from exc


def place_demo_limit(site, credentials, instrument, side, price, amount, client_id):
    with closing(demo_client(site, credentials)) as client:
        order_permission(client)
        params = checked_order(client, instrument, side, price, amount, client_id)
        return order_receipt(client.private_post_trade_order, params)


def place_demo_market(site, credentials, instrument, side, amount, client_id):
    """Submit a simulated spot market order (buy uses quote USDT amount; sell uses base coin amount)."""
    if instrument not in INSTRUMENTS or side not in ("buy", "sell"):
        raise OrderProblem("请选择支持的现货交易对和买卖方向。")
    sz = positive_decimal(amount, "下单金额" if side == "buy" else "卖出数量")
    with closing(demo_client(site, credentials)) as client:
        order_permission(client)
        params = {
            "instId": instrument,
            "tdMode": "cash",
            "ordType": "market",
            "side": side,
            "sz": format(sz, "f"),
            "clOrdId": client_id,
            "tgtCcy": "quote_ccy" if side == "buy" else "base_ccy",
        }
        return order_receipt(client.private_post_trade_order, params)


def find_demo_order(site, credentials, instrument, identifier):
    if instrument not in INSTRUMENTS or not re.fullmatch(r"[a-zA-Z0-9]{1,32}", identifier):
        raise OrderProblem("订单号格式不正确。")
    field = "ordId" if identifier.isdigit() else "clOrdId"
    with closing(demo_client(site, credentials)) as client:
        records = client.private_get_trade_order({"instId": instrument, field: identifier})["data"]
        if not records:
            raise OrderProblem("目前还没有查到这笔订单。请稍后再查，并到官方模拟盘核对。")
        return records[0]


def cancel_demo_order(site, credentials, instrument, order_id):
    if instrument not in INSTRUMENTS or not re.fullmatch(r"\d{1,32}", order_id):
        raise OrderProblem("请输入 OKX 返回的数字订单号。")
    with closing(demo_client(site, credentials)) as client:
        order_permission(client)
        return order_receipt(client.private_post_trade_cancel_order, {"instId": instrument, "ordId": order_id})


def problem(exc):
    """Show actionable status without echoing private responses or headers."""
    if isinstance(exc, OrderProblem):
        return str(exc)
    if isinstance(exc, ccxt.PermissionDenied):
        return "权限不足。请检查 Demo Key 的读取、交易权限和 IP 绑定。"
    if isinstance(exc, ccxt.AuthenticationError):
        return "鉴权失败。请检查账号所属站点、Demo API Key、Secret 和 Passphrase。"
    if isinstance(exc, ccxt.RateLimitExceeded):
        return "查询太频繁，稍后再刷新。"
    if isinstance(exc, ccxt.NetworkError):
        return "目前无法连到 OKX。请检查网络、系统代理和所选站点，再刷新。"
    if isinstance(exc, ccxt.BaseError):
        match = re.search(r'"code"\s*:\s*"(\d{5})"', str(exc))
        if match and match.group(1) == "50123":
            return "OKX 拒绝下单（错误码 50123）：当前模拟盘 API Key 未开通该币种的现货交易权限，请在 OKX 模拟交易 API 设置中开启币种交易权限。"
        code = f"（错误码 {match.group(1)}）" if match else ""
        return f"OKX 未返回所需数据{code}。请核对站点、交易对和模拟账户设置。"
    return "收到的数据不完整。请刷新后重试。"
