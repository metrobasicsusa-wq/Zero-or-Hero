# 黑盒实验台：our-signals

想知道什么：把我们自己的信号（主账户的动量筛选、大盘在不在 200 日线上、侦察的熊市读数）给一个不知道我们是谁的投资者看，它会不会做得比不看更好、比照着信号机械地买更好？对照组用 persona-weekly 的 A（同样的规矩、同一段、同样每周）。

窗口 2026-07-01 → 2026-11-27，每 5 个交易日决定一次（21 次），本金 $500；config 指纹 ebabe4126c21。规矩见同目录 README.md。只是演算，不下单。

## 怎么读（跑完以后写的）

1. **看了我们的信号，反而比不看差。** 中位数 −6.7%，对照组 persona-weekly 的 A（同样的规矩、同一段、不看信号）是 −1.4%；5 遍全输一直拿 SPY（−2.1%），A 有 3 遍赢；每次决定对池子平均的超额 −0.01%（赚的 53%），A 是 +0.33%（59%）。S 最好的一遍（−5.5%）和 A 最差的一遍（−5.8%）差不多，两组几乎不重叠。但这只是同一段 5 个月、同一次回调，只当线索。
2. **比「照着动量筛选机械地买」（−21.1%）好得多，是因为它基本没照着买。** 平均只有 16% 的钱放在筛选出来的名字上（A 不看信号也有 9%），其余还是低波动的股票和 SPY。它少亏是因为没听信号，不是用好了信号。
3. **信号把它往动量股拉了一点，拉错了时候。** 7–10 月它放在筛选名字上的是 10–18%（A 是 0–8%），正是 10–11 月回调最深的高波动股；到 11 月筛选出来的名字已经换成防守股，两组都放了三成左右。大盘跌破 200 日线那一次（11-20），它把 SPY 整个卖掉、留三成现金。
4. **风险差不多，结果更差。** 年化波动 12%、对 SPY 贝塔 0.39，和 A（11%、0.27）、「低波动随机」（14%、0.39，中位数 0.0%）同一档；同样的风险下，它比两者都差。
5. **防偷看**：105 次决定里猜中年份 0%（这一段在它的知识截止之后）。
6. **合起来**：在这一段，把我们的动量筛选、200 日线、熊市读数给一个不认识我们的投资者看，没有帮它，听得越多越亏——因为这一段动量筛选本身是亏的（−21%）。这不说明信号在别的行情里没用；动量规则本身的长期检验看主账户的回测，不在这里。

## 每组

| 组 | 遍数（跑完 / 中断） | 最差 | 中位数 | 最好 | 年化波动（中位） | 对 SPY 贝塔（中位） | 跑赢 SPY | 每次决定的超额（平均 / 赚的比例） | 答不上来 |
|---|---|---|---|---|---|---|---|---|---|
| S 看我们的信号 | 5 / 0 | -9.5% | -6.7% | -5.5% | 12% | 0.39 | 0 | -0.01% / 53% | 0 |

## 对照（同一段、同样的成交和成本）

| 对照 | 次数 | 10 分位 | 中位数 | 90 分位 | 年化波动（中位） | 对 SPY 贝塔（中位） |
|---|---|---|---|---|---|---|
| 照着动量筛选机械地买 | 1 | -21.1% | -21.1% | -21.1% | 32% | 1.08 |
| 一直拿 SPY | 1 | -2.1% | -2.1% | -2.1% | 17% | 1.00 |
| 池子平分 | 1 | -6.9% | -6.9% | -6.9% | 27% | 1.47 |
| 动量前 5 | 1 | -31.5% | -31.5% | -31.5% | 85% | 3.15 |
| 随机挑 5 只 | 200 | -24.1% | -12.6% | +4.4% | 35% | 1.45 |
| 高波动随机 5 只 | 200 | -43.4% | -29.7% | -13.0% | 67% | 2.89 |
| 低波动随机 5 只 | 200 | -6.8% | -0.0% | +7.6% | 14% | 0.39 |

## 每次决定对池子平均的超额（每次当一笔）

每 $1 的平均收益；去掉最好 3 笔、中位数、各年份、最近 3 个月、买卖再各多 5% 成本，看平均数是不是靠几笔大赚、过去的年份或便宜的成交撑起来的。

| 情况 | 笔数 | 平均 | 去掉最好 3 笔 | 中位数 | 赚钱比例 | 各年份 | 最近 3 个月 | 多付成本后 | 提醒 |
|---|---|---|---|---|---|---|---|---|---|
| S 看我们的信号 | 105 | -0% | -0% | +0% | 53% | 2026 -0%（105） | +0%（70） | -0% | — |


