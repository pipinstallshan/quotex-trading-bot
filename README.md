# Quotex Trading Bot

An RSI-fade binary options bot. A paper simulator decides every trade on live
MetaTrader 5 prices, and a mirror places the same trade on a **Quotex demo
account** by sending orders straight down the page's WebSocket. There is no UI
clicking anywhere.

> **Research project, demo only.** The mirror checks the account is a demo
> before every single order and refuses otherwise. The strategy is **not
> proven profitable**. Binary options are a high-risk product, and nothing
> here is financial advice.

## How it works

```
 MetaTrader 5 (prices)                          Quotex (demo account)
        │                                                  ▲
        ▼                                                  │ orders/open
 binary-bot/paper.py ──► state/open.json ──► quotex-bot/qx_mirror.py
   decides & records          (tailed)          places, confirms, logs
        │                                                  │
        └──────────────► dashboard :8766 ◄─── qx_trades / qx_signals
```

- **Paper bot** (`binary-bot/`): computes the signal on closed 1-minute bars,
  records every trade, and settles it on the broker's candle close. It never
  places an order. Its record is the measurement of the strategy.
- **Mirror** (`quotex-bot/qx_mirror.py`): tails `open.json` and places each new
  position on Quotex. It owns the only live socket, so it also samples the
  payout table every 2 minutes for everything else to read.
- **Watcher** (`quotex-bot/qx_watch.py`): reports only problems: a paper trade
  never sent (`NOTSENT`), an order the broker never confirmed (`NOFILL`), or a
  confirmed order with no close recorded (`LOST`). Silence means healthy.

## The strategy

| | |
|---|---|
| Signal | RSI(14) on 1-minute bars: below 30 → **CALL**, above 70 → **PUT** |
| Expiry | 5 bars = 300 seconds, matched exactly on Quotex |
| Instruments | the 22 Quotex offers as real (non-OTC) and MT5 can price: 20 FX pairs, gold, silver |
| Hours | 12:00–21:00 UTC (London/New York overlap plus New York) |
| Payout gate | only pairs **granting** ≥ 80% at that moment |
| Zone rule | a signal fired right on the prior 4-hour support/resistance zone is placed in the **opposite** direction |
| Stake | $1 per trade on Quotex; $10 notional in the paper record |

**Granted, not table, payout.** Quotex's asset table understates what a
5-minute contract pays: across measured fills the broker granted a median
2–5 points more. The gate uses a payout actually granted on that pair in the
last 10 minutes if there is one, otherwise the table plus the measured gap
(`binary-bot/qxpayouts.py`).

**Breakeven.** A binary win pays the payout and a loss costs the whole stake,
so the win rate needed is `1 / (1 + payout)`: 55.6% at 80%, 52.6% at 90%.

## What the data says so far

On 2,157 historical trades matching the current setup, scored at a 90% payout:
**54.5% win rate against 52.6% needed.** That is a lead, not a result.
It rests on about two weeks of data, and the trading hours were partly chosen
by looking at the same history.

Tested and rejected, with the scripts kept so they can be rerun on new data:

| Idea | Result | Script |
|---|---|---|
| Only trade with the 15-minute trend | 54.8% with vs 54.3% against; no difference | `rules_test.py` |
| Fair value gaps | only 2% of signals fire inside one; no difference | `rules_test.py` |
| Daily stop-loss | lower profit **and** a worse worst day | `rules_test.py` |
| Daily profit target | more green days, about half the profit (coded, off) | `rules_test.py` |
| Cap on open trades | lower profit at every level | `rules_test.py` |
| Stronger RSI signals only | trend in the right direction, not significant | `rsi_strength.py` |
| Fade on a support/resistance zone | 43.8% win rate; led to the reversal rule | `sr_test.py` |

## Setup (Windows)

1. Python 3.10+, then `pip install -r requirements.txt`
2. MetaTrader 5 logged in to a demo account. Copy
   `trading-bot/mt5_credentials.example.json` to `mt5_credentials.json` and
   fill it in. This file is git-ignored.
3. Google Chrome at the default install path.
4. Run `quotex-bot\chrome.bat` and log in to Quotex **demo** in the window it
   opens. The profile is kept in `quotex-bot/state/qx_profile`, so this is
   needed once.

## Running

Start each launcher in its own window, in this order:

```
quotex-bot\chrome.bat      Chrome with the Quotex session (port 9223)
binary-bot\start.bat       paper bot + dashboard at http://localhost:8766
quotex-bot\mirror.bat      places trades on Quotex
quotex-bot\watch.bat       miss watcher, logs to quotex-bot\state\watch.log
```

Each `.bat` restarts its program if it exits. Start them from Explorer or a
normal terminal, **not** from a process that will later be closed: anything
launched as a child of another program dies with it.

The computer has to stay awake for the whole window. A laptop with its lid
closed freezes every bot until it wakes.

Only **one** process may drive the Quotex page. Two scripts attached to the
same page will reload it under each other and kill the socket.

## Tests

```
cd binary-bot
python test_qxlink.py       Quotex fills joined to the paper record (17)
python test_qxpayouts.py    granted-payout gate (12)
python test_zone.py         support/resistance zone (11)
```

None of them touch Quotex or the live state.

## Files

| | |
|---|---|
| `binary-bot/paper.py` | the paper simulator |
| `binary-bot/signals.py` | watchlist, hours, payout gate, zone function |
| `binary-bot/qxpayouts.py` | granted-payout estimate shared by every gate |
| `binary-bot/qxlink.py` | joins Quotex fills into the paper record |
| `binary-bot/dashboard.py` | dashboard |
| `quotex-bot/qx_live.py` | Quotex socket client: payouts, bars, orders |
| `quotex-bot/qx_mirror.py` | places what the paper bot opens |
| `quotex-bot/PROTOCOL.md` | the Quotex wire protocol, decoded from live capture |
| `trading-bot/broker_mt5.py` | MetaTrader 5 adapter (kept at this path so imports are unchanged) |
| `sync.py` | refreshes this repo from the working folders, with a secret scan |
