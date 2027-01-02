# Evolution log

## 2026-10-02 — generation 1
- live return since start: +0.55% over 2 days
- current score 0.57 (train 0.84, val 0.57, val DD -13.8%)
- best score 1.14 (train 1.31, val 1.14, val DD -10.2%) {'momentum_lookback': '126 -> 63', 'trend_sma': '100 -> 50', 'top_n': '5 -> 8', 'rsi_applies_to_holdings': 'True -> False'}
- decision: ADOPT

## 2026-10-03 — generation 1
- live return since start: +0.88% over 2 days
- current score 1.15 (train 1.31, val 1.15, val DD -10.2%)
- best score 1.15 (train 1.31, val 1.15, val DD -10.2%) 
- decision: keep
- briefing accuracy (record only, 1 days): predictions 2/2 (100%), bias vs SPY 1/1 (100%)

## 2026-10-10 — generation 1
- live return since start: +1.85% over 7 days
- current score 1.16 (train 1.21, val 1.16, val DD -10.2%)
- best score 1.16 (train 1.21, val 1.16, val DD -10.2%) 
- decision: keep
- briefing accuracy (record only, 6 days): predictions 9/11 (82%), predictions unverifiable 1, bias vs SPY 5/6 (83%)

## 2026-10-17 — generation 1
- live return since start: +3.91% over 12 days
- current score 0.89 (train 1.15, val 0.89, val DD -10.2%)
- best score 0.89 (train 1.15, val 0.89, val DD -10.2%) 
- decision: keep
- briefing accuracy (record only, 11 days): predictions 15/21 (71%), predictions unverifiable 1, bias vs SPY 8/11 (73%)

## 2026-10-24 — generation 1
- live return since start: +5.46% over 17 days
- current score 0.84 (train 1.11, val 0.84, val DD -10.2%)
- best score 0.84 (train 1.11, val 0.84, val DD -10.2%) 
- decision: keep
- briefing accuracy (record only, 16 days): predictions 25/31 (81%), predictions unverifiable 1, bias vs SPY 12/16 (75%)

## 2026-10-30 — generation 1
- live return since start: +8.01% over 22 days
- current score 1.01 (train 1.19, val 1.01, val DD -10.2%)
- best score 1.01 (train 1.19, val 1.01, val DD -10.2%) 
- decision: keep
- briefing accuracy (record only, 20 days): predictions 30/39 (77%), predictions unverifiable 1, bias vs SPY 13/20 (65%)

## 2026-10-31 — generation 1
- live return since start: +8.01% over 22 days
- current score 1.01 (train 1.19, val 1.01, val DD -10.2%)
- best score 1.01 (train 1.19, val 1.01, val DD -10.2%) 
- decision: keep
- briefing accuracy (record only, 21 days): predictions 32/41 (78%), predictions unverifiable 1, bias vs SPY 14/21 (67%)

## 2026-11-07 — generation 2
- live return since start: -0.90% over 27 days
- current score 0.38 (train 1.28, val 0.38, val DD -14.5%)
- best score 1.21 (train 1.24, val 1.21, val DD -7.1%) {'rank_buffer': '0 -> 4', 'group_cap': '0 -> 3'}
- decision: ADOPT
- options: current score 0.02 (val 0.02, 69 val trades, options P&L -17,288); best 1.59 (val 1.59, 35 val trades, P&L +14,219) {'target_delta': '0.5 -> 0.7', 'take_profit': '0.6 -> 0.4', 'exit_dte': '7 -> 14', 'allocation': '0.1 -> 0.05', 'dte': '[30, 60] -> [60, 120]'}
- options decision: ADOPT
- briefing accuracy (record only, 26 days): predictions 39/51 (76%), predictions unverifiable 1, bias vs SPY 16/26 (62%)

## 2026-11-14 — generation 2
- live return since start: -0.08% over 32 days
- current score 1.20 (train 1.22, val 1.20, val DD -7.1%)
- best score 1.21 (train 1.21, val 1.21, val DD -8.5%) {'top_n': '8 -> 5'}
- decision: keep
- options: current score 1.66 (val 1.68, 35 val trades, options P&L +13,983); best 1.66 (val 1.68, 35 val trades, P&L +13,983) 
- options decision: keep
- briefing accuracy (record only, 30 days): predictions 47/59 (80%), predictions unverifiable 1, bias vs SPY 20/30 (67%)

## 2026-11-21 — generation 2
- live return since start: -5.13% over 37 days
- current score 0.96 (train 1.04, val 0.96, val DD -9.5%)
- best score 1.00 (train 1.00, val 1.01, val DD -10.8%) {'top_n': '8 -> 3', 'rank_buffer': '4 -> 0', 'group_cap': '3 -> 2'}
- decision: keep
- options: current score 0.79 (val 0.79, 35 val trades, options P&L +13,617); best 1.35 (val 1.52, 24 val trades, P&L +12,280) {'take_profit': '0.4 -> 1.0', 'stop_loss': '-0.4 -> -0.3'}
- options decision: ADOPT
- briefing accuracy (record only, 36 days): predictions 54/73 (74%), predictions unverifiable 1, bias vs SPY 21/32 (66%), bias after the open 12/25 (48%), against the gap 1/5 (20%)

## 2026-11-28 — generation 3
- live return since start: -4.66% over 41 days
- current score 1.01 (train 1.06, val 1.01, val DD -9.5%)
- best score 1.09 (train 1.09, val 1.10, val DD -10.4%) {'momentum_lookback': '63 -> 189', 'top_n': '8 -> 5', 'group_cap': '3 -> 2'}
- decision: keep
- options: current score 1.32 (val 1.32, 23 val trades, options P&L +12,280); best 1.32 (val 1.32, 23 val trades, P&L +12,280) 
- options decision: keep
- briefing accuracy (record only, 40 days): predictions 56/76 (74%), predictions unverifiable 2, bias vs SPY 21/32 (66%), bias after the open 12/25 (48%), against the gap 3/9 (33%)

