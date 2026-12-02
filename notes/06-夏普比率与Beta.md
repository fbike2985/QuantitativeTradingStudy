# 第 6 章 · 夏普比率与 Beta

**第二期第 2 节｜风险与组合管理**

**一句话：夏普比率问「每承担一单位波动，多赚了多少」。Beta 问「大盘一动，这只股票通常跟着动多大」。** 第五章的波动率看资产自己有多颠，本章用两把尺子分别比较收益与波动、股票与大盘。

## 夏普比率 · 多赚的钱值不值这份波动？

先设一条低风险的参照线，课程用 **4% 的年化无风险利率**作演示。例如投资回报 12%，比 4% 的参照多 8 个百分点，这 8 个百分点叫**超额收益**。再除以同一时间尺度下的波动率：

$$
S\approx\frac{R_{\text{年化}}-R_{f,\text{年化}}}{\sigma_{\text{年化}}}
$$

- **A**：年化收益 12%，年化波动 8%。先扣掉 4%，再除以 8%，夏普约 **1.00**。
- **B**：年化收益 18%，年化波动 28%。先扣掉 4%，再除以 28%，夏普约 **0.50**。

B 的收益更高，A 每承担一单位波动赚到的超额收益更多。**夏普是比值，1.00 不写成 100%。** 夏普为负意味着样本里平均收益低于所选低风险参照，资产本身仍可能小幅赚钱。波动率为零时，夏普通常不计算。

### 日线数据怎么算？

和第五章一样，用 $r_t$ 表示第 $t$ 天的日收益率。把假设的年化无风险利率换算成每天的 $r_{f,d}$，每天扣掉它，得到日超额收益 $e_t$。对日超额收益求平均和样本标准差，再按美股约 252 个交易日作常见年化：

$$
r_{f,d}=(1+R_{f,\text{年化}})^{1/252}-1,\qquad
e_t=r_t-r_{f,d},\qquad
S_{\text{年化}}\approx\sqrt{252}\frac{\bar e}{\operatorname{std}(e)}
$$

$\bar e$ 就是把每天的超额收益加起来再除以天数。固定的无风险日利率只挪动收益率的平均值，标准差不变。原课代码用平均日收益做复利外推，再套年化公式。下方代码用「日超额收益 → 年化」的口径，两种结果可能不同。对比标的时统一日期范围、无风险利率和算法。历史夏普也可能被少数极端交易日影响。

## Beta · 大盘一动，它跟多少？

以 **SPY**（跟踪标普 500 的 ETF）代表大盘。把股票和 SPY 的日收益按日期配对，用**协方差**看它们怎么一起动，再除以**大盘自身的方差**：

$$
\beta=\frac{\operatorname{Cov}(r_{\text{股票}},r_{\text{大盘}})}
{\operatorname{Var}(r_{\text{大盘}})}
$$

协方差可以理解成「股票和大盘各自离平均值有多远，方向是不是经常一致」。两者都高于各自平均，或都低于各自平均，它们的偏差相乘都为正。只把大盘自己的偏差平方，就得到用于计算大盘方差的那组数。

**拿三天手算。** 大盘收益是 **−1%、0%、+1%**，股票是 **−1.5%、0%、+1.5%**。两组平均都为零。协方差的分子用百分点代入是 $1.5+0+1.5=3$，大盘方差的分子是 $1+0+1=2$。两边都除以 $n-1=2$，所以 Beta 就是 $3/2=1.5$。现实里这是根据一段历史估出的平均关系，单日会偏离。

- **β = 1.5**：大盘每涨跌 1 个百分点，股票中和大盘一同变动的部分约涨跌 1.5 个百分点。
- **β = 0.5**：对选定大盘的反应约为一半，它仍可能因为公司自身消息剧烈涨跌。
- **β 接近 0**：与这个大盘的线性联动弱。**β 为负**：历史上平均呈反向联动。换一个大盘基准或日期区间，Beta 可能改变。

## 图上先看什么？

**风险收益散点图**的横轴是年化波动率，越往右越颠。纵轴是所选的年化收益指标，越往上样本收益越高。图上两只股票即使处在同样位置，也可能有不同的 Beta。读收益分布时，可以顺手对照平均值和中位数。比如三天是 0%、1%、20%，平均是 7%，中位数只有 1%，一下就能看出平均值受大涨影响。

## 动手 · 比较 JPM 和 NVDA

这段代码沿用前几章的 `yfinance`，用相同交易日对齐 JPM、NVDA 与 SPY，并排除纽约当日。4% 是课堂假设。Beta 最接近 1 的，表示估出来的反应幅度更接近 SPY。要看每日走势是否贴得紧，可以再查看相关系数。

```python
import numpy as np
import pandas as pd
import yfinance as yf

symbols = ["JPM", "NVDA", "SPY"]
prices = yf.download(
    symbols, period="2y", auto_adjust=True, progress=False,
)["Close"].reindex(columns=symbols).sort_index()
today_ny = pd.Timestamp.now(tz="America/New_York").date()
prices = prices.loc[prices.index.date < today_ny]
if len(prices) < 3 or prices.isna().any().any():
    raise RuntimeError("共同交易日数据不足或有缺失，请重试下载。")

returns = prices.pct_change(fill_method=None).iloc[1:]
market = returns["SPY"]
market_var = market.var()
if market_var == 0:
    raise ValueError("样本内 SPY 的收益没有波动，无法计算 Beta。")

daily_rf = 1.04 ** (1 / 252) - 1
excess = returns - daily_rf
excess_std = excess.std()
result = pd.DataFrame({
    "年化夏普": np.sqrt(252) * excess.mean() / excess_std.where(excess_std > 0),
    "相对 SPY 的 Beta": returns.cov()["SPY"] / market_var,
})
print(f"样本期：{prices.index[0]:%Y-%m-%d} 至 {prices.index[-1]:%Y-%m-%d}")
print(result.round(2).to_string())
```

**练习。** 把 `2y` 改成 `1y`，看看夏普排序和 Beta 是否变了。用一句话分别回答「谁的历史收益更值这份波动」和「谁对 SPY 更敏感」。

[上一章 · 理解波动率](05-理解波动率.md) · [Datawhale 第二期第 2 节 Notebook](https://github.com/datawhalechina/quant-for-beginners/blob/main/notebooks/phase2_intro/02_%E5%A4%8F%E6%99%AE%E6%AF%94%E7%8E%87%E4%B8%8EBeta.ipynb)
