"""Current BTC price for the dashboard, independent of trade execution."""

from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
import json
from threading import Lock, Thread
from time import sleep

import ccxt
from websockets.exceptions import WebSocketException
from websockets.sync.client import connect

from okx_reader import demo_client


GLOBAL_WS = "wss://wspap.okx.com/ws/v5/public"


@dataclass(frozen=True)
class Quote:
    price: Decimal
    timestamp: datetime
    source: str

    @property
    def fresh(self):
        age = (datetime.now(timezone.utc) - self.timestamp).total_seconds()
        return -5 <= age <= 15


class LiveQuote:
    def __init__(self, site, instrument):
        self.site = site
        self.instrument = instrument
        self.lock = Lock()
        self.push = None
        self.poll = None
        if site == "全球站 · www.okx.com":
            Thread(target=self.stream, daemon=True, name="okx-ticker-ws").start()
        Thread(target=self.backup, daemon=True, name="okx-ticker-rest").start()

    def snapshot(self):
        with self.lock:
            for quote in (self.push, self.poll):
                if quote and quote.fresh:
                    return quote
            return max((q for q in (self.push, self.poll) if q),
                       default=None, key=lambda q: q.timestamp)

    def record(self, row, source):
        if row.get("instId") != self.instrument:
            return
        price = Decimal(row["last"])
        timestamp = datetime.fromtimestamp(int(row["ts"]) / 1000, timezone.utc)
        if not price.is_finite() or price <= 0:
            return
        attr = "push" if source == "WebSocket" else "poll"
        with self.lock:
            current = getattr(self, attr)
            if current is None or timestamp >= current.timestamp:
                setattr(self, attr, Quote(price, timestamp, source))

    def stream(self):
        while True:
            try:
                with connect(GLOBAL_WS, open_timeout=5, close_timeout=2, ping_interval=None) as ws:
                    ws.send(json.dumps({"op": "subscribe", "args": [
                        {"channel": "tickers", "instId": self.instrument},
                    ]}))
                    while True:
                        try:
                            message = ws.recv(timeout=10)
                        except TimeoutError:
                            ws.send("ping")
                            message = ws.recv(timeout=5)
                        if message == "pong":
                            continue
                        payload = json.loads(message)
                        if payload.get("event") == "error":
                            break
                        for row in payload.get("data", []):
                            self.record(row, "WebSocket")
            except (OSError, WebSocketException, ValueError, KeyError, ArithmeticError):
                pass
            sleep(5)

    def backup(self):
        while True:
            with self.lock:
                needs_polling = not self.push or not self.push.fresh
            if needs_polling:
                try:
                    with closing(demo_client(self.site)) as client:
                        for row in client.public_get_market_ticker({"instId": self.instrument})["data"]:
                            self.record(row, "REST")
                except (ccxt.BaseError, OSError, ValueError, KeyError, ArithmeticError):
                    pass
            sleep(5)
