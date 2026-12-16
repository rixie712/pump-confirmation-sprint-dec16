"""Confirmation momentum bot for the Pump.fun 6H paper sprint, Dec 16.

Written fresh for this sprint. Idea: a single hot batch is usually a
spike that dumps, so a coin must qualify in two separate batches
before we buy. Qualification means repeated trades, real SOL already
in the curve, and price lifted well off creation. Exits are a
take-profit, a stop-loss, and a time stop so dead coins free slots.
Fully deterministic: no clock, no randomness, insertion order only.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

STAKE_LAMPORTS = 70_000_000       # 0.07 SOL paper per entry (fewer, confirmed entries)
MIN_BUY_LAMPORTS = 10_000_000     # skip dust-sized fills
CONFIRM_BATCHES = 2               # must qualify twice before buying
MIN_TRADES = 15                   # demand must repeat, not spike once
MIN_REAL_QUOTE = 2_000_000_000    # at least 2 real SOL in the curve
MIN_LIFT_BPS = 12_500             # price at least 1.25x creation price
MAX_AGE_SLOTS = 6_000             # only chase fresh momentum
TAKE_PROFIT_BPS = 19_000          # sell at 1.9x entry price
STOP_LOSS_BPS = 6_500             # sell at 0.65x entry price
MAX_HOLD_SLOTS = 15_000           # time stop frees the slot
MAX_SLIPPAGE_BPS = 1_500

birth_price = {}   # mint -> (virtual_quote, virtual_token) at CreateEvent
sightings = {}     # mint -> batches where it qualified
settled = set()    # mints bought or permanently skipped
bought_at = {}     # mint -> slot of our buy decision


def lift_bps(curve, base_quote, base_token):
    """Current curve price over a base price, in basis points."""
    if base_quote <= 0 or base_token <= 0 or curve.virtual_token_reserves <= 0:
        return 0
    return curve.virtual_quote_reserves * base_token * 10_000 // (
        curve.virtual_token_reserves * base_quote
    )


def exit_orders(state, caps):
    orders = []
    for mint, holding in list(state.positions.items()):
        curve = state.curves.get(mint)
        if curve is None or curve.complete or holding.token_amount <= 0:
            continue
        if any(p.order["mint"] == mint for p in state.pending.values()):
            continue
        ratio = lift_bps(curve, holding.cost_lamports, holding.token_amount)
        held = state.slot - bought_at.get(mint, state.slot)
        if ratio >= TAKE_PROFIT_BPS or ratio <= STOP_LOSS_BPS or held >= MAX_HOLD_SLOTS:
            orders.append({
                "side": "sell",
                "mint": mint,
                "token_amount": holding.token_amount,
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
            if len(orders) >= caps["max_orders_per_batch"]:
                break
    return orders


def qualifies(state, mint, base_quote, base_token):
    curve = state.curves.get(mint)
    if curve is None or curve.complete:
        return False
    age = state.slot - (curve.created_slot or state.slot)
    if age > MAX_AGE_SLOTS:
        return False
    if curve.trades < MIN_TRADES or curve.real_quote_reserves < MIN_REAL_QUOTE:
        return False
    return lift_bps(curve, base_quote, base_token) >= MIN_LIFT_BPS


def on_batch(state, batch):
    caps = state.hello["caps"]
    for event in batch["events"]:
        if event["event"] == "CreateEvent":
            birth_price[event["mint"]] = (
                int(event["virtual_quote_reserves"]),
                int(event["virtual_token_reserves"]),
            )

    orders = exit_orders(state, caps)
    fee = state.tx_fee_lamports()
    cash = state.free_cash_lamports()
    slots = caps["max_open_positions"] - state.committed_position_count()

    for mint, (base_quote, base_token) in list(birth_price.items()):
        if len(orders) >= caps["max_orders_per_batch"] or slots <= 0:
            break
        if mint in settled or mint in state.positions:
            continue
        curve = state.curves.get(mint)
        if curve is None or curve.complete:
            settled.add(mint)
            continue
        age = state.slot - (curve.created_slot or state.slot)
        if age > MAX_AGE_SLOTS:
            settled.add(mint)
            continue
        if not qualifies(state, mint, base_quote, base_token):
            sightings[mint] = 0
            continue
        sightings[mint] = sightings.get(mint, 0) + 1
        if sightings[mint] < CONFIRM_BATCHES:
            continue
        amount = min(state.max_buy_lamports(mint), STAKE_LAMPORTS)
        settled.add(mint)
        if amount < MIN_BUY_LAMPORTS or cash < amount + fee:
            continue
        orders.append({
            "side": "buy",
            "mint": mint,
            "quote_lamports": amount,
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        })
        bought_at[mint] = state.slot
        cash -= amount + fee
        slots -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
