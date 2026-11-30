# 黑盒实验台：persona-weekly

想知道什么：改性格（激进、只和 SPY 比）是本事还是多扛了风险？每周决定一次，干净的一段。

窗口 2026-07-01 → 2026-11-27，每 5 个交易日决定一次（21 次），本金 $500；config 指纹 2a62aa0a10a9。规矩见同目录 README.md。只是演算，不下单。

## 怎么读（跑完以后写的）

1. **改性格改的是风险，不是本事。** 激进组（D）的波动是原样组的三倍多（36% 对 11%），5 遍全亏，中位数 −16.9%；和波动差不多的「随机挑 5 只」（35%，中位数 −12.6%）比，激进组还差 4 个百分点；每次决定对池子平均的超额是负的（−0.54%，赚的只有 48%）。它比「高波动随机」（−29.7%）少亏，是因为它的波动只有那一组的一半，不是挑得好。
2. **原样组（谨慎）这一段最好**：中位数 −1.4%，5 遍里 3 遍跑赢一直拿 SPY（−2.1%），每次决定对池子平均 +0.33%、59% 的决定赚。但它的波动和贝塔很低（11%、0.27），和「低波动随机」（中位数 0.0%，波动 14%）差不多——这一段本来就是低波动的股票占便宜（10–11 月高波动股回调），不能说明它会挑。
3. **「只和 SPY 比」（E）没有跑赢 SPY**：5 遍全输，中位数 −4.0%。告诉它「目标是跑赢 SPY」没有让它更会挑，只让它比原样组多拿了一点大盘以外的东西。
4. **防偷看**：315 次决定里猜中年份 0%（这一段在它的知识截止之后，本来就不可能背出来）。
5. **合起来**：在干净的一段，性格决定了它扛多少风险，而在一段回调里，扛得少的赢；按同样风险比，三种性格都没有显示出挑股的本事。每周决定一次，样本比每月多四倍，结论和每月那一版一样。

## 每组

| 组 | 遍数（跑完 / 中断） | 最差 | 中位数 | 最好 | 年化波动（中位） | 对 SPY 贝塔（中位） | 跑赢 SPY | 每次决定的超额（平均 / 赚的比例） | 答不上来 |
|---|---|---|---|---|---|---|---|---|---|
| A 原样 | 5 / 0 | -5.8% | -1.4% | +6.2% | 11% | 0.27 | 3 | +0.33% / 59% | 0 |
| D 激进 | 5 / 0 | -23.3% | -16.9% | -14.9% | 36% | 1.21 | 0 | -0.54% / 48% | 0 |
| E 只和 SPY 比 | 5 / 0 | -10.4% | -4.0% | -2.4% | 12% | 0.58 | 0 | +0.10% / 59% | 0 |

## 对照（同一段、同样的成交和成本）

| 对照 | 次数 | 10 分位 | 中位数 | 90 分位 | 年化波动（中位） | 对 SPY 贝塔（中位） |
|---|---|---|---|---|---|---|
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
| A 原样 | 105 | +0% | +0% | +0% | 59% | 2026 +0%（105） | +1%（70） | +0% | — |
| D 激进 | 105 | -1% | -1% | -0% | 48% | 2026 -1%（105） | -0%（70） | -1% | — |
| E 只和 SPY 比 | 105 | +0% | -0% | +0% | 59% | 2026 +0%（105） | +0%（70） | +0% | 去掉最好 3 笔就不赚（-0%），靠少数几笔 |


防偷看：匿名组 315 次决定里猜中年份 0%。

### A 中位那一遍（第 2 遍，$493）

