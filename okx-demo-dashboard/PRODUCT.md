# 产品

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Python、CCXT 和 Streamlit。本机网页，沿用当前会话已确定的第一版方案。

## Users

刚完成量化入门八章的个人学习者，在 Windows 浏览器观察行情，在 OKX 手机模拟盘和本机面板之间核对数据。

## Product Purpose

先跑通 OKX 日线和 MA5、MA20，再读回同一个 OKX Demo 账户的现货资产、挂单和成交。

## Capabilities and Constraints

- 单一现货交易对，默认 BTC-USDT。信号只使用已收盘 K 线。
- 支持只读监控、手动现货限价单与 BTC-USDT 自动双均线。凭证在内存中，自动订单和策略持仓在本机记账。
- 市场信息、策略目标和账户状态各自标注来源与更新时间。

## Product Principles

- 对得上 OKX 官方模拟账户的数据。
- 让学习者看见信号是如何计算出来的。
- 连接失败和账户未连接是不同的状态。
