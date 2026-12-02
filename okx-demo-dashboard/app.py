from datetime import datetime, timedelta, timezone
from html import escape
from pathlib import Path
from uuid import uuid4

import ccxt
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from demo_strategy import (
    BUY_BUDGET, CASH_RESERVE, CHECK_SECONDS, INSTRUMENT, REFERENCE_CNY_PER_USD,
    STARTING_CASH, strategy,
)
from live_quote import LiveQuote
from okx_reader import (
    DemoCredentials, INSTRUMENTS, OrderUncertain, SITES, account_snapshot,
    cancel_demo_order, closed_candles, find_demo_order, place_demo_limit, problem,
)
from research import Research


PALETTE = {
    "up": "#087B64", "down": "#B43E3D", "ma5": "#166F69", "ma20": "#995019",
    "ink": "#253633", "grid": "#DCDDD4", "paper": "#F6F5EF",
}
SIDES = {"buy": "买入", "sell": "卖出"}
STATES = {"live": "挂单中", "partially_filled": "部分成交", "filled": "已成交",
          "canceled": "已撤单", "mmp_canceled": "已撤单"}
API_ERRORS = (ccxt.BaseError, ValueError, TypeError, KeyError)


def local_time(millis):
    if millis:
        return datetime.fromtimestamp(int(millis) / 1000).strftime("%m-%d %H:%M:%S")
    return "—"


def price_chart(candles, instrument, forecast):
    chart = go.Figure()
    chart.add_candlestick(
        x=candles.index, open=candles["开盘"], high=candles["最高"],
        low=candles["最低"], close=candles["收盘"], name="已收盘小时线",
        increasing_line_color=PALETTE["up"], decreasing_line_color=PALETTE["down"],
    )
    for label, name, color in (("MA5", "5 小时均线", PALETTE["ma5"]), ("MA20", "20 小时均线", PALETTE["ma20"])):
        chart.add_scatter(x=candles.index, y=candles[label], name=name,
                          line={"color": color, "width": 2}, mode="lines")
    if forecast and forecast["hour"] == candles.index[-1].isoformat():
        points = forecast["data"]
        chart.add_scatter(
            x=[candles.index[-1], *(item["timestamp"] for item in points)],
            y=[candles["收盘"].iloc[-1], *(item["predicted"] for item in points)],
            name="Kronos 预测收盘价", line={"color": "#57419B", "width": 2, "dash": "dash"},
            mode="lines+markers", hovertemplate="%{x}<br>预测 %{y:,.2f} U<extra></extra>",
        )
    chart.update_layout(
        height=410, margin={"l": 12, "r": 12, "t": 32, "b": 8},
        paper_bgcolor=PALETTE["paper"], plot_bgcolor=PALETTE["paper"],
        font={"color": PALETTE["ink"]}, legend={"orientation": "h", "y": 1.1},
        uirevision=instrument,
        xaxis={"rangeslider_visible": False, "showgrid": False, "title": "K 线开盘时间（UTC）",
               "tickformat": "%m-%d %H:%M", "hoverformat": "%Y-%m-%d %H:%M UTC"},
        yaxis={"title": instrument.split("-")[1], "gridcolor": PALETTE["grid"], "side": "right"},
    )
    st.plotly_chart(chart, theme=None, width="stretch", config={"displayModeBar": False})


def market_panel(site, instrument, research):
    market_status = st.empty()
    market_status.caption("正在读取 OKX 小时线…")
    try:
        candles = closed_candles(site, instrument)
    except API_ERRORS as exc:
        market_status.error(problem(exc))
        return
    if candles.empty:
        market_status.info("该交易对暂无已收盘小时线，请选择其他现货交易对。")
        return
    latest = candles.iloc[-1]
    quote = instrument.split("-")[1]
    market_status.caption(
        f"OKX 公开行情 · 最近小时线收盘于 {candles.index[-1] + timedelta(hours=1):%Y-%m-%d %H:%M} UTC"
    )
    close_col, ma_col, signal_col = st.columns((1, 1.35, 1))
    close_col.metric("最近收盘价", f'{latest["收盘"]:,.2f} {quote}')
    if pd.notna(latest["MA20"]):
        ma_col.metric("5 小时 / 20 小时均线", f'{latest["MA5"]:,.2f} / {latest["MA20"]:,.2f}')
        signal = "持有" if latest["MA5"] > latest["MA20"] else "空仓"
        signal_col.metric("均线目标", signal)
    else:
        ma_col.metric("5 小时 / 20 小时均线", "样本不足")
        signal_col.metric("均线目标", "等待 20 根小时线")
    forecast = research.result("forecast") if instrument == INSTRUMENT else None
    price_chart(candles, instrument, forecast)


