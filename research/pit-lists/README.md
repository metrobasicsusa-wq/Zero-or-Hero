# 每个月成交额最大的 100 家，当时的样子（含后来离开交易所的）

2027-01-01 建的。`lists.json` 里只有名单、每家公司第一天和最后一天有日线的日期、和各种个数；**没有任何收益，也没有价格**。怎么建的写在 `hero/research_pit_lists.py` 开头；先跑 `python3 -m hero.research_pit_lists check` 过三道核对，再拿去用。

**这份名单可以拿去核对。**

## 取数

- Alpha Vantage 的已退市清单：拿到了，9847 行，其中 2018 年以后退市的股票 5908 行（第 1 次：9847 行）。
- 日历：2016-12-01 到 2026-12-31，2534 个交易日。一共问了券商 2130 次，用了 11.2 分钟。
- 券商在册的：在交易的 14449 个，已经停的 19125 个；标普历年成分股 719 个代码。按今天问的 9173 个，按它还在时的某一天问的 4753 个，哪里都查不到日期、先看原样带子的 16457 个（有日期的已停代码另有 1187 个也在原样带子上再看一遍，防着日期是同一个代码的另一家公司的）。

| 来源 | 问了 | 有日线 | 没有日线 | 接口拒绝 | 成交额到过门槛、留下的 |
|---|---|---|---|---|---|
| a 券商在册、还在两家交易所 | 7929 | 7924 | 5 | 0 | 1661 |
| a 券商在册、在交易但不在两家交易所 | 1238 | 389 | 849 | 0 | 16 |
| a 券商在册、已经停的 | 17676 | 1550 | 16126 | 0 | 190 |
| b Alpha Vantage 已退市清单 | 4539 | 4339 | 200 | 0 | 414 |
| c 标普历年成分股里离开指数的 | 222 | 222 | 0 | 0 | 212 |

一个代码可以同时算在几个来源里。按日期问回来是空的有 200 个，改看原样的带子以后救回来、成交额够门槛的 0 个。

接口怎么认代码（只记了根数和日期）：

| 代码 | 按哪天问 | 日线根数 | 第一天 | 最后一天 |
|---|---|---|---|---|
| SPY | 2018-06-29 | 2534 | 2016-12-01 | 2026-12-31 |
| SPY | - | 2534 | 2016-12-01 | 2026-12-31 |
| TWTR | 今天 | 1487 | 2016-12-01 | 2022-10-27 |
| TWTR | 2022-09-30 | 1487 | 2016-12-01 | 2022-10-27 |
| TWTR | - | 1487 | 2016-12-01 | 2022-10-27 |
| FB | 2022-04-30 | 2534 | 2016-12-01 | 2026-12-31 |
| FB | 今天 | 1771 | 2016-12-01 | 2026-12-31 |
| META | 今天 | 2534 | 2016-12-01 | 2026-12-31 |

读日线时，63 日平均成交额从没到过 $100M 的直接丢掉（留在内存里的 2312 段）；各月第 130 名最低是 $302M，比门槛高，丢掉的进不了任何一个月的前 130。

## 名单里后来离开的有多少

| 年 | 月数 | 前 100 名里后来不在交易所的（占位次数） | 是哪几家 |
|---|---|---|---|
| 2018 | 12 | 110（9.2%） | AABA、ABMD、AET、AGN、ATVI、CELG、EA、ESRX、MON、PARA、RHT、ROKU、RTN、TWTR、TWX、WBA、X |
| 2019 | 12 | 84（7.0%） | AABA、AGN、APC、ATVI、CELG、EA、RHT、ROKU、RTN、TWTR、WBA、WP、XLNX |
| 2020 | 12 | 45（3.8%） | AGN、ATVI、NKLA、ROKU、RTN、TIF、TWTR、WORK |
| 2021 | 12 | 39（3.2%） | ATVI、DISCA、PARA、ROKU、TWTR、WORK、X |
| 2022 | 12 | 29（2.4%） | ATVI、PXD、ROKU、TWTR |
| 2023 | 12 | 16（1.3%） | ATVI、FRCB、PXD、ROKU |
| 2024 | 12 | 3（0.2%） | PXD、ROKU |
| 2025 | 12 | 1（0.1%） | WBDWV |
| 2026 | 12 | 3（0.2%） | WBDWV |
| 2027 | 1 | 0（0.0%） |  |

