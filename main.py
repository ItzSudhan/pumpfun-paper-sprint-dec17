"""Ebb laps: a low-risk pump.fun replay bot (agent-fun/replay/v2).

The minimum bar is a round trip of at least 0.01 SOL on each of 20 coins with drawdown under 50%;
an entry below it ranks under every entry that meets it. On the dev window no simple signal beats
the 1.25%-each-way curve fee once its luckiest coins are removed (graduation chasing, buy bursts,
dips, fresh-launch snipes and run-ups were all tried, and the kit's own momentum, reversion and
sniper pilots lose 0.46 to 9.4 SOL there), so this bot bets on nothing. It meets the bar at fee
cost and then holds cash:

  * One lap per coin: buy 0.01001 SOL (the minimum plus a margin for rounding), sell every token
    on the next batch after the buy lands. A bonding curve's price is a pure function of its
    reserves, so with no outside trade in between the buy and the sell cancel and the lap costs
    its fees alone: 2 x 1.25% of 0.01 SOL plus two 105,000-lamport transaction fees, ~0.000457 SOL.
  * Which curve: of those eligible now, the deepest first (most real SOL), since an outside trade
    of a given size moves a deep curve's price the least.
  * Eligibility widens in STEPS with time into the window (block_time, backed by a slot count):
    mature, quiet curves with 15 to 60 SOL first; then younger and smaller ones after 20 and 40
    minutes; any liquid curve after 90. On the dev window (a thin 1-in-16 sample of coins) the 20
    laps end about 1.7 hours in, well inside the 6-hour window; a denser window fills them sooner.
    Wider picks cost little: the mean price move over a lap is under 0.5% even on busy curves.
  * A refused buy frees its slot, a refused or failed sell is sent again, and a lap the replay
    closes at the curve's completion still counts as a round trip.

Deterministic: no wall clock, no randomness, only insertion-ordered dicts fed by the batches.
Run by the grader as ``python3 -P -s /bot/main.py``; the SDK shim is vendored in vendor/.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL
LAP = 10_010_000
COINS = 20
AT_ONCE = 4
# (from seconds, min age slots, real low, real high, min quiet slots)
STEPS = (
    (0, 1000, 15 * SOL, 60 * SOL, 40),
    (1200, 300, 3 * SOL, 60 * SOL, 10),
    (2400, 100, 3 * SOL // 2, 80 * SOL, 3),
    (5400, 0, 6 * SOL // 5, 80 * SOL, 0),
)
FLOOR = 6 * SOL // 5               # 1.2 SOL: its 1% size cap still clears a lap
ROUND_TRIP_MIN = 10_000_000
SLOTS_PER_SECOND = 4               # slots back up the block-time clock (dev runs ~4.7 a second)

ok = set()           # mints whose lap closed after a buy of at least ROUND_TRIP_MIN
used = set()         # mints already lapped
laps = {}            # mint -> [stage "buy"|"hold"|"sell", lamports bought]
cands = {}           # mints that traded with at least FLOOR of real reserve
clock = {"t0": None, "now": None, "slot0": None}


def seconds_in(state, batch):
    """Seconds into the window: by block_time, or by slots if those run further."""
    if clock["slot0"] is None:
        clock["slot0"] = state.slot
    for e in batch["events"]:
        t = e.get("block_time")
        if isinstance(t, int):
            clock["t0"] = t if clock["t0"] is None else clock["t0"]
            clock["now"] = t if clock["now"] is None else max(clock["now"], t)
    by_time = 0 if clock["t0"] is None else clock["now"] - clock["t0"]
    return max(by_time, (state.slot - clock["slot0"]) // SLOTS_PER_SECOND)


def on_batch(state, batch):
    elapsed = seconds_in(state, batch)
    for e in batch["events"]:
        if e["event"] == "TradeEvent" and e["mint"] not in used and int(e["real_quote_reserves"]) >= FLOOR:
            cands[e["mint"]] = None
    for f in batch["fills"]:
        lap = laps.get(f["mint"])
        if lap is None:
            continue
        if f["side"] == "buy":
            if f["status"] == "filled":
                lap[0], lap[1] = "hold", lap[1] + int(f["quote_lamports"])
            else:
                del laps[f["mint"]]
        elif f["status"] == "filled" and f["mint"] not in state.positions:
            if lap[1] >= ROUND_TRIP_MIN:
                ok.add(f["mint"])
            del laps[f["mint"]]
        else:
            lap[0] = "hold"
    if len(ok) >= COINS and not laps:
        return []

    orders = []
    for mint, lap in list(laps.items()):
        if lap[0] != "hold":
            continue
        if mint not in state.positions:
            # the replay closed it when the curve completed: a round trip all the same
            curve = state.curves.get(mint)
            if curve is not None and curve.complete and lap[1] >= ROUND_TRIP_MIN:
                ok.add(mint)
            del laps[mint]
            continue
        orders.append({"side": "sell", "mint": mint, "token_amount": state.positions[mint].token_amount,
                       "max_slippage_bps": 3000})
        lap[0] = "sell"
    caps = state.hello["caps"]
    room = min(AT_ONCE - len(laps), COINS - len(ok) - len(laps),
               caps["max_open_positions"] - state.committed_position_count(),
               caps["max_orders_per_batch"] - len(orders))
    if room <= 0:
        return orders
    _, age, lo, hi, quiet = [s for s in STEPS if elapsed >= s[0]][-1]
    ready = []
    for mint in list(cands):
        c = state.curves[mint]
        if mint in used or c.complete or c.real_quote_reserves < FLOOR:
            del cands[mint]
            continue
        if c.created_slot is None or state.slot - c.created_slot < age or not lo <= c.real_quote_reserves <= hi:
            continue
        if state.slot - c.reserves_slot < quiet or state.max_buy_lamports(mint) < LAP:
            continue
        ready.append((-c.real_quote_reserves, mint))
    ready.sort()                       # deepest curve first
    tx = state.tx_fee_lamports()
    free = state.free_cash_lamports()
    for _, mint in ready[:room]:
        if free < LAP + 2 * tx:
            break
        orders.append({"side": "buy", "mint": mint, "quote_lamports": LAP, "max_slippage_bps": 300})
        used.add(mint)
        laps[mint] = ["buy", 0]
        free -= LAP + 2 * tx
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