@st.cache_resource
def live_data(site):
    return LiveQuote(site, INSTRUMENT), Research(site)


def account_panel(site, instrument):
    st.subheader("OKX 模拟账户")
    st.caption(f"这里显示交易所整户余额与所选交易对的订单。{STARTING_CASH:f} U 练习账本见「策略总览」。")
    credentials = st.session_state.get("demo_credentials")
    if credentials is None:
        st.info("在侧栏填入 OKX 模拟盘的 API 凭证，即可查看余额、挂单和成交。")
        return

    account_status = st.empty()
    account_status.caption("正在核对模拟账户…")
    try:
        assets, orders, fills = account_snapshot(site, credentials, instrument)
    except API_ERRORS as exc:
        account_status.error(problem(exc))
        return
    account_status.success(f"OKX 模拟盘已连接 · 本机时间 {datetime.now():%H:%M:%S}")
    base, quote = instrument.split("-")
    by_currency = {asset["ccy"]: asset for asset in assets}
    base_asset = by_currency.get(base, {})
    quote_asset = by_currency.get(quote, {})
    held, available = st.columns(2)
    held.metric(f"整户持有 {base}", base_asset.get("cashBal") or "0")
    available.metric(f"整户可用 {quote}", quote_asset.get("availBal") or "0")

    with st.expander("交易账户资产", expanded=False):
        if assets:
            st.dataframe([{
                "币种": a["ccy"], "余额": a.get("cashBal", ""),
                "可用": a.get("availBal", ""), "冻结": a.get("frozenBal", ""),
            } for a in assets], hide_index=True, width="stretch")
        else:
            st.caption("交易账户暂无资产明细。")
    orders_tab, fills_tab = st.tabs([f"挂单 · {len(orders)}", f"近期成交 · {len(fills)}"])
    with orders_tab:
        if orders:
            st.dataframe([{
                "订单号": o.get("ordId", ""), "方向": SIDES.get(o.get("side"), o.get("side")),
                "价格": o.get("px", ""), "委托量": o.get("sz", ""),
                "已成交": o.get("accFillSz", ""),
                "状态": STATES.get(o.get("state"), o.get("state")),
                "本机时间": local_time(o.get("cTime")),
            } for o in orders], hide_index=True, width="stretch")
        else:
            st.caption(f"{instrument} 当前没有挂单。")
    with fills_tab:
        if fills:
            st.dataframe([{
                "订单号": f.get("ordId", ""), "方向": SIDES.get(f.get("side"), f.get("side")),
                "成交价": f.get("fillPx", ""), "成交量": f.get("fillSz", ""),
                "手续费": f'{f.get("fee", "")} {f.get("feeCcy", "")}'.strip(),
                "本机时间": local_time(f.get("fillTime") or f.get("ts")),
            } for f in fills], hide_index=True, width="stretch")
        else:
            st.caption(f"{instrument} 暂无近期成交记录。")