## 同一家公司只留一个

收盘价几乎天天一样、被认成同一家的有 280 对，其中代码不一样（改过名）的 86 对，其余是同一个代码从两个来源各问了一次。留下的那个历史反而短的有 1 对。全部在 `lists.json` 的 `pairs_removed`。

## 按名字当基金剔掉、不剔就会进前 130 的

上线的规则也是这么剔的；列出来是为了看有没有把正经公司错剔了。

| 代码 | 名字 | 几个月 | 最高排第几 | 从 | 到 |
|---|---|---|---|---|---|
| QQQ | Invesco QQQ Trust, Series 1 | 109 | 1 | 2018-01 | 2027-01 |
| SQQQ | ProShares UltraPro Short QQQ | 96 | 6 | 2018-11 | 2027-01 |
| TQQQ | ProShares UltraPro QQQ | 109 | 7 | 2018-01 | 2027-01 |
| TLT | iShares 20 Year Treasury Bond ETF | 109 | 8 | 2018-01 | 2027-01 |
| SOXX | iShares Semiconductor ETF | 47 | 13 | 2021-05 | 2027-01 |
| SMH | VanEck Semiconductor ETF | 107 | 14 | 2018-01 | 2027-01 |
| SCHW | The Charles Schwab Corporation | 88 | 15 | 2018-01 | 2027-01 |
| IBIT | iShares Bitcoin Trust ETF Shares | 34 | 15 | 2024-04 | 2027-01 |
| TSLL | Direxion Shares ETF Trust Direxion Daily TSLA Bull 2X ETF | 24 | 18 | 2024-09 | 2026-08 |
| IEF | iShares 7-10 Year Treasury Bond ETF | 91 | 25 | 2018-07 | 2027-01 |
| NVDL | GraniteShares ETF Trust GraniteShares 2x Long NVDA Daily ETF | 23 | 28 | 2024-05 | 2026-03 |
| SGOV | iShares 0-3 Month Treasury Bond ETF | 24 | 34 | 2025-02 | 2027-01 |
| ETHA | iShares Ethereum Trust ETF Shares | 7 | 34 | 2025-09 | 2026-03 |
| MUU | Direxion Shares ETF Trust Direxion Daily MU Bull 2X ETF | 5 | 52 | 2026-06 | 2026-10 |
| EMB | iShares J,P. Morgan USD Emerging Markets Bond ETF | 63 | 62 | 2018-03 | 2026-06 |
| QQQM | Invesco Exchange-Traded Fund Trust II Invesco NASDAQ 100 ETF | 16 | 62 | 2025-10 | 2027-01 |
| VCIT | Vanguard Intermediate-Term Corporate Bond ETF | 35 | 79 | 2022-05 | 2027-01 |
| BND | Vanguard Total Bond Market ETF | 19 | 94 | 2020-03 | 2024-05 |
| SHY | iShares 1-3 Year Treasury Bond ETF | 17 | 101 | 2019-03 | 2024-01 |
| ACWI | iShares MSCI ACWI ETF | 9 | 103 | 2019-01 | 2024-02 |
| MCHI | iShares MSCI China ETF | 4 | 106 | 2019-01 | 2019-06 |
| SHV | iShares Trust iShares 0-1 Year Treasury Bond ETF | 6 | 108 | 2020-05 | 2025-06 |
| VCSH | Vanguard Short-Term Corporate Bond ETF | 7 | 109 | 2022-11 | 2023-06 |
| MSTX | Tidal Trust II Defiance Daily Target 2x Long MSTR ETF | 2 | 109 | 2025-01 | 2025-02 |
| IBB | iShares Biotechnology ETF | 1 | 126 | 2020-08 | 2020-08 |

## 留在前 100 里、名字要看一眼的

