# BTC and ETH year-end markets: pricing and hedging review, 2026-12-16

Snapshot 15:17 UTC. BTC 43,241, ETH 1,330. Settlement 05:00 UTC Jan 1 2027,
15.6 days out. Deribit ATM vol 73.8% (BTC) and 74.7% (ETH); 10%-OTM put vol
is 11 to 10 points above ATM, 10%-OTM call vol 4 to 7 points below. Code and
data: `crypto-yearend/`.

## What "optimal" pricing means here

The Kalshi range buckets are European digitals. A digital is the strike
derivative of a vanilla call, and Deribit quotes vanillas at the matching
expiry, so the bucket price is pinned by the option market, not by a view:

```
P(S_T > K) = N(d2) - vega(K) * dsigma/dK          (exact along the smile)
P(lo <= S_T < hi) = P(S_T > lo) - P(S_T > hi)
```

Flat-vol lognormal gets the sign of the mispricing wrong on the most liquid
bucket. The skew term is not a refinement, it is the price.

One-touch barriers have no static replication. The closed-form estimates
disagree by 12 points under this skew (0.54 to 0.67 for the 40k touch), so
the fair value is a local-vol Monte Carlo calibrated to the surface. That MC
reproduces the smile-implied bucket probabilities within 0.2 points, which
is the check that the calibration is right.

## Kalshi KXBTCY (fee-free), market mid vs model

| Bucket | Market mid | Fair (MC) | Flat LN | Gap |
| --- | --- | --- | --- | --- |
| below 20k | 0.008 | 0.003 | 0.000 | +0.005 rich |
| 20-25k | 0.009 | 0.020 | 0.000 | -0.011 cheap |
| 25-30k | 0.046 | 0.020 | 0.010 | +0.026 rich |
| 30-35k | 0.076 | 0.067 | 0.085 | +0.009 |
| 35-40k | 0.169 | 0.163 | 0.237 | +0.006 |
| 40-45k | 0.295 | 0.301 | 0.300 | -0.006 |
| 45-50k | 0.245 | 0.297 | 0.216 | -0.052 cheap |
| 50-55k | 0.090 | 0.107 | 0.103 | -0.017 cheap |
| 55-60k | 0.029 | 0.017 | 0.036 | +0.012 rich |
| 60-65k | 0.009 | 0.001 | 0.010 | +0.008 rich |

Market mids sum to 0.995, model to 1.000. The Kalshi crowd carries more
mass in 25-30k and 55-65k and less in 45-55k than the option market does.

The 45-50k bucket is the finding. Ask 0.246 against a hedgeable 0.297, with
the Deribit central-difference estimate at 0.296 and zero exchange fee. The
flat-vol number (0.216) would have called it expensive. The executable lock
(`cvrLong` 0.173) is below the ask because 1JAN27 strikes are 1k apart and
OTM call spreads are wide, so this is a delta-hedged edge, not a riskless
one. A live re-pull at 15:36 UTC with BTC at 42,875 showed 0.260 against
0.284: the gap moved from 5.2 to 2.4 points in twenty minutes.

## Kalshi KXETHY (fee-free)

| Bucket | Market mid | Fair (MC) | Flat LN | Gap |
| --- | --- | --- | --- | --- |
| below 1000 | 0.048 | 0.082 | 0.038 | -0.034 cheap |
| 1000-1250 | 0.246 | 0.228 | 0.334 | +0.018 rich |
| 1250-1500 | 0.499 | 0.504 | 0.432 | -0.005 |
| 1500-1750 | 0.168 | 0.168 | 0.164 | 0.000 |
| 1750-2000 | 0.020 | 0.012 | 0.028 | +0.008 rich |

The below-1000 tail is the ETH equivalent: the smile puts 8.2% there, the
market 4.8%, and the flat-vol number (3.8%) agrees with the market and is
wrong for the same reason.

## One-touch markets, local-vol MC

