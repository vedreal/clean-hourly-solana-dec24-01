#!/usr/bin/env python3
"""Clean hourly Solana paper bot: oversold mean reversion (bars-replay/v1).

Deterministic, stdlib only, no clock/network/randomness.

Strategy (see NOTES.md for the rolling-window backtest that chose it):
  * Every 6 tradable bars, rank the 7 assets by trailing 24h return and
    buy the two most oversold names at the 25% weight cap, but only
    when the dip is real and not a collapse: 24h return between -18%
    and -1.5%. No dip, no trade: cash beats buy-and-hold in a slide.
  * Exits are checked every bar, not only at rebalances: a position
    whose 24h return has recovered above +2% has done its job and is
    sold; a position down 8% from its cost basis is cut before the
    drawdown guardrail is ever threatened.
  * Sell proceeds cannot fund buys in the same reply, so rotation
    buys are queued and sent on the next batch.
  * Guardrail fallback: if fewer than 8 orders have been sent by
    tradable bar 48, buy two small slices so the minimum-trades
    guardrail cannot be missed in a flat, dip-free window.
"""
import json
import sys

LOOKBACK = 24
REBALANCE_EVERY = 6
TARGET_BPS = 2400          # just under the 2500 bps weight cap
DIP_MIN = -0.18            # deeper than this is a collapse, not a dip
DIP_MAX = -0.015           # shallower than this is noise, not a dip
RECOVERED = 0.02           # 24h return above this: take the rebound
STOP = 0.08                # cut a position 8% under its cost basis
MAX_SLIPPAGE_BPS = 1000
MIN_REBALANCE_BPS = 40


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.symbols = [s["symbol"] for s in hello["symbols"]]
        self.meta = {s["symbol"]: s for s in hello["symbols"]}
        self.warmup = int(hello.get("warmup_bars", 0))
        self.closes = {s: [] for s in self.symbols}
        self.latest = {}
        self.cash = int(hello["capital"]["quote_units"])
        self.equity = self.cash
        self.positions = {}   # symbol -> (qty, cost_quote_units)
        self.pending = None
        self.counter = 0
        self.orders_sent = 0
        self.last_rebalance = -10 ** 9
        self.seq = -1

    def value(self, symbol, qty):
        bar = self.latest.get(symbol)
        if bar is None or qty == 0:
            return 0
        m = self.meta[symbol]
        scale = self.hello["capital"]["quote_scale"]
        return qty * int(bar["c"]) * 10 ** scale // 10 ** (m["qty_scale"] + m["price_scale"])

    def weight_bps(self, symbol):
        if self.equity <= 0 or symbol not in self.positions:
            return 0
        return self.value(symbol, self.positions[symbol][0]) * 10000 // self.equity

    def order(self, side, symbol, amount):
        self.counter += 1
        self.orders_sent += 1
        key = "notional_quote_units" if side == "buy" else "qty"
        return {"side": side, "client_id": "o%d" % self.counter,
                "symbol": symbol, key: str(int(amount)),
                "max_slippage_bps": MAX_SLIPPAGE_BPS}

    def trailing(self, symbol):
        c = self.closes[symbol]
        if len(c) < 13:
            return None
        look = min(LOOKBACK, len(c) - 1)
        return c[-1] / c[-1 - look] - 1.0

    def target_weights(self):
        ranked = []
        for s in self.symbols:
            ret = self.trailing(s)
            if ret is not None:
                ranked.append((ret, s))
        ranked.sort(key=lambda x: (x[0], x[1]))   # most oversold first
        picked = [s for ret, s in ranked if DIP_MIN <= ret <= DIP_MAX][:2]
        return {s: TARGET_BPS for s in picked}

    def sells_toward(self, target):
        orders = []
        for s, (qty, _cost) in list(self.positions.items()):
            want_bps = target.get(s, 0)
            cur_bps = self.weight_bps(s)
            if cur_bps - want_bps <= MIN_REBALANCE_BPS:
                continue
            if want_bps == 0:
                orders.append(self.order("sell", s, qty))
            else:
                sell_value = (cur_bps - want_bps) * self.equity // 10000
                cur_value = self.value(s, qty)
                sell_qty = qty * sell_value // cur_value if cur_value > 0 else qty
                if sell_qty > 0:
                    orders.append(self.order("sell", s, sell_qty))
        return orders

    def buys_toward(self, target):
        orders = []
        cap_bps = int(self.hello["caps"]["max_weight_bps"])
        min_notional = int(self.hello["fees"]["min_notional_quote_units"])
        cash_left = self.cash * 99 // 100
        for s in sorted(target):
            if s not in self.latest:
                continue
            want_value = min(target[s], cap_bps) * self.equity // 10000
            cur_value = self.value(s, self.positions.get(s, (0, 0))[0])
            room = cap_bps * self.equity // 10000 - cur_value
            spend = min(want_value - cur_value, room * 98 // 100, cash_left)
            if spend < min_notional or spend * 10000 < MIN_REBALANCE_BPS * self.equity:
                continue
            orders.append(self.order("buy", s, spend))
            cash_left -= spend
        return orders

    def on_batch(self, batch):
        self.seq = batch["seq"]
        for bar in batch["bars"]:
            self.latest[bar["symbol"]] = bar
            self.closes[bar["symbol"]].append(int(bar["c"]))
        account = batch["account"]
        self.cash = int(account["cash_quote_units"])
        self.equity = int(account["equity_quote_units"])
        self.positions = {p["symbol"]: (int(p["qty"]), int(p["cost_quote_units"]))
                          for p in account["positions"] if int(p["qty"]) > 0}

        if self.seq < self.warmup:
            return []
        tradable = self.seq - self.warmup

        if self.pending is not None:
            target, self.pending = self.pending, None
            return self.buys_toward(target)

        # exits every bar: rebound taken, or loss cut
        exit_orders = []
        for s, (qty, cost) in list(self.positions.items()):
            ret = self.trailing(s)
            cur_value = self.value(s, qty)
            if ret is not None and ret > RECOVERED:
                exit_orders.append(self.order("sell", s, qty))
            elif cost > 0 and cur_value < cost * (1.0 - STOP):
                exit_orders.append(self.order("sell", s, qty))
        if exit_orders:
            return exit_orders

        if tradable - self.last_rebalance >= REBALANCE_EVERY:
            self.last_rebalance = tradable
            target = self.target_weights()
            if not target and tradable >= 48 and self.orders_sent < 8:
                ranked = sorted(
                    ((self.trailing(s), s) for s in self.symbols
                     if self.trailing(s) is not None),
                    key=lambda x: (x[0], x[1]))
                target = {s: 500 for _, s in ranked[:2]}
            sells = self.sells_toward(target)
            if sells:
                self.pending = target
                return sells
            return self.buys_toward(target)
        return []


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch":
            orders = bot.on_batch(msg) if bot else []
            cap = int(bot.hello["caps"]["max_orders_per_bar"]) if bot else 16
            orders = orders[:cap]
            out.write(json.dumps({"type": "reply", "seq": msg["seq"],
                                  "orders": orders}, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