@st.fragment(run_every=2)
def strategy_panel(site, credentials, live):
    status = strategy.snapshot(site, credentials) if credentials else {
        "active": False, "owned": False, "orders": [], "message": "连接模拟账户后即可启动。"
    }
    summary = st.empty()
    if credentials:
        run_col, stop_col, _ = st.columns((1, 1, 2))
        if run_col.button("启动自动策略", type="primary", disabled=status["active"], width="stretch"):
            try:
                with st.spinner("正在核对 OKX 模拟盘交易权限…"):
                    strategy.start(site, credentials)
            except API_ERRORS as exc:
                st.error(problem(exc))
            status = strategy.snapshot(site, credentials)
        if stop_col.button("暂停自动策略", disabled=not status["active"] or not status["owned"], width="stretch"):
            strategy.stop(site, credentials)
            status = strategy.snapshot(site, credentials)

    active = status["active"] and not status.get("stopping")
    if active:
        state = "运行中" if status["owned"] else "另一会话运行中"
    elif status["active"]:
        state = "正在暂停"
    else:
        state = "已暂停或未启动" if credentials else "未连接账户"
    signal = status.get("signal")
    title = {"空仓": "信号偏弱，目标空仓", "持有": "信号偏强，目标持有 BTC"}.get(signal, "等待策略信号")
    if signal:
        comparison = "高于" if signal == "持有" else "未高于"
        rationale = (f"5 小时均线 {status['ma5']:,.2f} U {comparison} "
                     f"20 小时均线 {status['ma20']:,.2f} U。")
    else:
        rationale = "启动后比较最近 5 小时和 20 小时的平均收盘价。"
    btc, cash, close = status.get("btc"), status.get("cash"), status.get("close")
    quote = live.snapshot()
    fresh = quote is not None and quote.fresh
    valuation = quote.price if fresh else close
    equity = None if cash is None or (btc and valuation is None) else cash + (btc * valuation if btc else 0)
    pnl = f"{equity - STARTING_CASH:+,.2f} U" if equity is not None else "—"
    price_source = "等待行情"
    if quote:
        price_source = ("WebSocket 推送" if quote.source == "WebSocket" else "REST 轮询") if fresh else "行情延迟"
        price_source += f" · {quote.timestamp:%H:%M:%S} UTC"
    valuation_label = "最新成交价" if fresh else "最近已收盘小时线"
    clock = f'最近检查 {status["checked"]}' if status.get("checked") else f"运行时每 {CHECK_SECONDS} 秒检查"
    candle = f"，使用 {candle_label(status['candle'])}" if status.get("candle") and signal else ""
    next_hour = datetime.now(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    position = "—" if btc is None else (f"{btc:.8f} BTC" if btc else "0 BTC")
    summary.html(f"""
    <section class="strategy-brief" aria-labelledby="strategy-title" lang="zh-CN">
      <div class="strategy-decision">
        <p class="engine-state" data-active="{str(active).lower()}">{state}</p>
        <h2 id="strategy-title">{title}</h2>
        <p>{rationale}</p>
        <p class="action-note">{escape(status["message"])}</p>
        <p class="strategy-time">{clock}{candle}</p>
        <p class="strategy-time">下一根小时线在 <time datetime="{next_hour.isoformat()}">{next_hour:%m-%d %H:%M} UTC</time> 收盘</p>
      </div>
      <div class="strategy-ledger">
        <h3>策略账本</h3>
        <dl>
          <div><dt>起始本金</dt><dd>{money(STARTING_CASH)}</dd></div>
          <div><dt>账面现金</dt><dd>{money(cash)}</dd></div>
          <div><dt>策略持有</dt><dd>{position}</dd></div>
          <div><dt>BTC 最新成交价</dt><dd>{money(quote.price if quote else None)}</dd></div>
          <div><dt>策略净值</dt><dd>{money(equity)}</dd></div>
          <div><dt>策略盈亏</dt><dd>{pnl}</dd></div>
        </dl>
        <p>{price_source}</p>
        <p>净值 = 账面现金 + 策略 BTC 按{valuation_label}估算的价值。</p>
      </div>
    </section>
    """)
    st.subheader("最近自动订单")
    if status["orders"]:
        latest = status["orders"][0]
        description = STATES.get(latest["status"], latest["status"])
        st.write(f"最近一笔为**{SIDES[latest['side']]}**，状态**{description}**，"
                 f"已成交 **{latest['filled']} BTC**。")
        with st.expander("查看自动订单明细"):
            st.dataframe([{
                "信号周期": candle_label(o["candle"]), "方向": SIDES[o["side"]],
                "委托量": f'{o["requested"]} {"USDT" if o["side"] == "buy" else "BTC"}',
                "状态": STATES.get(o["status"], o["status"]),
                "累计成交 BTC": o["filled"], "成交均价": o["avg_price"],
                "OKX 订单号": o["order_id"], "客户端订单号": o["client_id"],
            } for o in status["orders"]], hide_index=True, width="stretch")
    elif status["owned"]:
        st.write("策略还没有提交过订单。")
    else:
        st.write("启动策略后可查看这个模拟账户的自动订单记录。")


def money(amount):
    return "—" if amount is None else f"{amount:,.2f} U"


def candle_label(key):
    if key.startswith("1H:"):
        start = datetime.fromisoformat(key[3:])
        return f"{start:%Y-%m-%d %H:%M}–{start + timedelta(hours=1):%H:%M} UTC 小时线"
    return f"{key} UTC 日线"


@st.fragment(run_every=5)
def research_panel(research):
    st.subheader("AI 研究观察")
    st.caption("Kronos 预测与 GPT 简报供对照。自动策略依据已收盘的 1 小时均线买卖。")
    hour, state = research.snapshot()
    st.markdown("### Kronos 四小时走势预测")
    st.write(state["forecast"])
    if forecast := research.result("forecast"):
        generated = datetime.fromisoformat(forecast["created"])
        st.caption(f"预测生成于 {generated:%m-%d %H:%M:%S} UTC。"
                   + ("以下为最近一轮可用预测。" if forecast["hour"] != hour else ""))
        forecast_points(forecast)
        evaluated = research.result("forecast", evaluated=True)
        if evaluated and evaluated["hour"] != forecast["hour"]:
            with st.expander("查看上一次预测与实际收盘的对照"):
                forecast_points(evaluated)
    st.markdown("### TradingAgents 中文研究简报")
    if st.button("生成研究简报", disabled=not hour or state["brief"] == "正在生成中文简报"):
        research.request_brief()
    _, state = research.snapshot()
    st.html(f'<p role="status">{escape(state["brief"])}</p>')
    if report := research.result("brief"):
        generated = datetime.fromisoformat(report["created"])
        with st.expander(f"阅读简报 · {generated:%m-%d %H:%M} UTC", expanded=True):
            st.markdown(report["data"])


def forecast_points(forecast):
    for point in forecast["data"]:
        end = datetime.fromisoformat(point["timestamp"]) + timedelta(hours=1)
        actual = point.get("actual")
        result = "待收盘核对" if actual is None else (
            f"实际收盘 {money(actual)}，误差 {point['predicted'] - actual:+,.2f} U"
        )
        st.write(f"**{end:%m-%d %H:%M} UTC 收盘** · 预测 {money(point['predicted'])} · {result}")


def strategy_rules():
    st.subheader("策略怎么做决定")
    st.write(
        f"按美联储公布的 2026 年 11 月平均汇率估算，¥1,000 ÷ {REFERENCE_CNY_PER_USD:f} "
        f"≈ {1000 / REFERENCE_CNY_PER_USD:.2f} U，练习账本取整为 **{STARTING_CASH:f} U**。"
        "U 是 USDT 的简称，这里按 1 U 约等于 1 美元估算。"
    )
    st.write(
        f"1. **等小时线收盘。** 5 小时均线高于 20 小时均线且策略没有可交易持仓时，"
        f"用 **{BUY_BUDGET:f} U** 买 BTC 现货，占初始本金 {BUY_BUDGET / STARTING_CASH:.0%}。"
        "已有可交易的策略持仓时继续持有。\n"
        "2. **趋势转弱就卖。** 5 小时均线不高于 20 小时均线时，卖出策略可卖的 BTC。"
        "这个账户原本已有的 BTC 保留在整户账户里。\n"
        f"3. **留出现金。** 买入前预留 **{CASH_RESERVE:f} U** 现金和费用缓冲。"
        "只做现货，每根小时线最多提交一笔自动单。"
    )
    st.caption(
        f"后台每 {CHECK_SECONDS} 秒检查一次，同一根已收盘小时线的信号不会随盘中价格变化。"
        "均线会比价格变化慢，这版按均线退出，未设盘中止损。"
    )


def order_panel(site, instrument, credentials):
    base, quote = instrument.split("-")
    states = st.session_state.setdefault("demo_order_states", {})
    state = states.setdefault(instrument, {})
    with st.expander(f"模拟现货交易 · {instrument}", expanded=True):
        with st.form(f"limit:{instrument}", clear_on_submit=True):
            direction, pricing, sizing = st.columns((1, 1.3, 1.3))
            side = direction.selectbox("方向", list(SIDES), format_func=SIDES.get)
            price = pricing.text_input(f"限价（{quote}）")
            amount = sizing.text_input(f"数量（{base}）")
            submitted = st.form_submit_button(
                "提交模拟限价单", type="primary", disabled=bool(state.get("pending")),
            )
        if submitted and not state.get("pending"):
            client_id = "D" + uuid4().hex[:31]
            state.pop("details", None)
            try:
                with st.spinner("正在提交模拟限价单…"):
                    order_id = place_demo_limit(site, credentials, instrument, side, price, amount, client_id)
                state.update(reference=order_id, message="OKX 已受理。点击查单确认实际成交。", level="success")
            except OrderUncertain as exc:
                state.update(reference=client_id, pending=client_id, message=problem(exc), level="warning")
            except API_ERRORS as exc:
                state.update(message=problem(exc), level="error")
            st.rerun()
        if message := state.get("message"):
            {"success": st.success, "warning": st.warning, "error": st.error}[state["level"]](message)
        if waiting := state.get("pending"):
            st.caption(f"待核对的客户端订单号 {waiting}。查到这笔订单后可继续下单。")
        reference = state.get("reference", "")
        with st.form(f"lookup:{instrument}:{reference}"):
            identifier = st.text_input("订单号或客户端订单号", value=reference)
            query_col, cancel_col = st.columns(2)
            query = query_col.form_submit_button("查单")
            cancel = cancel_col.form_submit_button("撤销该订单")
        if query or cancel:
            identifier = identifier.strip()
            state.pop("details", None)
            try:
                if cancel:
                    with st.spinner("正在请求撤单…"):
                        cancel_demo_order(site, credentials, instrument, identifier)
                    state.update(message="OKX 已受理撤单请求。请查单确认最终状态。", level="success")
                else:
                    with st.spinner("正在查询订单…"):
                        detail = find_demo_order(site, credentials, instrument, identifier)
                    if state.get("pending") == detail.get("clOrdId"):
                        state.pop("pending", None)
                    state.update(details=detail, message="已读取 OKX 订单状态。", level="success")
                state["reference"] = identifier
            except OrderUncertain as exc:
                state.update(reference=identifier, message=problem(exc), level="warning")
            except API_ERRORS as exc:
                state.update(message=problem(exc), level="error")
            st.rerun()
        if detail := state.get("details"):
            status = STATES.get(detail.get("state"), detail.get("state", "未知"))
            st.write(f'订单 **{detail.get("ordId", "—")}** · {status} · '
                     f'已成交 **{detail.get("accFillSz") or "0"} / {detail.get("sz", "—")} {base}**')


st.set_page_config(page_title="OKX 模拟盘", layout="wide")

with st.sidebar:
    st.header("账户连接")
    site = st.selectbox("OKX 账号所属站点", list(SITES))
    if st.session_state.get("demo_site") != site:
        if previous_credentials := st.session_state.get("demo_credentials"):
            strategy.stop(st.session_state.demo_site, previous_credentials)
        st.session_state.pop("demo_credentials", None)
        st.session_state.pop("demo_order_states", None)
        st.session_state.pop("credential_error", None)
        st.session_state.demo_site = site
    if st.session_state.get("demo_credentials") is None:
        with st.form("demo_key", clear_on_submit=True):
            st.caption("在 OKX 模拟盘创建 Key。查账户需要读取权限，下单需要交易权限。")
            st.caption("凭证仅保存在当前会话。")
            key = st.text_input("Demo API Key", type="password")
            secret = st.text_input("Secret Key", type="password")
            passphrase = st.text_input("创建密钥时设置的 Passphrase", type="password")
            if st.form_submit_button("连接模拟盘", type="primary", width="stretch"):
                fields = [key.strip(), secret.strip(), passphrase.strip()]
                if all(fields):
                    st.session_state.demo_credentials = DemoCredentials(*fields)
                    st.session_state.pop("credential_error", None)
                    st.rerun()
                st.session_state.credential_error = "请填齐三个字段。"
        if error := st.session_state.get("credential_error"):
            st.error(error)
    else:
        st.caption("当前会话已填写 Demo 凭证。账户连接状态见正文。")
        if st.button("断开账户", width="stretch"):
            strategy.stop(site, st.session_state.demo_credentials)
            st.session_state.pop("demo_credentials", None)
            st.session_state.pop("demo_order_states", None)
            st.rerun()
    st.divider()
    auto = st.toggle("每 30 秒刷新行情与账户", value=True)

st.html(Path(__file__).with_name("dashboard.css"))
st.html("""
<header class="dashboard-heading" lang="zh-CN">
  <h1>量化模拟交易</h1>
  <p>OKX 模拟盘 <span aria-hidden="true">/</span> 比特币现货 · 1 小时自动策略</p>
</header>
""")
overview, market, account = st.tabs(["策略总览", "行情图", "账户与手动交易"])
credentials = st.session_state.get("demo_credentials")
live, research = live_data(site)

with overview:
    strategy_panel(site, credentials, live)
    st.divider()
    research_panel(research)
    st.divider()
    strategy_rules()

with market:
    instrument = st.selectbox("查看现货交易对", INSTRUMENTS)


@st.fragment(run_every=30 if auto else None)
def market_view():
    market_panel(site, instrument, research)


@st.fragment(run_every=30 if auto else None)
def account_view():
    account_panel(site, instrument)
    st.caption(f"最近刷新 {datetime.now(timezone.utc):%H:%M:%S} UTC")


with market:
    market_view()
with account:
    st.caption(f"当前查看 {instrument}。可在「行情图」切换交易对。")
    st.button("刷新行情与账户")
    account_view()
    if credentials:
        order_panel(site, instrument, credentials)