防偷看：匿名组 105 次决定里猜中年份 0%。

### S 中位那一遍（第 5 遍，$466）

| 次 | 决定日 | 买了什么 | 理由 |
|---|---|---|---|
| 1 | 2026-07-01 | SPY 20%、DIA 10%、IWM 10%、GE 10%、UNH 8%、BAC 8%、LLY 8%、PANW 6%、DELL 5%、AMD 5% | Market is in an uptrend above its 200-day average, so I stay mostly invested with a core in the broad index and steady low-volatility names near their highs, plus small, capped positions in the strongest momentum names since their extreme volatility makes larger bets too risky. |
| 2 | 2026-07-09 | SPY 20%、IWM 10%、DIA 10%、UNH 9%、LLY 8%、BAC 8%、GE 8%、DELL 7%、PANW 6%、AMD 5% | Market is in a steady uptrend near highs with low volatility, so I stay nearly fully invested in a broad-market core plus low-volatility trend leaders and keep only modest positions in the high-momentum names to limit turnover and drawdown risk. |
| 3 | 2026-07-16 | SPY 20%、DIA 10%、IWM 10%、BAC 10%、UNH 9%、XLF 8%、PANW 7%、KO 7%、LLY 6%、DDOG 5% | Market still in an uptrend but high-beta momentum names are cracking, so I keep a core of low-volatility broad holdings plus steady names near highs, trim the weakest speculative positions, and hold a little cash. |
| 4 | 2026-07-23 | SPY 20%、BAC 10%、IWM 10%、DIA 10%、UNH 9%、XLF 8%、JPM 7%、MRK 7%、ABBV 6%、LLY 6% | Market still in an uptrend but wobbling, so I keep a diversified core of low-volatility broad holdings and steady trend leaders near highs, swapping out the most volatile laggards for calmer names at new highs while holding some cash. |
| 5 | 2026-07-30 | SPY 20%、DIA 10%、IWM 10%、BAC 10%、XLF 10%、JPM 8%、MRK 7%、AAPL 7%、KO 7%、ABBV 6% | Keep a diversified core of low-volatility names in steady uptrends near their highs, rotate out of the two weakest holdings into stronger steady trend names, and avoid the high-volatility speculative names that are breaking down. |
| 6 | 2026-08-06 | SPY 20%、BAC 10%、DIA 10%、XLF 10%、JPM 8%、IWM 8%、V 7%、XLV 7%、MRK 7%、KO 7% | Market is in an uptrend near highs with low volatility, so I stay nearly fully invested in steady, low-volatility names trading near their highs, replacing two laggards with similar steadier trend names while avoiding the very volatile momentum picks. |
| 7 | 2026-08-13 | SPY 20%、BAC 10%、XLF 10%、DIA 10%、JPM 8%、IWM 8%、MRK 8%、XLV 7%、VLO 7%、PANW 7% | Market is in a calm uptrend at highs, so I keep the low-volatility core that is working and swap two laggards for steadier-trending momentum leaders while avoiding the highest-volatility names from the screen. |
| 8 | 2026-08-20 | SPY 20%、XLF 10%、BAC 8%、XLV 8%、MRK 8%、VLO 8%、TMO 8%、XLE 8%、KO 8%、SHEL 8% | Market is in an uptrend with low volatility, so I stay mostly invested in a broad core plus steady low-volatility names near their highs with solid momentum, dropping the weak and overly volatile holdings and keeping a small cash buffer. |
| 9 | 2026-08-27 | SPY 20%、XLF 10%、VLO 9%、TMO 9%、XLV 8%、KO 8%、XLE 8%、MRK 8%、V 8%、SNOW 8% | Market is in a calm uptrend above its 200-day average, so I stay almost fully invested with a broad-market core plus steady low-volatility leaders near their highs, swapping two lagging holdings for stronger trending names while avoiding the most volatile spikes. |
| 10 | 2026-09-03 | SPY 20%、XLF 10%、VLO 9%、TMO 9%、XLE 9%、XLV 9%、SNOW 8%、MRK 8%、V 8%、KO 8% | Market is in a calm uptrend near highs, so I stay nearly fully invested in my existing mix of a low-volatility core plus steady momentum leaders, avoiding turnover costs and the most volatile speculative names. |
| 11 | 2026-09-11 | SPY 20%、VLO 10%、XLE 10%、XLF 10%、SHEL 9%、CVX 9%、VZ 8%、TMO 8%、KO 8%、MRK 6% | Market is still in an uptrend, so I stay nearly fully invested in a broad low-volatility core plus steady names at or near their highs, trimming the choppier laggards and avoiding the extreme-volatility momentum picks. |
| 12 | 2026-09-18 | SPY 25%、VLO 10%、XLE 10%、TMO 9%、CVX 8%、SHEL 8%、KO 8%、MRK 7%、AAPL 7%、JNJ 6% | Market is in a calm uptrend above its 200-day average, so I stay nearly fully invested in a broad-index core plus steady low-volatility trend leaders, trimming the laggards and avoiding the very high-volatility momentum names. |
| 13 | 2026-09-25 | SPY 25%、TMO 10%、VLO 8%、MRK 8%、AAPL 8%、PFE 8%、XLK 8%、SHEL 8%、ANET 7%、JNJ 7% | Market is in a calm uptrend near its highs, so I stay nearly fully invested with a broad-market core plus steady, lower-volatility names in uptrends near their highs, dropping laggards and avoiding the most volatile momentum names. |
| 14 | 2026-10-02 | SPY 25%、TMO 10%、VLO 8%、XLK 8%、SHEL 8%、AAPL 8%、MRK 8%、QQQ 8%、ANET 7%、NVDA 7% | Market is in a calm uptrend, so I stay mostly invested with a broad low-volatility core and steady trend leaders, replacing two laggards that slipped below their averages with lower-volatility names sitting at or near 1-year highs. |
| 15 | 2026-10-09 | SPY 25%、SHEL 9%、TMO 8%、MRK 8%、VLO 8%、XLK 8%、ANET 8%、ABBV 8%、MSFT 8%、PLTR 8% | Market is in a calm uptrend at highs, so I stay nearly fully invested with a broad-market core plus moderate-volatility names in steady uptrends near their highs, rotating out of two flat laggards and avoiding the most overextended high-volatility momentum names. |
| 16 | 2026-10-16 | SPY 25%、SHEL 10%、TMO 9%、ABBV 8%、VLO 8%、MRK 8%、MSFT 8%、AAPL 8%、PFE 7%、KO 7% | Keep the index core and steady winners, cut the three weak high-beta laggards, and rotate into low-volatility names at new highs as speculative momentum unwinds and VIX rises. |
| 17 | 2026-10-23 | SPY 25%、SHEL 10%、TMO 8%、AAPL 8%、ABBV 8%、MSFT 8%、VLO 8%、PFE 8%、MRK 7%、KO 7% | Market is still above its 200-day average and my holdings remain in steady uptrends near their highs, so I keep the diversified core with a broad-market anchor and avoid turnover costs and the broken high-volatility names. |
| 18 | 2026-10-30 | SPY 20%、SHEL 10%、ABBV 9%、CVX 9%、XOM 9%、XLE 8%、PFE 8%、V 8%、XLV 8%、AAPL 7% | With high-beta names breaking down and volatility rising, I am rotating into low-volatility leaders sitting at or near 52-week highs while keeping a core index position and a small cash buffer. |
| 19 | 2026-11-06 | SPY 15%、ABBV 9%、V 8%、XLV 8%、PFE 8%、KO 8%、AAPL 7%、MA 7%、XLB 6%、XLP 6% | With volatility spiking and high-beta names collapsing, I am rotating out of the weakened holdings into low-volatility names still in uptrends near their highs, while keeping about 18% cash as a buffer. |
| 20 | 2026-11-13 | SPY 12%、ABBV 9%、KO 9%、V 8%、XLV 8%、AAPL 8%、MA 8%、XLP 8%、COST 8%、PG 7% | Keep the low-volatility holdings that are in steady uptrends near their highs, swap the two laggards for stronger steady names at new highs, avoid the crashed high-volatility names, and hold about 15% cash given the choppy market. |
| 21 | 2026-11-20 | COST 8%、PG 8%、KO 8%、ABBV 8%、XLP 8%、WMT 7%、AAPL 6%、VZ 6%、XLV 5%、MA 5% | Market is in a sharp selloff below its 200-day average with VIX spiking, so I am dropping the broad-market holding, keeping about 30% cash and holding only low-volatility names that are still near their highs and above their trend lines. |

说明：池子按 2026 年 11 月的成交额选（多是过去涨上来的公司）；2026-07 以前作答者可能认得出行情；样本小的只当线索。
