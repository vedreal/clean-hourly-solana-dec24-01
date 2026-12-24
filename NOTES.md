# Scoring map
- Metric: net PnL on forward 72h hourly bars (7 assets), higher better.
- Prize only if net PnL beats equal-weight buy-and-hold on the same window.
- Guardrails: at least 8 trades, max drawdown at most 25%.
- Caps: 25% weight per name, long only, fee 10 bps + slippage 5 bps per side,
  orders decided on bar k fill at bar k+1 open.

# Backtest (honest, rolling windows)
Dev dataset in the kit: 136 hourly bars per asset, all 7 down over the full
span, so dip-buying is tested in a falling, choppy regime and could be
flattered by it; the dip band and the cost-basis stop exist for the regime
where it is not. Method: rolling 72h windows starting every 4h from bar 24
to 64 (11 windows, overlapping), decide at close, fill next open, 15 bps
cost per side, 25% cap, flatten at the end. Compared against momentum
families, risk-adjusted ranking, hybrids and buy-and-hold; finalists
re-ran at 2x costs.

Key results (median window PnL on $10,000, windows beating buy-and-hold):
- buy-and-hold: median -299, mean -190, worst -497
- mean reversion 24h top2 reb6 (this bot's core): median -100, mean -12
  (best mean of every family tested), worst -255, beat buy-and-hold 11/11,
  about 30 trades, max drawdown 3.5%; at 2x costs median -182, still 11/11
- mean reversion top3 reb12: median -299, rejected (too slow, too broad)
- momentum 48h top2: median -26 but mean -29; a different animal, entered
  separately in the twin competition rather than blended (the blend was
  the worst family tested, median -192)

Guards added on top of the backtested core, each aimed at a failure the
dev window cannot show: only buy dips between -18% and -1.5% over 24h
(a collapse is not a dip; noise is not a dip), sell when the 24h return
recovers above +2% (the rebound is the trade), cut any position 8% under
cost. Cash when nothing is oversold beats buy-and-hold in a slide.

# Local simulation
Protocol-level simulation on the dev window (warmup 64 + 72 scored):
PnL about -$33 vs buy-and-hold about -$299, 19 trades, 0 rejected orders,
max drawdown about 2.4%. Deterministic: no clock, network or randomness.
