# Quotex wire protocol

Decoded from a live capture on 2026-09-25 by driving the real UI with
`qx_probe.py` while `qx_capture.py` recorded over CDP. Every line below was
observed on the wire. Nothing here is guessed.

Reproduce with:

```
python qx_chrome.py            # persistent profile, port 9223
python qx_probe.py --trades    # drives actions, tags each frame
```

Raw recording: `state/qx_frames/ws_YYYYMMDD.jsonl`, `http_YYYYMMDD.jsonl`.

---

## Transport

Socket.IO over WebSocket, same binary-event framing as Pocket Option:

```
451-["eventName",{"_placeholder":true,"num":0}]     <- names the event
<next frame>  {...} or [...]                        <- the body, plain JSON
```

`42[...]` frames carry their payload inline instead. `2` is an engine.io
ping.

**Trades and settings go over WebSocket, not HTTP.** The only HTTP traffic
during a trade was `flags.svg`, a PWA icon and `sounds/deal_open.mp3` — so
an HTTP-only capture would show nothing useful and miss the entire API.

Domain: `qxbroker.com` redirects to **`market-qx.trade`**.

---

## Place a trade

```
42["orders/open",{"asset":"CADJPY_otc","amount":5,"time":60,
                  "action":"call","isDemo":1,"tournamentId":0,
                  "requestId":1790297585,"optionType":100}]
```

| field | meaning |
|---|---|
| `asset` | symbol, OTC instruments suffixed `_otc` |
| `amount` | stake in account currency |
| `time` | expiry in **seconds** |
| `action` | `"call"` or `"put"` |
| `isDemo` | `1` demo, `0` real money |
| `requestId` | client-generated int; echoed back in the reply |
| `optionType` | `100` for the standard binary |

Reply — `s_orders/open`:

```json
{"id":"019be5a0-8fe5-447d-b4ae-0a2b9a8123d2",
 "openTime":"2026-09-25 00:51:32","closeTime":"2026-09-25 00:52:32",
 "openTimestamp":1790297492,"closeTimestamp":1790297552,
 "uid":<UID>,"isDemo":1,"tournamentId":0,"amount":5,
 "profit":4.2,"percentProfit":84,"percentLoss":100,
 "openPrice":111.351,"closePrice":0,"command":0,
 "asset":"CADJPY_otc","accountBalance":10000.57,
 "requestId":1790297585,"openMs":119,"currency":"USD"}
```

`command` is `0` for call, `1` for put. `closePrice` is `0` until it
settles.

**`percentProfit` / `percentLoss` are the only authoritative payout.**
Observed 84 / 100, so breakeven accuracy is `1/1.84` = **54.35%**. The
figure shown in the UI drifted 74 → 78 → 84 within minutes, so a payout
read at one moment is not the account's terms — read it per trade from this
reply. (Assuming a headline number instead of the per-trade one is exactly
what produced a whole wrong analysis on the previous broker.)

Balance follows separately — `s_balance`:

```json
{"uid":<UID>,"isDemo":1,"tournamentId":0,"balance":9995.57}
```

---

## Change asset, amount, expiry

All of it is one event. The client stores its whole chart state:

```
42["settings/store",{"chartId":"graph","settings":{
    "chartId":"graph","chartType":2,
    "currentExpirationTime":1790297520,
    "currentAsset":{"symbol":"CADJPY_otc"},
    "dealValue":5,"dealPercentValue":1,
    "timePeriod":60,"chartPeriod":4,
    "isFastOption":true,"isFastAmountOption":false,
    "isOneClickTrade":true,"isAutoScrolling":1,
    "gridOpacity":8,"upColor":"#0FAF59","downColor":"#FF6251",
    ...}}]
```

| field | meaning |
|---|---|
| `currentAsset.symbol` | the traded pair |
| `dealValue` | stake |
| `timePeriod` | expiry seconds |
| `chartPeriod` | candle size index (4 was 1m on screen) |
| `currentExpirationTime` | absolute epoch of the next expiry |

