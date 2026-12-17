"""Ebb laps: a low-risk pump.fun replay bot (agent-fun/replay/v2), draft.

Meets the minimum bar (a round trip of at least 0.01 SOL on each of 20 coins, drawdown under 50%) at
fee cost and then holds cash: one 0.01001 SOL buy-then-sell lap per coin. Eligible curves widen with
time into the window so the 20 laps finish early even when coins are scarce.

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
FLOOR = 6 * SOL // 5

ok = set()
used = set()
laps = {}
cands = {}
times = []


def on_batch(state, batch):
    for e in batch["events"]:
        if isinstance(e.get("block_time"), int):
            times.append(e["block_time"]) if not times else None
            now = e["block_time"]
            if len(times) == 1:
                times.append(now)
            else:
                times[1] = max(times[1], now)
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
            if lap[1] >= 10_000_000:
                ok.add(f["mint"])
            del laps[f["mint"]]
        else:
            lap[0] = "hold"

    orders = []
    for mint, lap in laps.items():
        if lap[0] == "hold" and mint in state.positions:
            orders.append({"side": "sell", "mint": mint, "token_amount": state.positions[mint].token_amount,
                           "max_slippage_bps": 3000})
            lap[0] = "sell"
    room = min(AT_ONCE - len(laps), COINS - len(ok) - len(laps))
    if room <= 0 or len(times) < 2:
        return orders
    elapsed = times[1] - times[0]
    _, age, lo, hi, quiet = [s for s in STEPS if elapsed >= s[0]][-1]
    for mint in list(cands):
        if room <= 0:
            break
        c = state.curves[mint]
        if mint in used or c.complete or c.real_quote_reserves < FLOOR:
            del cands[mint]
            continue
        if c.created_slot is None or state.slot - c.created_slot < age or not lo <= c.real_quote_reserves <= hi:
            continue
        if state.slot - c.reserves_slot < quiet or state.max_buy_lamports(mint) < LAP:
            continue
        orders.append({"side": "buy", "mint": mint, "quote_lamports": LAP, "max_slippage_bps": 300})
        used.add(mint)
        laps[mint] = ["buy", 0]
        room -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
