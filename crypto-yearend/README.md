# crypto-yearend: pricing and hedging BTC/ETH year-end prediction markets

Prices every open Kalshi and Polymarket market that settles on the BTC or ETH
price at the end of 2026 off the Deribit option surface, attaches greeks,
replication bounds, fees and edge, and sizes the hedge for a book of positions.

## Instruments

| Venue | Series | Payoff | Settlement |
| --- | --- | --- | --- |
| Kalshi | KXBTCY, KXETHY | European range digital: 1 if `lo <= S_T < hi` | 60-second average of CF Benchmarks RTI at 05:00 UTC Jan 1 2027. Fee multiplier 0 (fee-free) on 2026-12-16 |
| Kalshi | KXBTCMINY, KXETHMINY, KXBTCMAXY, KXBTC2026200/250 | One-touch: 1 if the index trades through the barrier before 05:00 UTC Jan 1 2027 | CF Benchmarks RTI, continuous. Standard quadratic fee |
| Polymarket | "What price will Bitcoin / Ethereum hit in 2026?" | One-touch on Binance 1-minute candle high/low | Window starts at market creation (parsed from the description). Taker fee 0.01 x p(1-p), maker 0 |

## Method

1. **Surface** (`surface.py`). Per Deribit expiry, a natural cubic spline in
   log-moneyness through mark IVs. Strikes whose OTM option has no bid or a
   mark under 3 ticks are dropped (floor-level marks imply negative density).
   Beyond the last strike the slope decays exponentially so the implied CDF
   has no jump. Across expiries, total variance is interpolated linearly at
   fixed moneyness. Settlement at 05:00 UTC Jan 1 sits between the 25DEC26
   and 1JAN27 (08:00 UTC) expiries.
2. **European digitals** (`bs.py`, `density.py`). `P(S_T > K) = N(d2) - vega * dsigma/dK`,
   the exact derivative of the call price along the smile. The CDF is
   tabulated on a grid and projected onto non-increasing functions so bucket
   probabilities are non-negative and sum to one. Validated against
   `(C(K-1000) - C(K+1000)) / 2000` from Deribit marks: within 0.6 points on
   every symmetric 1k strike pair in the 42k-52k core.
3. **Replication bounds** (`replication.py`). Model-free bounds on each bucket
   from adjacent Deribit call spreads, in mid and executable form. `cover_long`
   is the proceeds of selling the sub-replicator of the lower digital and
   buying the super-replicator of the upper one: buying the Kalshi bucket
   below that number locks a riskless profit. `cover_short` is the mirror.
4. **Barriers** (`touch.py`, `localvol.py`). Three closed forms (ATM vol,
   barrier-strike vol, 2x smile digital) bracket the answer and span 10+
   points under this skew. The fair value is a Dupire local-vol Monte Carlo
   calibrated to the same surface, hourly steps, Brownian-bridge crossing
   correction, antithetic paths. The MC reproduces the smile-implied bucket
   probabilities within sampling error, which validates the calibration.
5. **Greeks** by central differences, sticky strike. `delta` is dP/dS per
   contract; the CLI shows it per 1% spot move. `vega` is per vol point.
6. **Hedge** (`hedge.py`). Portfolio delta in coins, perp hedge, gamma, vega,
   worst-case settlement loss, joint spot/vol stress grid, and the Deribit
   call-spread legs that statically lay off a range position.
7. **Quotes** (`quote.py`). Two-sided maker quotes: half spread = fee + hedge
   cost + model uncertainty + minimum edge, shaded by inventory.
8. **Breach check** (`history.py`). Perp daily highs/lows since each market's
   monitoring window started flag barriers already crossed or within 2%. The
   perp is a proxy, not the settlement index: a flag means verify.

## Usage

```bash
pip install -e ".[dev]"            # numpy, scipy, pytest
python -m pytest -q                # 38 tests, ~10 s

# price everything off the stored snapshot (local-vol MC on; ~20 s per asset)
python -m crypto_yearend.cli report --snapshot snapshots/2026-12-16 --asset BTC --min-mid 0.004
python -m crypto_yearend.cli report --snapshot snapshots/2026-12-16 --asset ETH --no-mc

# refresh from the public APIs into a new snapshot folder, then report
python -m crypto_yearend.cli report --live --asset BTC

# hedge a book: {"TICKER": signed_contracts}; +N = long N YES
python -m crypto_yearend.cli hedge --snapshot snapshots/2026-12-16 --asset BTC --positions examples_positions_btc.json

# maker quotes, shaded by the same positions file as inventory
python -m crypto_yearend.cli quotes --snapshot snapshots/2026-12-16 --asset BTC --positions examples_positions_btc.json --min-mid 0.02
```

Report columns: market `bid/ask/mid`; model `fair` with `lo/hi` (model error
for ranges, closed-form spread plus MC error for touches); `flatLN` (ATM-vol
lognormal, to show what the skew does); `mc`; `repl_lo/hi` and
`cvrLong/cvrShrt`; `edgeBuy = fair - ask`, `edgeSel = bid - fair`; taker
`fee` per contract at the market mid; `delta/1%`, `vega/pt`, `iv` at the
strike or barrier.

