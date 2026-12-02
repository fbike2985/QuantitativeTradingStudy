# OKX 模拟盘面板

本机 OKX 模拟盘面板。「策略总览」展示实时行情、自动策略原因、练习账本、自动订单和 AI 研究。「行情图」可看已收盘小时线、均线和 Kronos 预测。「账户与手动交易」可查整户余额、挂单和成交，练习限价下单、查单和撤单。

## 启动

在本目录运行 `uv venv --python 3.11` 和 `uv pip install --python .venv/Scripts/python.exe -r requirements.txt` 初始化依赖。随后运行 `.\.venv\Scripts\python.exe -m streamlit run app.py`，打开 [本机面板](http://127.0.0.1:8512)。

## 连接模拟账户

1. 到 OKX 的「交易 → 模拟交易 → 个人中心 → 创建模拟盘 API Key」。查看账户选读取。要下单再加交易权限，提现权限留空。
2. 在本机面板选择账号所属站点，填入 Key、Secret 和创建时设置的 Passphrase。
3. 点击「连接模拟盘」，与官方模拟盘核对现货余额、挂单和成交。凭证留在当前 Streamlit 会话，断开或结束会话后需要重新输入。

## 第一笔模拟单

在「模拟现货交易」中选择方向，填写每单位价格和币数量，点击「提交模拟限价单」。收到订单号后点击「查单」。若订单仍有未成交部分，可以点击「撤销该订单」并再次查单确认最终状态。若下单超时，面板会显示客户端订单号，先用它查原单。

## 自动策略

按美联储 2026 年 11 月平均汇率 6.6683 CNY/USD，以及约 1 USDT/USD 的换算，¥1,000 约等于 149.96 U。策略练习本金取整为 150 U，使用 OKX 模拟账户可用余额完成模拟订单。

「启动自动策略」后，后台每 30 秒检查 BTC-USDT 最新已收盘 UTC 小时线。5 小时均线高于 20 小时均线且没有可交易持仓时，以一笔 45 U 的委托建仓。买入前校验账面现金可以预留 100 U 和 1 U 费用缓冲。已有可交易持仓时继续持有，5 小时均线不高于 20 小时均线时卖出可交易的策略持仓。首次启动时记录账户原有 BTC 的余额作为保护底线。盘中报价只用于监控，交易等小时线收盘。

账面现金以 150 U 起算，用 OKX 的累计成交数量、均价和手续费估算现金变化。策略净值为账面现金加策略 BTC 的实时估值，报价延迟时按最近已收盘小时线估值。策略盈亏为净值减初始本金。整户余额和手动订单在「账户与手动交易」查看。

自动订单记录保存在本机 `.runtime/demo-strategy.sqlite3`。先记下客户端订单号，再提交 OKX，同一账户每根已收盘小时线最多记录一笔自动订单。下单超时会查原单，部分成交按实际成交量记账。历史日线订单保留，旧订单结果未明时会继续查单。

关闭面板标签页后，后台策略会随本机进程继续运行。点击「暂停自动策略」或「断开账户」可停止下一次检查。若本机程序重启，需要重新连接并启动策略，历史自动订单仍可继续核对。

全球站 BTC 最新报价使用模拟盘公开 WebSocket，断线时每 5 秒轮询。欧洲站和美国站沿用各自的 REST 轮询。页面约每 2 秒读取报价缓存，行情图与账户按 30 秒刷新。当前电脑的系统代理由 HTTP 客户端自动读取。

## AI 研究

Kronos 使用最近 120 根已收盘 BTC/USDT 小时 K 线，在独立 Python 3.11 环境用 CPU 预测未来 4 根收盘价。真实价格在相应 K 线收盘后写入研究记录。图表与简报仅用于研究观察。

- [Kronos 源码](https://github.com/shiyu-coder/Kronos)放在 `.runtime/kronos-source`，本机使用提交 `67b630e67f6a18c9e9be918d9b4337c960db1e9a`。在 `.runtime/kronos-venv` 安装 CPU 版 PyTorch 2.9.1、NumPy 1.26.4、Pandas 2.2.2，以及上游列出的 einops、huggingface_hub、safetensors、tqdm。首次启动自动下载 Kronos-small 与 tokenizer。
- [TradingAgents](https://github.com/TauricResearch/TradingAgents) 在 Ubuntu-24.04 WSL 中使用发布版 1.0.1 二进制，路径为 `~/.local/opt/okx-tradingagents-v1.0.1/tradingagents`。新 OpenAI Key 通过启动面板的 PowerShell 后端进程环境变量 `OPENAI_API_KEY` 提供，例如先运行 `$env:OPENAI_API_KEY = Read-Host 'OpenAI API Key' -MaskInput`，再从同一终端启动面板。点击「生成研究简报」才调用 GPT，同一根小时线复用简报。

[OKX 模拟交易官方说明](https://www.okx.com/zh-hans/help/how-to-use-demo-trading) · [OKX API FAQ](https://www.okx.com/zh-hans/help/api-faq)