| Barrier | Kalshi | Polymarket | Fair (MC) | Closed-form range |
| --- | --- | --- | --- | --- |
| BTC dip 40k | 0.565 | 0.600 | 0.602 | 0.543 - 0.669 |
| BTC dip 35k | 0.225 | 0.216 | 0.235 | 0.184 - 0.319 |
| BTC dip 30k | 0.075 | 0.077 | 0.087 | 0.020 - 0.150 |
| BTC reach 55k | - | 0.095 | 0.063 | 0.047 - 0.101 |
| BTC reach 60k | - | 0.036 | 0.020 | 0.013 - 0.037 |
| ETH dip 1250 | 0.600 | 0.665 | 0.682 | 0.619 - 0.727 |
| ETH dip 1000 | 0.140 | 0.153 | 0.144 | 0.074 - 0.226 |

Polymarket's 40k dip sits on the model. Kalshi's is 3.7 points under it and
3.5 under Polymarket on the same barrier, with different settlement sources
(BRTI versus Binance wicks). Wicks touch more often than a composite index,
so some Kalshi discount is justified; 3.5 points on a barrier 7.5% away is
more than that. The ETH 1250 touch shows the same pattern, 8 points.
Polymarket's upside touches (55k, 60k) trade 1.5 to 3 points over the model.

The perp low for 2026 is 40,500 (Dec 5) against the 40k barrier, and the
ETH perp low is 1,241 against the 1250 barrier. Both markets still trade well
below 1.0, so the settlement indices did not breach. The pricer flags both.

## Hedging

Per-contract delta at the snapshot, in dollars of P&L per 1% spot move:

| Instrument | delta / 1% | vega / pt |
| --- | --- | --- |
| KXBTCY 40-45k | -0.007 | -0.0034 |
| KXBTCY 45-50k | +0.012 | -0.0020 |
| KXBTCY 50-55k | +0.011 | +0.0018 |
| KXBTCMINY dip 40k | -0.041 | +0.0042 |
| KXETHY 1250-1500 | +0.003 | -0.0050 |
| KXETHMINY dip 1250 | -0.043 | +0.0036 |

Sample book: long 10,000 of 45-50k, short 4,000 of 40-45k, short 3,000 of
the 40k touch. Portfolio delta +0.62 BTC, hedge by shorting 0.62 BTC of
perpetual (about $27k notional). Net vega -19 dollars per vol point, gamma
positive. Worst-case settlement loss $6,573. Hedged stress at -20% spot is
+$2.3k and at +20% is -$3.2k: the perp hedge over-covers a touch that has
already paid out and under-covers the range bucket once spot leaves it. The
hedge is a first-order hedge and must be re-struck as spot moves; the touch
delta roughly doubles between 43k and 41k.

Static alternative for the 45-50k long: sell 10 x (C44k - C45k) and buy
10 x (C50k - C51k) on Deribit 1JAN27 per 1,000 contracts. Residuals: 3-hour
settlement gap, BRTI versus Deribit index basis, and payoff leakage inside
the 1k wings.

Vega sign matters for sizing: the at-the-money buckets are short vol (more
vol pushes mass out of the bucket), the tails and the touches are long vol.
A book long 45-50k and short the 40k touch is short vol on both legs.

## Fees and rewards

- Kalshi KXBTCY and KXETHY: fee multiplier 0 on the series endpoint. Trading
  them is free. The touch series carry 0.07 x p(1-p) per contract taker;
  maker fees for them are not exposed by the API.
- Polymarket: taker 0.01 x p(1-p) on crypto markets other than the 5 and
  15-minute up/down products, zero maker fee. On the 40k dip at 0.60 that is
  0.24 cents per share.
- Both venues' touch markets have large open interest (Kalshi 40k dip 580k
  contracts, Polymarket $7.6M volume) and tight books; the Kalshi 45-50k
  bucket has 4 contracts offered at the ask and 58 bid, so the 5-point edge
  is deep on paper and thin on screen.

## What the code does not do

- No real-world drift or view. If you believe BTC drifts, add it; it is not
  in the hedgeable price.
- No Kalshi maker-fee schedule for the touch series.
- No modelling of the wick-versus-index difference for Polymarket touches.
- The local vol uses four Deribit expiries (18DEC26, 25DEC26, 1JAN27,
  29JAN27). Fewer than two would make the time derivative unreliable.