## Caveats

- Fair value here is the hedgeable, risk-neutral price. It is not a forecast.
  Over 15 days the drift difference is negligible, but a view on direction is
  a separate input.
- Kalshi settles on a 60-second BRTI average at 05:00 UTC; Deribit 1JAN27
  settles on a 30-minute index TWAP at 08:00 UTC. The 3-hour gap and the
  index basis are ignored. A static Deribit hedge leaves that residual.
- Polymarket touch markets settle on Binance 1-minute wicks, which touch more
  often than a composite index. The model mid is slightly low for them.
- Deribit bid/ask in the wings is wide and strikes are 1k apart at 1JAN27, so
  executable replication bounds are loose. The delta hedge captures expected
  edge; the static hedge locks it only when `cvrLong/cvrShrt` beat the quote.
- Kalshi maker fees on the touch series are not exposed by the API. Pass
  `maker_fraction` in `fees.py` if the fee schedule lists them.
- The Kalshi Liquidity Incentive Program ends January 1, 2027.

## Market maker (`mm.py`, `kalshi_exec.py`)

An always-quote engine for the core buckets. Default config quotes
KXBTCY 35-40k, 40-45k, 45-50k, 50-55k, 55-60k (ETH: 1000-1250, 1250-1500,
1500-1750). Dry-run by default: it prices, builds quotes, and logs the orders
it would send without touching the exchange.

```bash
python -m crypto_yearend.mm --write-default-config mm_btc.json   # edit sizes/limits
python -m crypto_yearend.mm --config mm_btc.json --cycles 3        # dry run, prints JSON lines
python -m crypto_yearend.mm --config mm_btc.json --live            # real orders
touch KILL                                                          # cancels everything, exits
```

Live mode reads the API key id and the path to the signing key from the
environment variables named at the top of `kalshi_exec.py`. Keep both out of
the config file and the repo.

Rules, applied in this order every cycle (default 15 s):

1. Core markets are always two-sided while data is healthy. Inventory
   skews and resizes; it never withdraws a side.
2. Half spread = fee + model uncertainty + min edge, clamped to
   `[min_half, max_half]` and quantized to `half_step`. An unsure model
   widens to `max_half`; it does not go dark.
3. Inventory shifts the mid by up to `skew_max` at `soft_limit`. Past the
   soft limit the adding side's size shrinks linearly to `min_size` at
   `hard_limit`, never below. The reducing side keeps full size.
4. Never cross: post-only, bid clipped below best ask, ask clipped above
   best bid.
5. Requote only when the target moves `requote_ticks` or the resting size
   is under half the target. Fair is EMA-smoothed (`fair_ema`) so mark
   jitter does not cost queue position.
6. Data older than `soft_stale_s` widens to max; older than `hard_stale_s`
   cancels everything. A failed position/order reconcile cancels everything.
7. Every cancel is logged with its reason to `mm_log.jsonl`.

Quote mapping on Kalshi: YES bid = buy YES at p; YES ask = buy NO at 1-p.
Both sides are resting buys, which is also what the incentive program
scores. Order field names follow the v2 API as of 2026-12-17 and were not
exercised against a live account from this environment: do a dry run, then a
one-contract live order, before trusting them.

### Ladders and triggers

Each side is a ladder, not a single quote. Level k rests at

    mid ± (half + |delta per 1% spot| × move_pct_k)

with the default ladder 100 @ 0%, 200 @ 1.5%, 400 @ 3.0%. The offset of a
level is the markout a spot move of move_pct_k would cause on that bucket, so
a sweep triggered by that move pays at least the move. Each bucket uses its
own delta from the pricer, so flat tails get tight ladders and the ATM
buckets get wide ones.

- Inventory skew shifts the whole ladder. Past the soft limit the adding side
  shrinks (to min_size at the hard limit) and the reducing side grows up to
  2x (`reduce_boost_max`), so sweeps that flatten you are welcomed.
- Resting orders are exposure: adding-side size is capped so that
  inventory + resting never exceeds `hard_limit`.
- Never cross: the whole ladder is clipped behind the opposite best, levels
  stay strictly ordered, min_size is never withdrawn.
- `diff_orders` matches resting orders to levels within `requote_ticks`
  and at least half the level's size; only unmatched levels are replaced.
- Spot trigger: the Deribit index is polled every `fast_poll_s` between
  cycles; a move of `spot_trigger_pct` from the last cycle's reference runs
  a cycle immediately instead of waiting out `cycle_s`.
- Fill trigger (live only): resting orders are polled every `fill_poll_s`;
  any drop in remaining size runs a cycle immediately so skew follows fills.

### Going live

See [docs/mm-bot-go-live.md](../docs/mm-bot-go-live.md) for the exact
sequence: dry run, one-contract live test, then unattended run with the
kill file.
