"""OKX Demo spot data and orders. Credentials stay in this process."""

from contextlib import closing
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import re

import ccxt
import pandas as pd


SITES = {
    "全球站 · www.okx.com": ccxt.okx,
    "欧洲站 · my.okx.com": ccxt.myokx,
    "美国站 · app.okx.com": ccxt.okxus,
}
INSTRUMENTS = ("BTC-USDT", "BTC-USDC", "ETH-USDT", "ETH-USDC", "SOL-USDT", "SOL-USDC")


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
        "timeout": 8000,
        "enableRateLimit": True,
        "requests_trust_env": True,
    }
    if credentials is not None:
        options.update(apiKey=credentials.key, secret=credentials.secret,
                       password=credentials.passphrase)
    client = SITES[site](options)
    client.set_sandbox_mode(True)
    return client


def closed_candles(site, instrument, bar="1H", limit=120):
    # The raw endpoint preserves the official confirm field.
    with closing(demo_client(site)) as client:
        reply = client.public_get_market_candles({
            "instId": instrument, "bar": bar, "limit": limit,
        })
    rows = [[int(row[0]), *(float(value) for value in row[1:5]), float(row[5]), float(row[7])]
            for row in reply["data"] if len(row) >= 9 and str(row[8]) == "1"]
    candles = pd.DataFrame(rows, columns=["日期", "开盘", "最高", "最低", "收盘", "volume", "amount"])
    candles["日期"] = pd.to_datetime(candles["日期"], unit="ms", utc=True)
    candles = candles.sort_values("日期").drop_duplicates("日期").set_index("日期")
    candles["MA5"] = candles["收盘"].rolling(5).mean()
    candles["MA20"] = candles["收盘"].rolling(20).mean()
    return candles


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
    text = text.strip()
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
            raise OrderProblem(f"OKX 拒绝了请求（错误码 {code}）。请核对价格、数量和可用余额。")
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
        code = f"（错误码 {match.group(1)}）" if match else ""
        return f"OKX 未返回所需数据{code}。请核对站点、交易对和模拟账户设置。"
    return "收到的数据不完整。请刷新后重试。"
