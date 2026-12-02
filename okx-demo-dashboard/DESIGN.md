---
colors:
  primary: "#17665B"
  paper: "#FAF9F5"
  secondarySurface: "#EEEEE6"
  text: "#182B2A"
  decisionSurface: "#142D28"
  ledgerSurface: "#1D3933"
  ledgerAccent: "#8BE5C2"
  captionText: "#50625B"
  decisionText: "#F2F8F4"
  decisionMutedText: "#C9DCD2"
  inactiveState: "#A8B7B0"
  activeState: "#70DBB2"
  actionText: "#FFFFFF"
  ledgerDivider: "#416259"
  forecast: "#57419B"
  shortAverage: "#166F69"
  longAverage: "#995019"
  priceUp: "#087B64"
  priceDown: "#B43E3D"
---

## Overview

面板首先回答策略是否在运行、为什么交易或等待，以及策略实际持有多少。保留 Streamlit 标准交互组件。

## Colors

浅纸色承载操作区，深青底上用浅字展示策略决策及账本，薄荷色标记运行和净值。青色、赭色对应 5 日和 20 日均线。图例与文字共同说明行情。

## Typography

标题随视口调整大小，优先使用本机中文字体。账本数字等宽对齐并带明确单位。

## Layout

侧栏承载账户连接和刷新频率。策略总览先展示小时线决策与实时账本，再展示控制、最近订单、AI 研究和策略规则。行情、整户余额和手动单由标签页访问。策略结论和账本在窄屏上依次纵向排列。

## Components

凭证输入使用密码控件。账户连接反馈放在账户区，行情失败反馈放在价格图的位置。下单和订单管理沿用原生表单，在交易区单独呈现结果。

实时数值使用有标签的描述列表，报价来源和时间以文字显示。中文简报生成状态使用状态区播报，避开高频报价。原生按钮和链接保有可见的键盘焦点。Kronos 使用虚线、图例和同页可读文本区分预测和实际收盘。

后续修改网页交互时参考 [Modern Web Guidance](https://github.com/GoogleChrome/modern-web-guidance-src) 的无障碍和响应式布局指导。