**Not yet confirmed:** whether sending `settings/store` alone actually
switches the server-side asset, or whether the UI also sends a separate
subscribe. The asset-picker click failed during the capture, so the switch
was never exercised. Treat this as untested until it is.

---

## Market data

**`quotes/stream`** — the tick feed:

```json
[["CADJPY_otc", 1790297259.743, 111.199, 1]]
```

`[symbol, epoch_seconds (sub-second), price, flag]`. The 4th field
alternates 0/1; meaning unknown.

**`depth/change`** — NOT the payout:

```json
[["CADJPY_otc", 86]]
```

Values drifted smoothly 86 → 84 → 75 → 57 → 43 over the capture, matching
the buy/sell sentiment bar in the UI. Mistaking this for a payout would
poison every hurdle calculation.

---

## Account type

The page **title** is the reliable indicator:

- `'Demo trading | Quotex'` — demo
- `'Live trading | Quotex'` — real money

The on-screen balance badge lives inside an **iframe**, so it never appears
in `document.body.innerText` — scraping the page text for "demo" silently
returns nothing and a naive guard then refuses (or worse, permits) wrongly.
`orders/open` also carries `isDemo` explicitly; set it and verify it.

---

## UI selectors

Class names are hashed (`qlloY`, `CAZSg`, `KtjVk`) and change on every
deploy. These ids are semantic and stable:

| id | control |
|---|---|
| `#trade-button-up` | place a CALL |
| `#trade-button-down` | place a PUT |
| `#sidebar-button-trade` | trade panel |

The investment box and expiry box are both
`input.input-control__input`; the expiry one additionally carries
`.opacity`. Distinguish them by value — the stake shows a `$`.

---

## Still unknown

- where the **payout per asset** is published (not in this capture; likely
  an assets list on page load, or HTTP)
- the **asset list** and how to enumerate tradable symbols
- the **settlement** event (`s_orders/close` or similar) — the capture
  window ended before the trades expired
- whether `settings/store` alone changes the server-side asset
- the meaning of the 4th field in `quotes/stream`

---

## Privacy

`s_orders/open` echoes the account holder's **nickname**. `qx_capture.py`
redacts `nickname`, `name`, `email`, `login`, `phone`, plus session tokens,
auth headers and cookies, before anything reaches disk. Never remove that.

---

## Subscribing to an asset without touching the UI (captured 2026-10-05)

Three outbound frames, in this order:

```
42["instruments/update",{"asset":"USDJPY","period":60}]
42["chart_notification/get",{"asset":"USDJPY","version":"1.0.0"}]
42["depth/follow","USDJPY"]
```

`instruments/update` is the one that matters: it pulls history and starts
the tick stream for that asset. `period` is the candle size in SECONDS.
`depth/follow` starts the sentiment feed (`depth/change`), which is NOT a
payout, whatever it looks like.

Replies observed: `history/list/v2` (candles), `quotes/stream` (ticks), and
a stream named after the asset itself (`USDJPY`, 98 frames in 90s).

## The asset table

`instruments/list` arrives once on connect, as a 48KB frame. Row format:

```
[id, symbol, display name, type, ?, payout, ..., is_open @ idx14, ...]
```

92 instruments on 2026-10-05: 61 currency, 17 crypto, 8 stock, 6 commodity.

**Field 5 is indicative, not the real payout** -- it read 77 for CADJPY_otc
where a live order returned `percentProfit: 84`, so it runs ~7 low. Only
`s_orders/open.percentProfit` is authoritative.

**The economics, measured:** real-market instruments pay 20-39% (median 32,
a 75.8% hurdle). OTC pays 55-94% (median 81). **Zero real instruments reach
80%.** Filtering for >=80% payout selects OTC exclusively.

## Credentials

The auth frame is:

```
42["authorization",{"session":"<TOKEN>","isDemo":1,"tournamentId":0}]
```

That token IS the account. `qx_capture.redact()` strips it along with
nickname, email, cookies and auth headers. Every script that renders a
frame must route through it -- `qx_learn.py` originally did not and printed
a live token to a terminal.
