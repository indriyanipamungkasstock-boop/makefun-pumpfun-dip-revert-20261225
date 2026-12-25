[![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b) [![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/indriyanipamungkasstock-boop/makefun-pumpfun-dip-revert-20261225/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b) [![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b/indriyanipamungkasstock-boop/makefun-pumpfun-dip-revert-20261225/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b)

# Pump.fun 6H Paper Sprint Bot — Dip Reversion

A deterministic paper-trading bot for the [Pump.fun 6H Paper Sprint (Dec 24 Alpha)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-24-476f775b) bounty on [make.fun](https://make.fun/). Paper money only — no real funds are ever traded, no deposits, no wallet needed at runtime.

## Strategy

Most pump.fun coins spike and then dump hard, and the dump usually overshoots. This bot buys the dip only once the tape itself shows the selling is exhausted and buyers are stepping back in — the opposite of chasing strength:

- **Dip:** price down at least 25% from the high of the last 40 trades, on a curve at least 60 slots old.
- **Stabilisation:** over the last 12 trades — net SOL inflow of at least +0.20 SOL, at least 5 buys from at least 4 distinct wallets, the tape ending on a buy, and price bounced at least 3% off the window low.
- **Liquidity:** real quote reserves between 1 and 80 SOL, so the 1%-of-reserve size cap still allows a real buy.

**Sizing:** one fixed buy of 0.04 SOL per coin, never pyramided. At most 5 positions open at once, at most 2 entries per curve.

**Exits (checked every batch):** take-profit at +8%, stop-loss at −8%, a fade exit when net SOL over the last 10 trades turns ≤ −0.30 SOL, an exit on any single sell of ≥ 0.5 SOL, and a maximum hold of 900 slots (~6 minutes). No trailing stop — the bounce is taken quickly or not at all.

**Guardrail pacing:** the run must end with round trips of ≥ 0.01 SOL on at least 20 distinct coins. When the bot's own coins lag the pace implied by block time over the 6-hour window, it opens tiny 0.02 SOL probe round-trips on the most liquid active curve and sells them as soon as the buy lands.

## Determinism

No clock, no environment reads, no unseeded randomness. The bot speaks `agent-fun/replay/v2` on stdin/stdout (`hello` → one reply per `batch` → `done`), iterates its curves and positions in first-seen order only, and always produces the same orders for the same input stream — so the two graded executions match byte for byte.

## Run

```
PYTHONHASHSEED=0 python3 -P -s main.py
```

Standard library only; Python 3.13 (the grader's runtime). The bot reads the harness's `hello` message for its capital, caps and fees — nothing is hard-coded from the competition.

## Files

- `main.py` — the whole bot: protocol shim wiring, curve tape, dip-reversion signal, exits, and guardrail pacing.
- `vendor/makefun_bot.py` — the kit's Python SDK shim, copied byte for byte from the bounty kit.
- `tests/test_bot.py` — local synthetic-stream test (no network, no kit data).
- `LICENSE` — MIT.
- `.makefun/owner.json` — claim file naming the entry's payout wallet.