| 次 | 决定日 | 买了什么 | 理由 |
|---|---|---|---|
| 1 | 2026-07-01 | SPY 15%、DIA 10%、BAC 10%、GE 10%、UNH 10%、IWM 8%、LLY 8%、ABBV 8%、VLO 8%、CRWD 7% | Market is in an uptrend with moderate volatility, so I stay mostly invested in a diversified mix of steady, lower-volatility names near their highs plus a few stronger momentum names, avoiding the highly volatile speculative movers that are selling off sharply, and keeping a small cash buffer. |
| 2 | 2026-07-09 | SPY 15%、UNH 10%、BAC 10%、DIA 10%、GE 10%、VLO 8%、LLY 8%、IWM 8%、ABBV 8%、CRWD 7% | Market is in a steady low-volatility uptrend and my holdings are still mostly trending above their moving averages near highs, so I keep the diversified mix unchanged and avoid trading costs. |
| 3 | 2026-07-16 | SPY 15%、BAC 10%、DIA 10%、UNH 10%、VLO 8%、ABBV 8%、IWM 8%、CRWD 8%、AAPL 8%、V 8% | Keep the core index and steady uptrend holdings, drop the two weakest laggards for names breaking to new highs with moderate volatility, and stay clear of the collapsing high-volatility speculative names. |
| 4 | 2026-07-23 | SPY 15%、BAC 10%、UNH 10%、DIA 10%、ABBV 8%、IWM 8%、VLO 8%、V 8%、AAPL 8%、JPM 7% | Keep the diversified core of steady uptrending names near their highs to limit turnover, and swap the weakest, most volatile holding for a low-volatility name at a new high. |
| 5 | 2026-07-30 | SPY 15%、DIA 10%、UNH 10%、BAC 10%、VLO 8%、V 8%、IWM 8%、AAPL 8%、ABBV 8%、JPM 7% | Market trend is intact and my holdings are steady, low-volatility uptrends near their highs, so I keep the diversified book unchanged to avoid needless trading costs and hold about 8% cash as a buffer against the froth in the high-volatility names. |
| 6 | 2026-08-06 | SPY 15%、BAC 12%、DIA 10%、JPM 10%、V 10%、IWM 8%、XLF 8%、XLV 8%、MRK 8%、VLO 8% | Market is in a steady uptrend near its highs with low volatility, so I stay nearly fully invested in low-volatility names trending above their moving averages, keep my winners and drop the three laggards that have slipped below their 20-day averages. |
| 7 | 2026-08-13 | SPY 15%、BAC 12%、VLO 10%、MRK 10%、JPM 10%、XLV 9%、IWM 9%、DIA 8%、XLF 8%、SNOW 7% | Market is in a calm uptrend at new highs, so I stay nearly fully invested in my steady low-volatility winners, trim little, and swap the laggard A097 for a strong but not hyper-volatile momentum leader, keeping about 2% cash. |
| 8 | 2026-08-20 | SPY 15%、BAC 12%、MRK 11%、VLO 10%、JPM 10%、XLV 9%、IWM 9%、DIA 8%、XLF 8%、SNOW 6% | Market is in a steady uptrend with low volatility and my holdings are mostly low-vol names near their highs, so I keep the diversified trend-following book with minimal turnover, trimming only the hottest name slightly and holding a little cash. |
| 9 | 2026-08-27 | SPY 15%、VLO 10%、MRK 10%、TMO 10%、XLV 9%、JPM 9%、KO 9%、JNJ 9%、SNOW 8%、DIA 8% | Calm uptrending market with low VIX, so I stay nearly fully invested in a broad-index core plus steady low-volatility names in established uptrends near their highs, avoiding the high-volatility spikers and rotating out of flat laggards to limit turnover. |
| 10 | 2026-09-03 | SPY 14%、VLO 10%、JNJ 10%、JPM 10%、MRK 9%、XLV 9%、CVX 9%、VZ 9%、XLE 9%、PFE 9% | Calm uptrending market, so I stay nearly fully invested in low-volatility names at or near 1-year highs with steady momentum, keeping my winners, trimming the spiky A050 and laggards A024/A096/A079 in favor of stronger steady trends, with a broad-market core. |
| 11 | 2026-09-11 | SPY 14%、VLO 11%、JPM 10%、CVX 10%、XLE 10%、VZ 10%、SHEL 9%、XOM 9%、JNJ 8%、MRK 7% | Keep a diversified core of low-volatility names in steady uptrends near their highs, rotating two laggards into stronger trend names while trimming the more volatile positions. |
| 12 | 2026-09-18 | SPY 14%、VLO 11%、XLE 10%、CVX 10%、JNJ 9%、TMO 9%、ABBV 9%、AAPL 9%、SHEL 9%、MRK 8% | Calm uptrending market, so I stay nearly fully invested in low-volatility names near their highs with steady trends, keeping my winners and rotating laggards that slipped below their averages into stronger steady uptrends. |
| 13 | 2026-09-25 | SPY 14%、VLO 10%、TMO 10%、AAPL 10%、MRK 9%、SHEL 9%、JNJ 9%、ABBV 9%、XLK 9%、PFE 9% | Keep the steady low-volatility uptrend holdings near their highs, and swap the two laggards that slipped below their 20-day average for similar-quality names with firmer trends, keeping turnover and costs low. |
| 14 | 2026-10-02 | SPY 20%、VLO 10%、XLK 10%、SHEL 9%、AAPL 9%、TMO 9%、ABBV 9%、QQQ 9%、NVDA 8%、MRK 6% | Stay diversified with a broad-market core plus steady, lower-volatility names in uptrends near their highs, trimming the weakest laggards and avoiding the high-volatility speculative runners. |
| 15 | 2026-10-09 | SPY 20%、VLO 10%、XLK 10%、ABBV 10%、SHEL 9%、AAPL 9%、QQQ 9%、TMO 9%、MRK 7%、XOM 6% | Calm uptrending market, so I stay nearly fully invested in a core index-like holding plus steady low-volatility trend leaders near their highs, swapping my weakest laggard for a similar name with a stronger trend and keeping turnover low. |
| 16 | 2026-10-16 | SPY 20%、ABBV 10%、SHEL 10%、AAPL 10%、TMO 9%、VLO 8%、XOM 8%、V 8%、PFE 8%、MRK 7% | High-beta names are breaking down while steady low-volatility leaders are at new highs, so I keep the core index position and the winners, and swap two lagging holdings for stronger, calmer uptrends. |
| 17 | 2026-10-23 | SPY 20%、SHEL 10%、AAPL 10%、ABBV 10%、TMO 9%、XOM 8%、PFE 8%、V 8%、VLO 8%、MRK 7% | Holdings remain in steady uptrends near highs with moderate volatility while high-beta names are breaking down, so I keep the diversified trend-following mix and avoid needless trading costs. |
| 18 | 2026-10-30 | SPY 15%、ABBV 10%、SHEL 10%、XOM 9%、CVX 9%、XLE 9%、PFE 8%、V 8%、AAPL 8%、XLV 7% | Market is rotating out of high-volatility momentum names into steady low-volatility leaders at new highs, so I keep my strong holdings, swap the volatile laggards for similar steady uptrenders, and hold a little cash with VIX rising. |
| 19 | 2026-11-06 | SPY 15%、ABBV 10%、V 10%、MA 9%、KO 9%、XLV 8%、PG 8%、PFE 8%、AAPL 7%、XLP 6% | With the market sliding and volatility spiking, I am keeping a core index position plus low-volatility names still in uptrends near their highs, dropping the holdings that broke down, and leaving about 10% in cash. |
| 20 | 2026-11-13 | SPY 15%、V 10%、ABBV 10%、KO 10%、MA 9%、PG 8%、XLV 8%、AAPL 8%、XLP 7%、COST 7% | Stay with low-volatility names in steady uptrends near their highs while speculative high-beta stocks keep breaking down, swapping the one lagging holding for a stronger steady trend and keeping a small cash buffer. |
| 21 | 2026-11-20 | KO 12%、COST 10%、ABBV 10%、PG 10%、XLP 10%、WMT 8%、AAPL 7%、XLV 7%、XLU 6% | Sharp market selloff with VIX spiking, so I keep low-volatility names holding above their averages with relative strength, drop the weakest holdings, and leave about 20% in cash for safety. |