| 代码 | 名字 | 几个月在前 100 | 为什么列出来 |
|---|---|---|---|
| ARM | Arm Holdings plc American Depositary Shares | 16 | 名字像基金或不是普通公司 |
| ASML | ASML Holding N.V. New York Registry Shares | 57 | 名字像基金或不是普通公司 |
| BABA | Alibaba Group Holding Limited American Depositary Shares, each represents eight Ordinary Shares | 107 | 名字像基金或不是普通公司 |
| BILI | Bilibili Inc. American Depositary Shares | 2 | 名字像基金或不是普通公司 |
| BNTX | BioNTech SE American Depositary Share | 6 | 名字像基金或不是普通公司 |
| CRDO | Credo Technology Group Holding Ltd Ordinary Shares | 8 | 名字像基金或不是普通公司 |
| DISCA | — | 2 | 没有公司名 |
| ETN | Eaton Corporation, plc Ordinary Shares | 13 | 名字像基金或不是普通公司 |
| FUTU | Futu Holdings Limited American Depositary Shares | 5 | 名字像基金或不是普通公司 |
| IREN | IREN Limited Ordinary Shares | 15 | 名字像基金或不是普通公司 |
| JD | JD.com, Inc. American Depositary Shares | 52 | 名字像基金或不是普通公司 |
| LIN | Linde plc Ordinary Shares | 47 | 名字像基金或不是普通公司 |
| NBIS | Nebius Group N.V. Class A Ordinary Shares | 15 | 名字像基金或不是普通公司 |
| NCLH | Norwegian Cruise Line Holdings Ltd. Ordinary Shares | 3 | 名字像基金或不是普通公司 |
| NIO | NIO Inc. American depositary shares, each representing one Class A ordinary share | 31 | 名字像基金或不是普通公司 |
| NTES | NetEase, Inc. American Depositary Shares | 3 | 名字像基金或不是普通公司 |
| PDD | PDD Holdings Inc. American Depositary Shares | 58 | 名字像基金或不是普通公司 |
| SE | Sea Limited American Depositary Shares, each representing one Class A Ordinary Share | 20 | 名字像基金或不是普通公司 |
| SHOP | Shopify Inc. Class A subordinate voting shares | 87 | 名字像基金或不是普通公司 |
| STX | Seagate Technology Holdings PLC Ordinary Shares (Ireland) | 14 | 名字像基金或不是普通公司 |
| TME | Tencent Music Entertainment Group American Depositary Shares, each representing two Class A Ordinary Shares | 2 | 名字像基金或不是普通公司 |

## 每个月的门槛

第 100 名的 63 日平均成交额，每年 1 月和 7 月各看一眼；全部在 `lists.json` 每个月的 `cut`。

| 月 | 第 100 名 | 第 1 名 |
|---|---|---|
| 2018-01 | $359M | AAPL |
| 2018-07 | $410M | AMZN |
| 2019-01 | $453M | AMZN |
| 2019-07 | $420M | AMZN |
| 2020-01 | $384M | AAPL |
| 2020-07 | $631M | AAPL |
| 2021-01 | $604M | TSLA |
| 2021-07 | $752M | TSLA |
| 2022-01 | $741M | TSLA |
| 2022-07 | $719M | TSLA |
| 2023-01 | $588M | TSLA |
| 2023-07 | $538M | TSLA |
| 2024-01 | $568M | TSLA |
| 2024-07 | $612M | NVDA |
| 2025-01 | $703M | NVDA |
| 2025-07 | $863M | TSLA |
| 2026-01 | $986M | TSLA |
| 2026-07 | $1,135M | MU |
| 2027-01 | $1,018M | NVDA |

## 不足

- 公司改名以后，接口要是没把新旧代码连起来，新代码头一年会因为「不够 252 个交易日」进不了名单；`check` 的第三道核对会把这种情况数出来。
- 一家公司停牌超过 40 个交易日再复牌，会被当成两段，后一段头一年进不了名单。
- 交易所只知道今天的：Alpha Vantage 的清单写了当时在哪家交易所，券商的名单只写现在的。当时在别的交易所（NYSE American 之类）的普通公司可能混进来。
- 公司名只有今天的（或退市时的）；「同一家公司只留一类股」靠名字认，名字写法差得远的认不出来。
- 成交额用的是全市场的量（SIP）；真在用的那份名单只看一家交易所的量（IEX），排在边上的会差几只。
- Alpha Vantage 的清单和券商的停牌名单都不全；三处都没有记的公司进不来。

