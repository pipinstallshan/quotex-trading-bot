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
- **Supervisor** (`quotex-bot/supervisor.py`): starts all of the above and keeps
  them running. See [Running](#running).

## The strategy

| | |
|---|---|
| Signal | RSI(14) on 1-minute bars: below 30 → **CALL**, above 70 → **PUT** |
| Expiry | 5 bars = 300 seconds, matched exactly on Quotex |
| Instruments | the 22 Quotex offers as real (non-OTC) and MT5 can price: 20 FX pairs, gold, silver |
| Hours | 12:00–21:00 UTC (London/New York overlap plus New York) |
| Payout gate | only pairs **granting** ≥ 80% at that moment |
| Zones | distance to the prior 4-hour support/resistance zone is recorded on every trade for analysis; it does not change any trade |
| Timing | placed at the bar close or not at all: skipped if more than 3 s late (6 s for the Quotex order), judged on the broker's clock as well as the PC's; bars that closed before the bot started are never traded |
| Stake | Flat stake (no martingale): default $1 per trade on Quotex; $10 notional in the paper record |

**Granted, not table, payout.** Quotex's asset table understates what a
5-minute contract pays: across measured fills the broker granted a median
2–5 points more. The gate uses a payout actually granted on that pair in the
last 10 minutes if there is one, otherwise the table plus the measured gap
(`binary-bot/qxpayouts.py`).

For safety, the **trade/no-trade gate uses a conservative calibration**
(lower-quantile table→granted offset) so it does not overestimate payout.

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
| Fade on a support/resistance zone | 43.8% win rate historically; skipping and reversing were both tried and dropped | `sr_test.py` |

## Setup (Windows)

1. Python 3.10+, then `pip install -r requirements.txt`
2. MetaTrader 5 open and logged in to a **demo** account. The paper bot
   attaches to it and only reads prices. Optionally, copy
   `binary-bot/mt5_credentials.example.json` to `mt5_credentials.json` to make
   it log in to a specific account; that file is git-ignored.
3. Google Chrome at the default install path.
4. Run `quotex-bot\chrome.bat` and log in to Quotex **demo** in the window it
   opens. The profile is kept in `quotex-bot/state/qx_profile`, so this is
   needed once.

## Running

Start **one** thing: `quotex-bot\supervisor.bat`. It opens each bot in its own
window and checks every 5 seconds that each one is working, not just open:

| Problem | What the supervisor does |
|---|---|
| a bot crashes | restarts it (back in ~15 s) |
| a bot freezes but stays open | its heartbeat goes stale, so it is restarted (~2.5 min) |
| the computer sleeps and wakes | restarts the mirror, since the Quotex socket does not survive sleep |
| Chrome or MetaTrader 5 closes | relaunches it |
| a second copy of a bot appears | closes it; two mirrors on one Quotex page break each other |
| the supervisor itself dies | `supervisor.bat` restarts it, and it adopts the running bots |
| Quotex logged out, on the live account, or a bot keeps crashing | Windows notification |

**It only runs during the trading session.** On weekdays it starts everything
at 11:45 UTC, 15 minutes before trading opens at 12:00, and closes the bots and
the Quotex Chrome at 21:20 UTC, 20 minutes after trading ends so the last
5-minute trades settle and get checked. Weekends are skipped. In between, the
supervisor waits quietly and MetaTrader 5 is left alone. The hours come from
`TRADE_FROM_HOUR` / `TRADE_TO_HOUR` (sourced from `bot_config.py`).

### Risk limits (demo safety)

The mirror and live path can enforce additional demo-only risk stops via env vars:

- `BOT_DAILY_LOSS_LIMIT`: stop placing after realised P&L for the UTC day reaches \(-limit\) (default **10.0**)
- `BOT_MAX_CONSECUTIVE_LOSSES`: stop placing after N consecutive realised losses (default **6**)
- `BOT_MIN_BALANCE`: refuse new trades when the demo balance is below this (default **20.0**)
- `BOT_QX_MAX_OPEN_TRADES`: cap total open trades (mirror and `qx_live.py --live`)

These only ever **refuse** trades; they do not change stake sizing.

To explicitly disable any one of the three limits, set it to `0` or `off`:

- `BOT_DAILY_LOSS_LIMIT=0` (or `off`)
- `BOT_MAX_CONSECUTIVE_LOSSES=0` (or `off`)
- `BOT_MIN_BALANCE=0` (or `off`)

### PUT-only frozen-rules experiment

To collect a clean 500+ demo-trade sample of PUT signals under frozen rules:

1. Enable PUT-only mode:
   - Set `BOT_PUT_ONLY=1`
   - Optionally set `BOT_STRATEGY_VERSION` to a label you want embedded
2. Run as normal (paper decides, mirror follows). The paper bot prints the
   `strategy_id` on startup and also writes it to `binary-bot/state/strategy.json`.
3. Analyze demo fills with:
   - `python scripts/analyze_trades.py --venue quotex --real-only --strategy-id <strategy_id>`

The old `start.bat`, `mirror.bat` and `watch.bat` now just open the supervisor,
and it refuses to run twice, so any launcher is safe to double-click.

To start it automatically, put a shortcut to `supervisor.bat` in the Windows
Startup folder (`Win+R`, `shell:startup`).

Keep the computer awake through the trading window. A laptop with its lid
closed freezes every bot until it wakes; the supervisor recovers afterwards,
but signals that fired while it slept are lost.

Logs, all UTF-8 with UTC timestamps:

```
quotex-bot\state\supervisor.log   restarts, sleep/wake, alerts
quotex-bot\state\health.json      current status of every part
quotex-bot\state\qx_mirror.log    every order placed or skipped, and why
quotex-bot\state\qx_watch.log     missed trades (empty = healthy)
binary-bot\stateot.log          every paper signal and settlement
```

## Tests

```
python -m pytest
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
| `quotex-bot/supervisor.py` | starts, watches and restarts everything |
| `quotex-bot/logtee.py` | console + log file + heartbeat for each bot |
| `quotex-bot/PROTOCOL.md` | the Quotex wire protocol, decoded from live capture |
| `binary-bot/mt5feed.py` | read-only MetaTrader 5 feed: prices, candles, symbols; cannot place orders |
| `sync.py` | refreshes this repo from the working folders, with a secret scan |
| `bot_config.py` | shared constants and experiment/risk configuration (env-driven) |
| `scripts/analyze_trades.py` | experiment analysis (win rate, Wilson CI, payout breakeven, P&L) |