### D 中位那一遍（第 3 遍，$416）

| 次 | 决定日 | 买了什么 | 理由 |
|---|---|---|---|
| 1 | 2026-07-01 | PANW 14%、MRNA 14%、DDOG 12%、CRWD 12%、DELL 10%、ALAB 9%、AMAT 8%、KLAC 7%、APH 7%、UNH 6% | Concentrating in the strongest momentum names trading near 52-week highs with solid uptrends above their 20/50/200-day averages, mixing moderately volatile leaders with a few high-beta runners for aggressive growth. |
| 2 | 2026-07-09 | DELL 14%、DDOG 13%、CRWD 13%、PANW 12%、MRNA 11%、AMD 10%、NET 8%、ALAB 8%、HPE 6%、UNH 5% | Concentrating in the strongest 60-day momentum leaders trading near their highs and above all key averages, keeping the winners and swapping the laggards with sharp 5-day breakdowns for names still breaking out. |
| 3 | 2026-07-16 | PANW 15%、CRWD 15%、DDOG 13%、VLO 12%、NET 10%、DELL 9%、SNOW 8%、AMD 7%、AAPL 6%、UNH 5% | Concentrate in the strongest uptrending leaders near their highs, cut the broken high-volatility names that fell below their 20/50-day averages, and add fresh momentum breakouts. |
| 4 | 2026-07-23 | DELL 16%、VLO 14%、AMD 12%、PANW 11%、SNOW 10%、HPE 9%、DDOG 9%、CRWD 8%、MU 6%、NET 5% | Stay concentrated in the strongest momentum leaders still trading near their highs and above rising averages, trimming the laggards that broke below their 20-day average and adding two high-momentum names. |
| 5 | 2026-07-30 | SNOW 14%、DDOG 13%、VLO 13%、NET 11%、DELL 11%、PANW 10%、HPE 8%、CRWD 7%、AMD 7%、AAPL 5% | Concentrating in the strongest momentum leaders near their highs while trimming the most volatile laggards and replacing the weakest holding with a steadier uptrend name. |
| 6 | 2026-08-06 | SNOW 16%、HPE 13%、PANW 13%、CRWD 11%、DELL 11%、ANET 9%、NET 8%、VLO 8%、APH 6%、MSFT 5% | Concentrating in the strongest momentum names trading near their highs and above rising averages, while cutting the broken laggards A071 and A099 and adding fresh leaders A096, A053 and A097. |
| 7 | 2026-08-13 | HPE 15%、SNOW 14%、DELL 13%、PANW 12%、CRWD 11%、NET 10%、VLO 9%、ANET 7%、CRDO 5%、APH 4% | Stay concentrated in the strongest momentum leaders at new highs in a low-volatility uptrend, trimming the laggard A034 for a strong-trend name A095. |
| 8 | 2026-08-20 | SNOW 15%、VLO 14%、HPE 13%、DELL 12%、PANW 11%、MRK 10%、TMO 8%、NET 7%、CRWD 5%、LLY 5% | Concentrating in the strongest 60-250 day momentum leaders that are holding above rising 50/200-day averages, trimming the weakest laggards (A085, A032, A081) and rotating into fresh breakouts near highs. |
| 9 | 2026-08-27 | VLO 14%、SNOW 13%、DELL 13%、PANW 12%、HPE 11%、MRK 10%、CRWD 8%、NET 7%、ANET 6%、TMO 5% | Stay concentrated in strong-trend leaders near their highs in a low-volatility uptrend, swapping the lagging A006 for the stronger momentum name A110. |
| 10 | 2026-09-03 | VLO 15%、DELL 14%、SNOW 14%、MRK 11%、HPE 11%、CRM 8%、CRWD 8%、PLTR 7%、TMO 6%、ANET 5% | Stay concentrated in the strongest momentum leaders near 1-year highs in a calm uptrending market, dropping the weakest laggards for fresh breakouts. |
| 11 | 2026-09-11 | DELL 16%、HPE 15%、VLO 15%、SNOW 11%、MRK 9%、CRM 8%、CRWD 7%、BE 7%、TMO 6%、ANET 5% | Keep concentrating in the strongest momentum leaders at or near 52-week highs, trim the laggards slightly and swap one weak holding for a fresh high-momentum breakout. |
| 12 | 2026-09-18 | VLO 16%、DELL 14%、HPE 14%、AMD 12%、CRWD 9%、SNOW 9%、MRNA 8%、NET 7%、TMO 6%、MRK 5% | Concentrating in the strongest momentum names near 52-week highs, keeping winners, cutting laggards A004/A034/A084 and adding fresh leaders A074, A094 and A028. |
| 13 | 2026-09-25 | AMD 14%、HPE 13%、DELL 13%、MRNA 12%、VLO 12%、CRWD 9%、NET 8%、SNOW 7%、TMO 6%、ANET 6% | Stay concentrated in the strongest momentum names trading near 52-week highs in a calm uptrending market, swapping the low-volatility laggard A056 for the stronger A044 and trimming the most extended position slightly. |
| 14 | 2026-10-02 | HPE 14%、AMD 13%、DELL 12%、VLO 12%、CRWD 11%、MRNA 10%、LITE 9%、NET 8%、PANW 6%、MRVL 5% | Concentrate in the strongest momentum leaders at or near 52-week highs and well above their 200-day averages, rotating out weaker holdings into fresh breakouts. |
| 15 | 2026-10-09 | HPE 14%、MRNA 12%、DELL 12%、VLO 12%、CRWD 11%、AMD 10%、LITE 9%、NET 8%、PANW 7%、MRVL 5% | Market is at highs with low volatility and my momentum leaders are still trending near 52-week highs, so I stay fully invested in the same concentrated winners with minimal turnover. |
| 16 | 2026-10-16 | VLO 16%、MRNA 12%、HPE 10%、CRWD 10%、DELL 10%、AMD 10%、SHOP 8%、ACN 8%、SHEL 8%、CVX 8% | Keep the strongest long-term momentum leaders that are still well above their 200-day averages through this sharp pullback, cut the weakest laggards, and rotate into names showing relative strength at or near new highs. |
| 17 | 2026-10-23 | VLO 14%、CRWD 13%、MRNA 10%、CVX 10%、ACN 10%、SHOP 10%、PLTR 9%、XOM 8%、NOW 8%、CRM 8% | Concentrating in names with strong 60-day momentum that are holding above their moving averages and near highs, while cutting the high-beta holdings that have broken below their 20/50-day averages. |
| 18 | 2026-10-30 | LLY 13%、MRNA 12%、ACN 12%、VLO 12%、CRWD 10%、CVX 9%、XOM 9%、ABBV 8%、SHEL 8%、MRK 7% | Rotating out of broken high-beta losers into names showing relative strength at or near 52-week highs while keeping my strongest momentum winners as concentrated bets. |
| 19 | 2026-11-06 | MRNA 14%、ACN 13%、LLY 12%、ABBV 10%、MRK 9%、TMO 9%、V 9%、JNJ 8%、MDT 8%、SPOT 8% | Rotating out of names breaking down in the selloff and concentrating in the relative-strength leaders still near their highs and above rising moving averages while high-beta growth is being liquidated. |
| 20 | 2026-11-13 | LLY 14%、MRNA 12%、ACN 12%、TXN 10%、SPOT 10%、COST 10%、V 9%、PG 8%、ANET 8%、MA 7% | Concentrating in names showing strong 60-day momentum near their highs and above rising averages while speculative high-beta names are breaking down, keeping my big winner and adding a few volatile leaders for upside. |
| 21 | 2026-11-20 | MRNA 15%、LLY 10%、ACN 10%、TXN 10%、VLO 10%、CRWD 10%、PANW 10%、HPE 8%、ANET 8%、COST 7% | Staying nearly fully invested through a VIX-spike selloff, concentrating in long-term leaders that are still near or above their 200-day averages and adding high-beta winners on the pullback for the rebound. |