## 2026-12-05 — generation 4
- live return since start: -5.28% over 46 days
- current score 0.49 (train 1.25, val 0.49, val DD -9.5%)
- best score 1.03 (train 1.03, val 1.03, val DD -9.1%) {'top_n': '8 -> 5', 'group_cap': '3 -> 2'}
- decision: ADOPT
- options: current score 1.25 (val 1.25, 23 val trades, options P&L +12,280); best 1.25 (val 1.25, 23 val trades, P&L +12,280) 
- options decision: keep
- briefing accuracy (record only, 45 days): predictions 61/85 (72%), predictions unverifiable 3, bias vs SPY 21/32 (66%), bias after the open 12/25 (48%), against the gap 5/14 (36%)

## 2026-12-12 — generation 5
- live return since start: -8.41% over 51 days
- current score 0.03 (train 1.17, val 0.03, val DD -9.7%)
- best score 0.92 (train 0.92, val 0.99, val DD -6.6%) {'momentum_lookback': '63 -> 126', 'trend_sma': '50 -> 200', 'rsi_applies_to_holdings': 'False -> True', 'rank_buffer': '4 -> 0'}
- decision: ADOPT
- options: current score 0.86 (val 1.17, 24 val trades, options P&L +2,457); best 0.94 (val 0.96, 33 val trades, P&L +1,934) {'take_profit': '1.0 -> 0.4', 'stop_loss': '-0.3 -> -0.4'}
- options decision: keep (needs >= 20 validation trades and +0.15)
- briefing accuracy (record only, 50 days): predictions 67/91 (74%), predictions unverifiable 7, bias vs SPY 21/32 (66%), bias after the open 12/25 (48%), against the gap 7/18 (39%)

## 2026-12-19 — generation 5
- live return since start: -8.45% over 56 days
- current score 0.89 (train 0.89, val 1.00, val DD -7.1%)
- best score 0.89 (train 0.89, val 1.00, val DD -7.1%) 
- decision: keep
- stock search is report-only (since 2026-12-13); the old rule, tracked as a shadow since 2026-12-12 (0 switches): holding the live set; it would keep
- options: current score 0.88 (val 0.88, 24 val trades, options P&L +2,457); best 0.96 (val 0.96, 20 val trades, P&L +5,427) {'stop_loss': '-0.3 -> -0.4'}
- options decision: keep (needs >= 20 validation trades and +0.15)
- briefing accuracy (record only, 55 days): predictions 75/101 (74%), predictions unverifiable 7, bias vs SPY 21/32 (66%), bias after the open 12/25 (48%), against the gap 7/20 (35%)

## 2026-12-26 — generation 5
- live return since start: -7.68% over 60 days
- current score 0.76 (train 0.88, val 0.76, val DD -7.1%)
- best score 0.83 (train 0.83, val 0.92, val DD -6.6%) {'top_n': '5 -> 3', 'rank_buffer': '0 -> 4'}
- decision: keep
- stock search is report-only (since 2026-12-13); the old rule, tracked as a shadow since 2026-12-12 (0 switches): holding the live set; it would keep
- options: current score 0.56 (val 0.56, 24 val trades, options P&L +2,431); best 0.87 (val 0.87, 22 val trades, P&L +1,210) {'take_profit': '1.0 -> 0.6', 'stop_loss': '-0.3 -> -0.6', 'exit_dte': '14 -> 7'}
- options decision: ADOPT
- briefing accuracy (record only, 59 days): predictions 80/109 (73%), predictions unverifiable 7, bias vs SPY 21/32 (66%), bias after the open 12/25 (48%), against the gap 7/20 (35%)

## 2026-12-26, evening (by hand) — generation 6
- options: the ADOPT above was decided on option prices that had stopped on 2026-11-06; with the search repaired the same rule gives the same set (0.23 -> 0.59)
- options: no new positions from 2026-12-28 (`options.enabled` false, `paused_since`), the search reports only from now on (AUTO_ADOPT_OPTIONS False): daily experiment 23, research/2026-12-27-option-sleeve.md

## 2027-01-02 — generation 6
- live return since start: -9.31% over 64 days
- current score 0.21 (train 1.17, val 0.21, val DD -7.1%)
- best score 0.61 (train 0.88, val 0.61, val DD -6.0%) {'top_n': '5 -> 3', 'macro_scale': '1.0 -> 0.5', 'rank_buffer': '0 -> 4'}
- decision: keep
- stock search is report-only (since 2026-12-13); the old rule, tracked as a shadow since 2026-12-12 (1 switches): holding the live set; it would ADOPT {'top_n': '5 -> 3', 'macro_scale': '1.0 -> 0.5', 'rank_buffer': '0 -> 4'} (best 0.61)
- data to 2026-12-31
- options: current score 0.39 (val 0.39, 24 val trades, options P&L -979); best 0.39 (val 0.39, 24 val trades, P&L -979) 
- options decision: keep; report-only since 2026-12-27, the old rule would keep
- options entries paused since 2026-12-28: on paper 0 closed, +0, without the best three +0; the line to start again is not met
- briefing accuracy (record only, 63 days): predictions 85/117 (73%), predictions unverifiable 7, bias vs SPY 21/32 (66%), bias after the open 12/25 (48%), against the gap 7/20 (35%)

