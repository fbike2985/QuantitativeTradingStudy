"""Independent public-market research. This module cannot submit orders."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
from threading import Lock, Thread
from time import sleep

from okx_reader import closed_candles, latest_closed_hour


ROOT = Path(__file__).resolve().parent
RUNTIME = ROOT / ".runtime"
LOOKBACK = 120
RESEARCH_MODEL = "openai/gpt-5-mini"
INSTRUMENT = "BTC-USDT"


def utc_now():
    return datetime.now(timezone.utc)


class Research:
    def __init__(self, site):
        self.site = site
        self.lock = Lock()
        self.state = {"forecast": "等待小时行情", "brief": self.brief_idle()}
        self.hour = None
        self.last = None
        self.attempted = set()
        RUNTIME.mkdir(exist_ok=True)
        with closing(self.database()) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS results (
                site TEXT, hour TEXT, kind TEXT, created TEXT, payload TEXT,
                PRIMARY KEY(site, hour, kind)
            )""")
        Thread(target=self.run, daemon=True, name="okx-research").start()

    def database(self):
        return sqlite3.connect(RUNTIME / "research.sqlite3", timeout=5)

    def result(self, kind, hour=None, evaluated=False):
        filter_hour = " AND hour=?" if hour else ""
        filter_actual = " AND json_type(payload, '$[0].actual') IS NOT NULL" if evaluated else ""
        args = (self.site, kind, hour) if hour else (self.site, kind)
        with closing(self.database()) as db:
            row = db.execute(
                f"SELECT hour, created, payload FROM results WHERE site=? AND kind=?{filter_hour}{filter_actual}"
                " ORDER BY hour DESC LIMIT 1", args,
            ).fetchone()
        return dict(hour=row[0], created=row[1], data=json.loads(row[2])) if row else None

    def save(self, hour, kind, payload):
        with closing(self.database()) as db, db:
            db.execute("INSERT OR IGNORE INTO results VALUES (?,?,?,?,?)",
                       (self.site, hour, kind, utc_now().isoformat(), json.dumps(payload, ensure_ascii=False)))

    def snapshot(self):
        with self.lock:
            current = self.hour if self.hour == last_hour() else None
            return current, dict(self.state)

    @staticmethod
    def brief_idle():
        return "等待生成" if os.environ.get("OPENAI_API_KEY") else "请为本机后端配置新的 OpenAI API Key"

    def update(self, kind, message):
        with self.lock:
            self.state[kind] = message

    def run(self):
        while True:
            try:
                self.refresh()
            except Exception:
                self.update("forecast", "研究行情暂时不可用，等待下一轮检查")
            sleep(30)

    def refresh(self):
        candles = closed_candles(self.site, INSTRUMENT, limit=LOOKBACK + 1)
        self.settle(candles)
        hour = latest_closed_hour(candles, utc_now())
        if hour is None:
            self.update("forecast", "等待最新小时线收盘确认")
            return
        key = hour.isoformat()
        last = candles.iloc[-1]
        with self.lock:
            if key != self.hour:
                self.attempted.clear()
                self.state["brief"] = self.brief_idle()
            self.hour = key
            self.last = {name: float(last[name]) for name in ("收盘", "MA5", "MA20")}
        if self.result("forecast", key):
            self.update("forecast", "本小时预测已生成")
            return
        if latest_closed_hour(candles, utc_now(), LOOKBACK) is None:
            self.update("forecast", "等待连续的 120 根已收盘小时线")
            return
        with self.lock:
            if "forecast" in self.attempted:
                return
            self.attempted.add("forecast")
        self.update("forecast", "正在计算未来 4 小时")
        window = candles.tail(LOOKBACK).rename(columns={
            "开盘": "open", "最高": "high", "最低": "low", "收盘": "close",
        })
        rows = window[["open", "high", "low", "close", "volume", "amount"]].to_dict("records")
        for row, timestamp in zip(rows, window.index):
            row["timestamp"] = timestamp.isoformat()
        try:
            runner = RUNTIME / "kronos-venv" / "Scripts" / "python.exe"
            process = subprocess.run(
                [str(runner), str(ROOT / "kronos_predict.py")], check=True, capture_output=True,
                input=json.dumps(rows, allow_nan=False), encoding="utf-8", timeout=120,
            )
            points = json.loads(process.stdout)
            expected = [iso_hour(hour, step) for step in range(1, 5)]
            if [p["timestamp"] for p in points] != expected or not all(
                math.isfinite(p["predicted"]) and p["predicted"] > 0 for p in points
            ):
                raise ValueError("invalid forecast")
            self.save(key, "forecast", points)
            self.update("forecast", "本小时预测已生成")
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
            self.update("forecast", "Kronos 预测失败，下个小时自动重试")

    def settle(self, candles):
        actual = {t.isoformat(): close for t, close in candles["收盘"].items()
                  if 0 < close < float("inf")}
        with closing(self.database()) as db, db:
            for hour, payload in db.execute(
                "SELECT hour, payload FROM results WHERE site=? AND kind='forecast' ORDER BY hour DESC LIMIT 125",
                (self.site,),
            ).fetchall():
                points = json.loads(payload)
                changed = False
                for point in points:
                    if "actual" not in point and point["timestamp"] in actual:
                        point["actual"] = actual[point["timestamp"]]
                        changed = True
                if changed:
                    db.execute("UPDATE results SET payload=? WHERE site=? AND hour=? AND kind='forecast'",
                               (json.dumps(points), self.site, hour))

    def request_brief(self):
        if not os.environ.get("OPENAI_API_KEY"):
            self.update("brief", "请为本机后端配置新的 OpenAI API Key")
            return
        with self.lock:
            key, last = self.hour, self.last
            if key != last_hour() or "brief" in self.attempted or self.state["brief"] == "正在生成中文简报":
                return
            if self.result("brief", key):
                return
            self.attempted.add("brief")
            self.state["brief"] = "正在生成中文简报"
        Thread(target=self.brief, args=(key, last), daemon=True, name="okx-brief").start()

    def brief(self, key, last):
        inherited = ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "USERPROFILE")
        env = {k: os.environ[k] for k in inherited if k in os.environ}
        env.update(OPENAI_API_KEY=os.environ["OPENAI_API_KEY"], WSLENV="OPENAI_API_KEY/u")
        launcher = (
            'export TRADINGAGENTS_SYNC=off TRADINGAGENTS_NO_UPDATE_CHECK=1; '
            'export TRADINGAGENTS_HOME="$HOME/.local/share/okx-demo-research"; '
            'exec timeout 85s "$HOME/.local/opt/okx-tradingagents-v1.0.1/tradingagents" "$@"'
        )
        try:
            forecast = self.result("forecast", key)
            facts = {"交易对": INSTRUMENT, "最近一根已收盘小时线的开盘时间": key,
                     "技术数据": last, "Kronos 预测": forecast["data"] if forecast else None}
            prompt = (
                "你是 BTC/USDT 模拟交易的研究助手。只用以下公开数据，用简体中文简洁写出"
                "当前判断、依据、分歧、主要风险。不要调用外部数据工具，不要编造数据，"
                "没有预测就说明，已收盘价格和预测值要区分。\n"
                + json.dumps(facts, ensure_ascii=False)
            )
            result = subprocess.run(
                ["wsl.exe", "-d", "Ubuntu-24.04", "--exec", "bash", "-c", launcher, "tradingagents",
                 "--model", RESEARCH_MODEL, "--reasoning", "low", "-p", prompt],
                env=env, check=True, capture_output=True, encoding="utf-8", errors="replace", timeout=90,
            )
            report = result.stdout.strip()
            if not report or env["OPENAI_API_KEY"] in report:
                raise ValueError("invalid brief")
            self.save(key, "brief", report)
            message = "中文简报已生成"
        except subprocess.TimeoutExpired:
            message = "研究简报超时，下个小时可重新请求"
        except subprocess.CalledProcessError as exc:
            details = (exc.stderr + exc.stdout).lower()
            if exc.returncode == 124:
                message = "研究简报超时，下个小时可重新请求"
            elif "429" in details or "quota" in details or "billing" in details:
                message = "GPT 配额不足或达到速率限制"
            elif "401" in details or "invalid_api_key" in details:
                message = "OpenAI API Key 无效或权限不足"
            else:
                message = "TradingAgents 调用失败，请检查 CLI、模型权限和网络"
        except (OSError, ValueError, sqlite3.Error):
            message = "TradingAgents 中文简报暂时不可用"
        with self.lock:
            if self.hour == key:
                self.state["brief"] = message


def iso_hour(hour, step):
    return (hour + timedelta(hours=step)).isoformat()


def last_hour():
    now = utc_now().replace(minute=0, second=0, microsecond=0)
    return iso_hour(now, -1)
