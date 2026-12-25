"""Pump.fun 6H Paper Sprint bot -- dip reversion.

The idea is the opposite of chasing strength: most pump.fun coins spike and
then dump hard, and the dump usually overshoots. This bot buys the dip only
once the tape itself shows the selling is exhausted and buyers are stepping
back in, then takes a quick bounce and gets out. Paper money only.

Entry signal on one curve (all must hold):
  * the curve is at least MIN_AGE_SLOTS old (no blind launch sniping);
  * its price is down at least 25% from the high of its last 40 trades;
  * over its last 12 trades buyers are back: net SOL inflow at least
    +0.20 SOL, at least 5 buys from at least 4 distinct wallets, the tape
    ending on a buy, and the price has bounced at least 3% off the low of
    those 12 trades;
  * real quote reserves between 1 and 80 SOL, so the 1%-of-reserve size cap
    still allows a real buy and the curve is not about to complete.

Sizing: one fixed buy of 0.04 SOL per coin, never pyramided. At most 5
positions open at once (the harness cap), at most 2 entries per curve.

Exits (checked every batch, whole position sold at once):
  * take profit at +8% of cost, stop loss at -8% of cost;
  * fade: net SOL over the last 10 trades at or below -0.30 SOL;
  * any single sell of 0.5 SOL or more on the curve in this batch;
  * maximum hold of 900 slots (~6 minutes).

Guardrail pacing: the run must end with round trips of at least 0.01 SOL on
at least 20 distinct coins. When the bot's own coins lag the pace implied by
block time over the 6-hour window, it opens a tiny 0.02 SOL probe round trip
on the most liquid active curve and sells it as soon as the buy lands.

Determinism: no clock, no environment reads, no unseeded randomness. Curves
and positions are iterated in first-seen order only, so the two graded
executions produce the same orders byte for byte. The bot speaks
agent-fun/replay/v2 on stdin/stdout (hello -> one reply per batch -> done),
reading capital, caps and fees from the harness hello message.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot

LAMPORTS_PER_SOL = 1_000_000_000

# --- entry signal ---
LOOKBACK_TRADES = 40        # trades whose high the dip is measured against
DIP_RATIO = 0.75            # price now at most 75% of that high (>= 25% dip)
STAB_TRADES = 12            # stabilisation window (most recent trades)
STAB_MIN_NET_SOL = 0.20     # net SOL inflow over the stabilisation window
STAB_MIN_BUYS = 5           # buys inside the stabilisation window
STAB_MIN_BUYERS = 4         # distinct buying wallets inside it
STAB_BOUNCE = 1.03          # price now at least 3% above the window low
MIN_AGE_SLOTS = 60          # slots since CreateEvent before an entry
MIN_RQ_SOL = 1.0            # real quote reserves at entry, SOL
MAX_RQ_SOL = 80.0           # real quote reserves at entry, SOL

# --- sizing ---
BUY_SOL = 0.04              # one fixed buy per coin, never pyramided
BUY_SLIP_BPS = 1500
SELL_SLIP_BPS = 10000
MAX_ENTRIES_PER_CURVE = 2
COOLDOWN_SLOTS = 300        # slots to wait after an exit before re-entry

# --- exits ---
TAKE_PROFIT = 1.08          # close value / cost
STOP_LOSS = 0.92            # close value / cost
MAX_HOLD_SLOTS = 900        # ~6 minutes
FADE_TRADES = 10            # fade window (most recent trades)
FADE_MAX_NET_SOL = -0.30    # exit when net SOL over it is at or below this
BIG_SELL_SOL = 0.5          # exit on any single sell this big in a batch

# --- guardrail pacing ---
PROBE_SOL = 0.02
TARGET_COINS = 25
WINDOW_SECONDS = 21600      # the 6-hour window, for pacing only


class Tape:
    """One curve's recorded tape, kept in arrival order."""

    __slots__ = ("created", "trades", "complete", "entries", "last_exit")

    def __init__(self):
        self.created = None      # slot of its CreateEvent, if seen
        self.trades = []         # (slot, is_buy, sol_lamports, user, price)
        self.complete = False    # its CompleteEvent arrived
        self.entries = 0         # entries taken on this curve
        self.last_exit = -10**12  # slot of the last exit from this curve