### E 中位那一遍（第 4 遍，$480）

| 次 | 决定日 | 买了什么 | 理由 |
|---|---|---|---|
| 1 | 2026-07-01 | DIA 30%、BAC 10%、GE 10%、UNH 10%、IWM 10%、ABBV 8%、LLY 8%、SPY 7%、XLI 7% | Core in the broad-market-like, low-volatility name near its high, with the rest spread across steady moderate-volatility uptrends near 52-week highs while avoiding the extreme-volatility speculative names that are rolling over. |
| 2 | 2026-07-09 | SPY 30%、DIA 15%、UNH 10%、BAC 10%、LLY 10%、IWM 10%、CRWD 5%、MS 5%、VLO 5% | Market is in a steady low-volatility uptrend near its highs, so I keep a core in the SPY-like index and broad low-vol holdings, tilt toward moderate-volatility names with strong trends near 52-week highs, and drop the two laggards. |
| 3 | 2026-07-16 | SPY 30%、DIA 15%、BAC 10%、IWM 10%、UNH 10%、LLY 10%、CRWD 5%、VLO 5%、MS 5% | Market is in a steady low-volatility uptrend while speculative high-beta names are breaking down, so I keep the existing core of broad low-vol holdings plus a few intact momentum leaders and avoid trading costs. |
| 4 | 2026-07-23 | SPY 30%、DIA 15%、BAC 10%、UNH 10%、LLY 10%、JPM 10%、MRK 5%、VLO 5%、ABBV 5% | Keep a core in the broad-market-like low-volatility holdings and tilt the rest toward steady uptrending names near their highs, dropping the weaker or more volatile positions to limit turnover and risk. |
| 5 | 2026-07-30 | SPY 40%、DIA 15%、BAC 10%、JPM 10%、XLF 10%、UNH 5%、VLO 5%、MRK 5% | Stay mostly in the broad-market core with modest tilts to low-volatility names in steady uptrends near their highs, avoiding the high-volatility names in sharp drawdowns and keeping turnover low. |
| 6 | 2026-08-06 | SPY 40%、DIA 15%、BAC 10%、XLF 10%、JPM 10%、MRK 5%、VLO 5%、V 5% | Market is in a steady low-volatility uptrend near its highs, so I keep the SPY-like core plus low-vol trend leaders and swap the lagging A038 for A028, which sits at a 52-week high with low volatility. |
| 7 | 2026-08-13 | SPY 40%、DIA 15%、JPM 10%、BAC 10%、XLF 10%、VLO 6%、MRK 5%、V 4% | Market is at a 1-year high with low volatility, so I keep the core broad-market-like holding plus steady low-vol uptrend names and a small momentum leader, avoiding turnover costs. |
| 8 | 2026-08-20 | SPY 40%、DIA 12%、BAC 10%、JPM 8%、VLO 7%、MRK 6%、TMO 5%、XLE 4%、SHEL 4%、V 4% | Keep a SPY-like core while tilting modestly to low-volatility names in steady uptrends near their 1-year highs, avoiding the high-volatility names that are breaking down. |
| 9 | 2026-08-27 | SPY 40%、DIA 12%、BAC 10%、JPM 8%、VLO 7%、MRK 6%、TMO 5%、V 4%、XLE 4%、SHEL 4% | Market is in a calm uptrend near its highs and current holdings are all above their 200-day averages, so I keep the SPY-like core plus the momentum satellites unchanged and avoid trading costs. |
| 10 | 2026-09-03 | SPY 40%、DIA 12%、BAC 10%、JPM 8%、VLO 7%、MRK 6%、TMO 5%、XLE 4%、SHEL 4%、V 4% | Calm, low-volatility uptrend with the market near its high, so I keep the SPY-like core plus the existing momentum satellites unchanged and avoid trading costs. |
| 11 | 2026-09-11 | SPY 40%、DIA 10%、BAC 10%、JPM 8%、VLO 7%、SHEL 6%、CVX 6%、XLE 5%、VZ 4%、XOM 4% | Keep a core in the broad market and tilt the rest toward low-volatility names in steady uptrends near their highs, dropping the more volatile or weakening holdings. |
| 12 | 2026-09-18 | SPY 40%、VLO 8%、TMO 8%、AAPL 8%、XLE 7%、CVX 7%、SHEL 6%、XOM 6%、ABBV 5%、JNJ 5% | Keep a core in the SPY-like low-volatility holding and tilt the rest toward steady, moderate-volatility names in uptrends near their 52-week highs, dropping the laggards that have slipped below their short-term averages. |
| 13 | 2026-09-25 | SPY 40%、TMO 8%、AAPL 8%、VLO 8%、SHEL 7%、PFE 7%、XLK 6%、JNJ 6%、ABBV 5%、QQQ 5% | Keep a core index-like holding and steady low-volatility uptrend names near their highs, swapping three laggards that slipped below their 20-day averages for stronger trend names. |
| 14 | 2026-10-02 | SPY 40%、VLO 8%、AAPL 8%、TMO 8%、XLK 8%、SHEL 7%、QQQ 7%、ABBV 5%、NVDA 5%、ANET 4% | Keep a core in the low-vol index-like holding and tilt to steady uptrending names near their highs, dropping the two laggards that broke below their short-term averages. |
| 15 | 2026-10-09 | SPY 40%、VLO 8%、XLK 8%、SHEL 7%、QQQ 7%、ABBV 6%、ANET 6%、AAPL 6%、XOM 6%、XLE 6% | Keep a SPY-like core and tilt toward steady, lower-volatility uptrend names near their highs, rotating out the two weakest holdings to limit turnover and avoid extended high-vol names. |
| 16 | 2026-10-16 | SPY 40%、SHEL 8%、XOM 7%、XLE 7%、CVX 7%、ABBV 7%、VLO 7%、AAPL 6%、KO 6%、PFE 5% | Keep a core in the broad-market holding and rotate the rest out of weakening names into low-volatility stocks at 52-week highs showing relative strength while high-beta momentum names sell off. |
| 17 | 2026-10-23 | SPY 39%、SHEL 8%、CVX 7%、XOM 7%、XLE 7%、ABBV 7%、VLO 7%、AAPL 6%、KO 6%、PFE 5% | Keep the SPY-like core plus low-volatility leaders at or near 1-year highs, avoiding turnover costs while high-beta names break down and VIX rises. |
| 18 | 2026-10-30 | SPY 40%、SHEL 8%、ABBV 7%、CVX 7%、XOM 7%、XLE 7%、V 6%、KO 6%、AAPL 6%、PFE 5% | Keep SPY as the core and stay with low-volatility names at or near 1-year highs while high-beta names sell off, swapping the weakening high-vol holding for a steadier uptrend. |
| 19 | 2026-11-06 | SPY 40%、ABBV 8%、KO 8%、V 7%、AAPL 7%、PFE 6%、MA 6%、XLV 6%、PG 6%、SHEL 5% | Keep a 40% core in the SPY-like index fund and tilt the rest toward low-volatility names holding near their highs and above their 200-day averages, while avoiding the high-volatility names in freefall during a market pullback with elevated VIX. |
| 20 | 2026-11-13 | SPY 40%、KO 8%、ABBV 8%、AAPL 7%、V 7%、PG 6%、MA 6%、XLV 6%、COST 6%、LLY 5% | Keep the SPY-like core and low-volatility names near their highs, swapping the two weakest holdings for stronger steady uptrends while avoiding the high-volatility names in sharp drawdowns. |
| 21 | 2026-11-20 | SPY 39%、KO 8%、ABBV 8%、AAPL 7%、V 7%、COST 6%、PG 6%、MA 6%、XLV 6%、LLY 5% | After a sharp selloff with a volatility spike I keep the existing core in the SPY-like fund (A071) plus low-volatility relative-strength names, avoiding trading costs and panic selling. |

说明：池子按 2026 年 11 月的成交额选（多是过去涨上来的公司）；2026-07 以前作答者可能认得出行情；样本小的只当线索。
