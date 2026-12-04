# OKX 模拟盘量化控制台 (v2.0)

基于 **FastAPI + React + ECharts** 构建的本机 OKX 模拟盘量化交易控制台，运行于 `http://127.0.0.1:8512`。

## 核心模块

1. **模拟盘全景**：总权益（USD 折算）、可用 USDT 现金、持仓环形占比图与明细表、当前挂单（支持一键撤单）、近期成交记录，以及快捷市价/限价模拟现货下单。
2. **行情与信号图**：顶部「白话行情解读卡片」、北京时间（UTC+8）轴、**极简折线 / 专业蜡烛图一键切换**、图上醒目标注历史买卖点（`▲ 买` / `▼ 卖`），联动成交量与 RSI/MACD 副图，并附带「看图小课堂」。
3. **策略工坊与回测**：内置 **4 套可调参策略**（双均线 MA/EMA、RSI 超买超卖、布林带均值回归、MACD 趋势动量），支持**止盈 / 止损 / 仓位与最大持仓风控**、**一键历史回测**（策略净值 vs 买入持有对比、水下回撤图、胜率、最大回撤、夏普比率、逐笔成交明细）以及**模拟盘自动策略启停**。
4. **AI 研究助手**：保留 Kronos-small 未来 4 小时收盘预测与 WSL TradingAgents 中文研究简报，仅用于辅助研究观察。

## 快速启动

```powershell
# 方式一：一键启动脚本（自动清理 8512 旧进程并启动服务）
powershell -ExecutionPolicy Bypass -File .\start.ps1

# 方式二：直接运行 FastAPI 后端
.\.venv\Scripts\python.exe server.py
```

随后在浏览器打开：[http://127.0.0.1:8512](http://127.0.0.1:8512)。

## 连接模拟盘账户与安全说明

1. 在 OKX 网页版进入「交易 → 模拟交易 → 个人中心 → 创建模拟盘 API Key」（仅勾选「读取」和「交易」，**不要**勾选提现权限）。
2. 点击页面右上角「连接模拟盘」填入站点、Key、Secret 和 Passphrase，校验通过后自动保存到本机 `.env`（已被 `.gitignore` 忽略，不会提交到 GitHub）。
3. 后端强制启用 `set_sandbox_mode(True)` 与 `x-simulated-trading: 1` 校验，并拒绝带提现权限的 Key；前端接口仅返回脱敏掩码，绝不回传明文 Secret 或 Passphrase。

## 开发与测试

```powershell
# 运行后端单元测试与 API 冒烟测试
.\.venv\Scripts\python.exe -m pytest tests -v

# 重新构建前端静态资源 (web/dist)
cd web
npm install
npm run build
```