class Held:
    """One open position, as this bot tracks it."""

    __slots__ = ("opened_slot", "peak_ratio")

    def __init__(self, opened_slot):
        self.opened_slot = opened_slot
        self.peak_ratio = 0.0


def price_of(curve):
    """Current price as quote per token from the virtual reserves."""
    if curve is None or curve.virtual_token_reserves <= 0:
        return None
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def tape_price(event):
    """Price right after one recorded trade, from the event's reserves."""
    vt = int(event["virtual_token_reserves"])
    if vt <= 0:
        return None
    return int(event["virtual_sol_reserves"]) / vt


class DipReversionBot:
    """Stateful dip-reversion strategy; one instance per run."""

    def __init__(self):
        self.tapes = {}          # mint -> Tape, first-seen order
        self.held = {}           # mint -> Held, first-seen order
        self.probes = {}         # mint -> "buying" | "selling"
        self.probe_buy_ids = {}  # client_id -> mint, for probe buy fills
        self.my_fills = 0        # own filled orders (harness closes excluded)
        self.my_coins = set()    # mints own fills touched (len() only)
        self.first_ts = None     # timestamp of the first event seen
        self.last_ts = None      # timestamp of the latest event seen

    # -- tape bookkeeping -------------------------------------------------

    def tape_of(self, mint):
        tape = self.tapes.get(mint)
        if tape is None:
            tape = Tape()
            self.tapes[mint] = tape
        return tape

    def record_events(self, batch):
        """Fold this batch's events into the tapes."""
        for event in batch["events"]:
            kind = event["event"]
            mint = event["mint"]
            tape = self.tape_of(mint)
            if kind == "CreateEvent":
                tape.created = event["slot"]
            elif kind == "TradeEvent":
                price = tape_price(event)
                if price is not None:
                    tape.trades.append(
                        (
                            event["slot"],
                            bool(event["is_buy"]),
                            int(event["sol_amount"]),
                            event["user"],
                            price,
                        )
                    )
                    if len(tape.trades) > LOOKBACK_TRADES + STAB_TRADES:
                        del tape.trades[: len(tape.trades) - (LOOKBACK_TRADES + STAB_TRADES)]
                ts = int(event["timestamp"])
                if self.first_ts is None:
                    self.first_ts = ts
                self.last_ts = ts
            else:  # CompleteEvent
                tape.complete = True

    def record_fills(self, batch):
        """Count own fills and advance probe round trips."""
        for fill in batch["fills"]:
            cid = fill["client_id"]
            if cid.startswith("_"):
                continue  # a harness close, not one of my orders
            if fill["status"] == "filled":
                self.my_fills += 1
                self.my_coins.add(fill["mint"])
                mint = self.probe_buy_ids.pop(cid, None)
                if mint is not None and self.probes.get(mint) == "buying":
                    self.probes[mint] = "selling"
            else:
                # A rejected/failed probe buy must not block later probes.
                mint = self.probe_buy_ids.pop(cid, None)
                if mint is not None and self.probes.get(mint) == "buying":
                    del self.probes[mint]

    # -- pricing ----------------------------------------------------------

    def close_ratio(self, state, mint, holding):
        """Position value net of sell fees and tx fee, over its cost."""
        curve = state.curves.get(mint)
        price = price_of(curve)
        if price is None:
            return None
        value = holding.token_amount * price  # lamports
        fees = state.hello["fees"]
        fee_bps = int(fees["protocol_bps_fallback"]) + int(fees["creator_bps_fallback"])
        proceeds = value * (1.0 - fee_bps / 10000.0) - state.tx_fee_lamports()
        if holding.cost_lamports <= 0:
            return None
        return proceeds / holding.cost_lamports

    # -- entry signal ------------------------------------------------------

    def entry_ok(self, state, mint, tape):
        """True when this curve's tape earns a dip-reversion buy now."""
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            return False
        if tape.created is None:
            return False
        if state.slot - tape.created < MIN_AGE_SLOTS:
            return False
        if tape.entries >= MAX_ENTRIES_PER_CURVE:
            return False
        if state.slot - tape.last_exit < COOLDOWN_SLOTS:
            return False
        rq_sol = curve.real_quote_reserves / LAMPORTS_PER_SOL
        if rq_sol < MIN_RQ_SOL or rq_sol > MAX_RQ_SOL:
            return False
        trades = tape.trades
        if len(trades) < STAB_TRADES:
            return False
        # The dip: price now at most 75% of the high of the last 40 trades.
        window = trades[-LOOKBACK_TRADES:]
        high = max(t[4] for t in window)
        now = trades[-1][4]
        if now > DIP_RATIO * high:
            return False
        # Stabilisation: buyers stepping back in over the last 12 trades.
        stab = trades[-STAB_TRADES:]
        net_sol = 0.0
        buys = 0
        buyers = {}
        low = None
        for _slot, is_buy, sol, user, price in stab:
            if is_buy:
                buys += 1
                buyers[user] = buyers.get(user, 0) + sol
                net_sol += sol / LAMPORTS_PER_SOL
            else:
                net_sol -= sol / LAMPORTS_PER_SOL
            low = price if low is None else min(low, price)
        if buys < STAB_MIN_BUYS or len(buyers) < STAB_MIN_BUYERS:
            return False
        if net_sol < STAB_MIN_NET_SOL:
            return False
        if not stab[-1][1]:
            return False  # the tape must end on a buy: buyers in control now
        if now < STAB_BOUNCE * low:
            return False
        return True

    def exit_reason(self, state, batch, mint, tape, held, ratio):
        """Why this position should be sold now, or None to keep holding."""
        if ratio is not None and ratio >= TAKE_PROFIT:
            return "take-profit"
        if ratio is not None and ratio <= STOP_LOSS:
            return "stop-loss"
        if state.slot - held.opened_slot >= MAX_HOLD_SLOTS:
            return "max-hold"
        # Fade: net SOL over the last 10 trades has turned negative again.
        recent = tape.trades[-FADE_TRADES:]
        net_sol = 0.0
        for _slot, is_buy, sol, _user, _price in recent:
            net_sol += sol / LAMPORTS_PER_SOL if is_buy else -sol / LAMPORTS_PER_SOL
        if net_sol <= FADE_MAX_NET_SOL:
            return "fade"
        # A single big sell in this batch means the dump is resuming.
        for event in batch["events"]:
            if (
                event["event"] == "TradeEvent"
                and event["mint"] == mint
                and not event["is_buy"]
                and int(event["sol_amount"]) >= BIG_SELL_SOL * LAMPORTS_PER_SOL
            ):
                return "big-sell"
        return None

    # -- guardrail pacing --------------------------------------------------

    def probe_needed(self):
        """True when own distinct coins lag the pace over the window."""
        if len(self.my_coins) >= TARGET_COINS:
            return False
        if self.first_ts is None or self.last_ts is None:
            return False
        elapsed = self.last_ts - self.first_ts
        if elapsed <= 0:
            return False
        expected = TARGET_COINS * min(1.0, elapsed / WINDOW_SECONDS)
        return len(self.my_coins) < expected

    def pick_probe(self, state):
        """Most liquid active curve with no position and no probe running."""
        best_mint = None
        best_rq = 0
        for mint, curve in state.curves.items():
            if curve.complete or mint in self.held or mint in self.probes:
                continue
            if curve.real_quote_reserves <= best_rq:
                continue
            if state.max_buy_lamports(mint) < PROBE_SOL * LAMPORTS_PER_SOL:
                continue
            best_mint = mint
            best_rq = curve.real_quote_reserves
        return best_mint

    # -- main callback ------------------------------------------------------

    def on_batch(self, state, batch):
        self.record_events(batch)
        self.record_fills(batch)

        # Sync open positions with the account the harness reports.
        for mint in list(self.held):
            if mint not in state.positions:
                self.tape_of(mint).last_exit = state.slot
                del self.held[mint]
        for mint in state.positions:
            if mint not in self.held:
                self.held[mint] = Held(state.slot)

        orders = []
        max_orders = state.hello["caps"]["max_orders_per_batch"]
        max_positions = state.hello["caps"]["max_open_positions"]

        # 1. Exits first: every held position is checked each batch.
        for mint, held in list(self.held.items()):
            holding = state.positions.get(mint)
            if holding is None:
                continue
            ratio = self.close_ratio(state, mint, holding)
            if ratio is not None and ratio > held.peak_ratio:
                held.peak_ratio = ratio
            tape = self.tape_of(mint)
            reason = self.exit_reason(state, batch, mint, tape, held, ratio)
            if reason is not None:
                orders.append(
                    {
                        "side": "sell",
                        "mint": mint,
                        "token_amount": holding.token_amount,
                        "max_slippage_bps": SELL_SLIP_BPS,
                    }
                )
                print(f"exit {mint[:8]} {reason} ratio={ratio}", file=sys.stderr)

        # 2. Entries: dip-reversion buys while a position slot is free.
        if state.committed_position_count() < max_positions:
            for mint, tape in self.tapes.items():
                if len(orders) >= max_orders:
                    break
                if mint in self.held or mint in self.probes:
                    continue
                if any(
                    p.order["side"] == "buy" and p.order["mint"] == mint
                    for p in state.pending.values()
                ):
                    continue
                if not self.entry_ok(state, mint, tape):
                    continue
                cap = state.max_buy_lamports(mint)
                size = min(int(BUY_SOL * LAMPORTS_PER_SOL), cap)
                if size < int(0.01 * LAMPORTS_PER_SOL):
                    continue
                if state.free_cash_lamports() < size + state.tx_fee_lamports():
                    continue
                orders.append(
                    {
                        "side": "buy",
                        "mint": mint,
                        "quote_lamports": size,
                        "max_slippage_bps": BUY_SLIP_BPS,
                    }
                )
                tape.entries += 1
                print(f"enter {mint[:8]} buy={size}", file=sys.stderr)
                if state.committed_position_count() + len(
                    [o for o in orders if o["side"] == "buy"]
                ) >= max_positions:
                    break

        # 3. Guardrail probes: one tiny round trip when coins lag the pace.
        if self.probe_needed() and not self.probes:
            mint = self.pick_probe(state)
            if mint is not None and len(orders) < max_orders:
                if state.free_cash_lamports() >= int(PROBE_SOL * LAMPORTS_PER_SOL) + state.tx_fee_lamports():
                    cid = state.client_id()
                    self.probes[mint] = "buying"
                    self.probe_buy_ids[cid] = mint
                    orders.append(
                        {
                            "side": "buy",
                            "client_id": cid,
                            "mint": mint,
                            "quote_lamports": int(PROBE_SOL * LAMPORTS_PER_SOL),
                            "max_slippage_bps": BUY_SLIP_BPS,
                        }
                    )
                    print(f"probe buy {mint[:8]}", file=sys.stderr)

        # 4. Sell any probe whose buy has landed.
        sold_mints = {o["mint"] for o in orders if o["side"] == "sell"}
        for mint, stage in list(self.probes.items()):
            if stage != "selling":
                continue
            if mint in sold_mints:
                # The exit step already sold this position this batch.
                del self.probes[mint]
                continue
            holding = state.positions.get(mint)
            if holding is None:
                del self.probes[mint]
                continue
            if len(orders) >= max_orders:
                break
            orders.append(
                {
                    "side": "sell",
                    "mint": mint,
                    "token_amount": holding.token_amount,
                    "max_slippage_bps": SELL_SLIP_BPS,
                }
            )
            del self.probes[mint]
            print(f"probe sell {mint[:8]}", file=sys.stderr)

        return orders

    def on_done(self, state, done):
        cash = state.cash / LAMPORTS_PER_SOL
        start = int(state.hello["capital"]["lamports"]) / LAMPORTS_PER_SOL
        print(
            f"done: batches={state.seq + 1} cash={cash:.4f} SOL "
            f"start={start:.2f} SOL fills={self.my_fills} "
            f"coins={len(self.my_coins)} positions={len(state.positions)}",
            file=sys.stderr,
        )


def main():
    bot = DipReversionBot()
    makefun_bot.run(bot.on_batch, on_done=bot.on_done)


if __name__ == "__main__":
    main()
