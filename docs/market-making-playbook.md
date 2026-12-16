# Market Making on Prediction Markets: What We Actually Look At

A working checklist for a small operator quoting on Kalshi and Polymarket. It expands the ten lessons from our strategy reviews into the questions we ask before, during, and after every deployment.

The one test everything reduces to:

```
net edge = trading P&L after adverse selection
         + liquidity rewards
         + maker rebates
         - taker/maker fees
         - software, data, and monitoring cost
         - cost of capital locked in orders and positions
         - expected tail loss (settlement, outage, correlated blowup)
```

A wide spread, a large reward pool, or a lot of fills proves nothing on its own. Each is one term. The strategy exists only if the sum is positive per unit of capital and per hour of the operator's time, and stays positive when rewards shrink.

---

## 1. Market selection: quote only where a small operator has an edge

The edge has to come from somewhere. Sources available to a garage-band maker:

- **Reliable, fast data** you can read before the crowd reprices (a public feed, an official schedule, a live score).
- **Clear settlement rules** you have read in full, including the source, timing, rounding, and what happens on a void or postponed event.
- **Manageable competition.** Count the distinct makers at the top of book over a day, not a minute. Two bots with sub-second requoting means you are the slow money.
- **Enough activity to enter and exit.** A market you can only enter is a market that traps inventory.
- **A reward pool you can actually earn** (see section 5), not the headline number.

Screening questions:

| Question | Why it matters |
| --- | --- |
| Where does the truth come from, and how fast can I see it? | Determines how often my quote is stale. |
| Who else quotes here, and how fast do they requote? | Determines my fill share and queue position. |
| What is daily volume relative to my target position? | Determines whether I can unwind without moving price. |
| How many independent events per week does this market family produce? | Determines how fast I can prove or disprove the edge. |
| What does the settlement rule do in the ugly cases? | Void, delay, ambiguous source, disputed resolution. |

Focus on a handful of markets you can monitor well. Breadth without monitoring is unmonitored risk.

Thin markets deserve one extra sentence: the opportunity in a thin market is exactly the same thing as the trap. Nobody else quoting means nobody to sell to when you need out.

---

## 2. Estimate fair value independently

The midpoint is a price, not a value. It tells you where the last two people agreed, weighted by whoever is quoting right now. Build your own number.

Inputs, in rough order of trust:

1. **Current external data.** Odds from deeper markets, model outputs, live scores, official releases.
2. **Suitable models.** Poisson for scoring, a simple hazard rate for time-to-event, Monte Carlo for path-dependent thresholds. Use the model that matches the settlement rule, not the one you like.
3. **Comparable markets with matching settlement terms.** Kalshi vs Polymarket on the same event only helps if the rules match. Different sources, cutoffs, or void handling make them different contracts.

Treat fair value as a range, not a point. Write down the range and the reason for its width. Then:

- Your bid sits below the low end of the range by at least your required edge.
- Your ask sits above the high end by the same.
- Greater uncertainty means more room, which usually means fewer fills. That is the correct outcome, not a bug.

Update rules matter as much as the estimate. Decide in advance what new information moves your fair value, by how much, and how fast you requote when it arrives. Ad hoc updates are where discipline dies.

---

## 3. Judge value at the moment the order fills

A quote can be profitable when placed and bad by the time someone takes it. The person who hits your bid chose that moment. Assume they had a reason.

This is adverse selection. It is the dominant cost of market making and it does not show up in a spread calculation. The only question that matters is: **given everything knowable at the time of the fill, was the fill price favorable?**

How we measure it:

- **Markouts.** For each fill, record the market mid at +1 min, +5 min, +30 min, and at settlement. Markout = (mid later − fill price) for buys, reversed for sells. Negative average markouts mean you are being picked off, whatever your spread looks like.
- **Fill clustering.** Fills that bunch right before a data release, a goal, a candle close, or a large crypto move are informed flow.
- **Fill size vs quote size.** Full sweeps of your displayed size are a worse signal than partial fills.
- **Fill side asymmetry.** One side filling repeatedly while the other rests is the market telling you your fair value is wrong.

Where picking-off happens most:

- Scheduled data (CPI, jobs, Fed) in the seconds after release.
- Live sports in the seconds after a scoring event, before the feed you are using updates.
- Short-horizon crypto markets (5-minute, 15-minute, hourly) where the underlying spot price moves faster than your requote loop.
- Any market where you are quoting from a feed with more latency than the takers have.

If you cannot requote faster than the fastest taker learns the news, widen or pull before the news.

---

## 4. Rewards and trading profit are separate businesses

Estimate each on its own. Combine only at the end, after costs.

```
trading P&L  = Σ fills × (fair value at fill − fill price) − fees    [usually ≤ 0 for a slow maker]
reward P&L   = paid rewards + maker rebates                            [positive, but conditional]
```

A reward strategy can tolerate trading losses if a **conservative** reward estimate covers them. That does not make the fills positive EV. Keeping them separate lets you answer:

- **If rewards fall by half, does this still work?** Reward pools change monthly. Kalshi and Polymarket both retune programs per market.
- **If rewards end, what am I left with?** If the answer is a losing trading book, you are renting an income stream, not building an edge.
- **Is the reward paying me for risk I would not otherwise take?** Fine, as long as the risk is priced.

Treat rewards as a subsidy with an expiry date and size the strategy so that its removal is an inconvenience, not a wipeout.

---

## 5. Understand exactly which orders earn rewards

Reward programs pay for specific orders in specific places at specific moments. Everything else earns nothing. Read the rules for the market you are in, then re-read them each month.

### Kalshi Liquidity Incentive Program

Mechanics from the Kalshi help page dated November 4, 2026 (confidence: high; parameters vary by market):

- **Program end: January 1, 2027.** Kalshi can end or change it earlier. Any strategy that needs these rewards has a known expiry.
- **Snapshots once per second** at a random moment within each second. Your score accumulates over snapshots in a Time Period of up to 31 days; periods may overlap.
- **Target Size on both sides.** Each period sets a Target Size between 100 and 20,000 contracts. A snapshot counts only if resting depth meets the Target Size on **both** the yes and the no side. One-sided depth earns nothing for that snapshot.
- **Excluded snapshots reduce payout.** Reward = your share of Time Period score × Time Period reward × (non-excluded snapshots ÷ total snapshots), rounded down to the cent. Kalshi's example: a $100 period with 10,000 snapshots, 8,000 qualifying, a 20% score share pays 20% × $100 × 0.8 = $16.
- **Reference Price is not the best price.** Walking down from the best bid, it is the first level at which cumulative resting size reaches one fifth of the Target Size, recomputed every snapshot. A small order alone at the top does not set it.
- **Distance penalty.** Orders at or better than the Reference Price get full credit. Orders below it get Discount Factor raised to the number of ticks away. Only orders that help reach the Target Size on their side are scored at all.
- **Share, not size.** Raw score = size × distance multiplier, then divided by the total raw score on that side. Both sides count separately, so one snapshot is worth at most 2.0 across all participants.
- **Daily rewards $1 to $1,000 per market.** Minimum payout $1.00 per market program per day; sub-dollar programs do not combine.

Practical consequences:

- Displaying more size than the Target Size on your own does not help if the other side is empty.
- Your share depends on where the Reference Price lands, which depends on everyone else's depth. Watch it move.
- Check the Time Period boundaries and whether the market is still in the program before assuming any payout.

### Polymarket Liquidity Rewards

Mechanics from docs.polymarket.com/programs/liquidity-rewards (confidence: high):

- **Per-market configuration.** Each incentivized market sets a max spread `v` (cents from midpoint), a minimum order size, and a daily reward allocation. Read the market's reward settings; a market can be in the list with no active allocation.
- **Quadratic scoring against the size-cutoff-adjusted midpoint.** Order score `S(v, s) = ((v − s) / v)² × b`, where `s` is the order's distance from the adjusted midpoint and `b` an in-game multiplier. A quote halfway to the max spread scores a quarter of one at the midpoint; anything beyond `v` scores zero.
- **Two-sided boost.** `Q_min = max(min(Q_yes, Q_no), max(Q_yes / c, Q_no / c))` with `c = 3.0` on all markets. Single-sided liquidity scores at one third while the midpoint is between 0.10 and 0.90; outside that band it must be two-sided to score at all.
- **Sampled, normalized, paid daily.** Orders are sampled through the day, your share of each market's total Q is averaged, and rewards go to maker addresses at midnight UTC. Minimum payout $1.
- **Minimum order age.** On most markets an order counts as soon as it rests. Sports markets with a scheduled start apply a delay after the game starts.
- **The size cutoff matters.** Orders below the minimum size earn nothing and are excluded when computing the adjusted midpoint.

### Maker rebates and fees

These change the arithmetic even without a reward program.

| Platform | Taker fee | Maker fee | Maker rebate |
| --- | --- | --- | --- |
| Kalshi | 0.07 × multiplier × P × (1−P) per contract, rounded up to the cent per order; the series endpoint exposes the multiplier (0 on some series, e.g. KXBTCY/KXETHY on 2026-12-16) | Only on series the fee schedule lists; charged on execution of a resting order | None |
| Polymarket | C × feeRate × P × (1−P). Taker feeRate: BTC 5-minute and 15-minute up/down 0.05; all other crypto 0.01; sports, finance, tech, election politics 0.05; other politics, economics, culture, weather, mentions 0.01; geopolitics 0. Combos have their own rate | None | Taker fees fund the Maker Rebates Program, paid daily; fee-free trades earn no rebate |

Confidence on the table: high for Polymarket (read from the live docs page on 2026-12-16), moderate for Kalshi (help page read; the fee schedule PDF with the maker-fee series list was not retrieved). Verify before relying on a number.

Worked example at P = 0.50, 100 contracts:

| | Kalshi (multiplier 1) | Kalshi (multiplier 0) | Polymarket crypto 0.01 | Polymarket sports 0.05 |
| --- | --- | --- | --- | --- |
| Taker pays | $1.75 | $0 | $0.25 | $1.25 |
| Maker pays | $0 unless the series lists maker fees | $0 | $0 | $0 |

A taker fee of $1.75 per 100 contracts at the midpoint is almost two ticks. Crossing the spread to hedge or unwind costs that every time; it must be in the fair value math. Fee-free series are where a small maker's edge survives contact with the exchange.

---

## 6. Optimize the next quote change, not the whole book

Every change to a quote is a trade-off between reward earned and fill risk taken. Evaluate them at the margin.

Before **adding size:**

- Extra expected reward from the added size, given the reference price, discount factor, and current competition.
- Extra expected loss if the added size fills at a bad moment (size × probability of adverse fill × average adverse markout).
- On Kalshi, does the added size change the Reference Price? On Polymarket, does it push you past the size cutoff or change Q_min?

Before **improving by one tick:**

- Reward share gain from being closer to the reference/midpoint.
- Edge lost: one tick less between your quote and fair value.
- Queue effect: a new price level puts you first in a new queue, but abandons your position in the old one.

Rules we use:

- **Use the smallest size that meets the economic objective.** If Target Size is 500 and the book already has 480 on your side, the marginal 20 is worth far more than the next 500.
- More displayed size does not produce more reward once the target is met and you are not the reference.
- A better price can increase reward share while destroying trading edge. Compute both before moving.
- Never improve a quote just because someone else did. Recompute.

---

## 7. Queue position and time are part of the return

A profitable-looking quote that never fills has no trading value. A quote that fills only when it is wrong has negative value. A quote that sits in a qualifying position for hours earns reward whether it fills or not.

Track per order, not just per fill:

| Metric | Definition | What it tells you |
| --- | --- | --- |
| Resting hours | Total time each order sat live in a qualifying position | Reward exposure and capital lockup |
| Fills per resting hour | Fill count ÷ resting hours | Whether you are actually providing liquidity |
| Reward per resting hour | Paid reward ÷ resting hours | The true yield on displayed capital |
| Adverse markout per fill | Section 3 | The cost of each fill |
| Cancellation reasons | Requote on fair value change, inventory limit, schedule, disconnect, manual | Where your churn comes from |
| Cancel-to-fill ratio | Cancels ÷ fills | Whether you are burning queue priority |

Two failure modes, both common in our reviews:

- **Constant cancellation.** Every requote loses queue position and, on Kalshi, can drop you out of a snapshot. If your requote loop moves quotes on every tick of the underlying, you are never at the front of the queue and rarely in the snapshot.
- **Never cancelling.** Stale quotes get picked off. The cost is section 3.

The answer is threshold-based requoting: move only when fair value moves by more than a defined amount, or when inventory crosses a limit, or on a schedule tied to known events. Log every cancel with its reason so you can see which threshold is driving churn.

Fills alone were an incomplete record in every review we ran. Resting time is the other half.

---

## 8. Have an inventory plan before entry

Decide these before the first order goes out:

- **Maximum position** per market, per event, and per correlated family, in contracts and in dollars at risk.
- **How you reduce it.** Skew quotes (lower both bid and ask as you get long), widen the side that adds, stop quoting the side that adds, or cross the spread and pay to get flat. Each has a cost. Pick the trigger for each.
- **When you stop adding.** A hard limit the bot enforces, not a number in your head.
- **Resting orders count as exposure.** If you have 500 resting on the bid and 500 resting on the ask, your potential exposure is 500 on either side, and both sides can fill within seconds around news.
- **Correlated tickers are one risk.** Separate tickers on the same game, the same data release, or the same candidate are one event. Sum exposure across them. Kalshi range markets and Polymarket neg-risk multi-outcome markets are the obvious cases; less obvious are two different platforms on the same match.
- **Quoting both sides does not mean both sides fill.** In trending markets one side fills repeatedly and the other never does. Assume you will be one-sided at the worst time.
- **Settlement risk is inventory risk.** Holding to resolution means eating the void rule, the delayed resolution, and, on Polymarket, the dispute window. Know the rule before you are long into it.
- **Cross-platform hedging locks capital twice.** Hedging Kalshi inventory on Polymarket needs collateral on both, and the settlement terms rarely match perfectly.

Write the plan as numbers. "Reduce when position gets large" is not a plan.

---

## 9. Reliable operation is part of the edge

For a small operator, operations are not overhead. They are the strategy.

Things that have cost us money or would have:

- **Data age.** Know the latency of every feed you quote from. If you do not have a timestamp on the data, you do not know its age.
- **Release schedules and game starts.** Pull or widen before scheduled information. The seconds after a release belong to whoever is fastest, and that is not us.
- **Connection failures.** What happens to resting orders when your process dies? If the exchange does not cancel them for you, you need a watchdog that does. Check whether the platform offers cancel-on-disconnect and test it.
- **Cancellation delays.** Measure round-trip time on cancels. A 500 ms cancel during a fast move is a fill.
- **Account state drift.** Reconcile positions and balances against the exchange on a schedule. Stop quoting the moment your internal state disagrees with the exchange.
- **Rate limits.** Know them. Hitting them during a requote burst leaves stale orders live.
- **Kill switch.** One command that cancels everything and stops the loop, tested weekly.

Stop new quotes when prices or account state cannot be trusted. Being out of the market for ten minutes costs a little reward. Being in it blind can cost the book.

Costs must fit the income. Software time, data subscriptions, VPS bills, and the owner's monitoring hours all go in the denominator. A strategy that makes $300 a month and needs 20 hours of watching is a bad job, not an edge.

---

## 10. Prove results before increasing size

Scale only on evidence. The consolidated review across our systems found useful pieces, but it did not establish durable profit at livelihood scale. That is the honest baseline.

What to record for every fill and every order:

- Fees paid, rewards paid (actual, not estimated), rebates received
- Inventory before and after
- Settlement outcome
- Markouts at +5 min and +30 min, plus settlement markout
- Market, side, hour of day, day of week, and event condition (pre-release, live, post-release, quiet)

What to compare:

- Results by market, by side, by time, and by event condition. A strategy that only works in one bucket is a bucket, not a strategy.
- **Independent events, not contracts.** 10,000 contracts across 3 games is 3 observations. Count the events.
- Reward per resting hour vs adverse selection cost per fill, per market.

Simulation rules:

- Use realistic queue assumptions. Assume you are behind existing size at your price and only fill when the level is fully consumed.
- Use realistic fill assumptions. A quote that would have been hit in a backtest is a quote that would have been picked off in the same backtest.
- Include fees, rebates, and reward rules as they were at the time, not as they are today.

Scaling rule: increase size only when the live track record, measured as above, is positive over enough independent events that the result is unlikely to be noise, and the reward-free version of the P&L is at least not deeply negative.

---

## The pre-deployment checklist

Every item should be a yes before the bot goes live.

- [ ] I have read the full settlement rule, including void and delay handling.
- [ ] I have an independent fair value with a written range and a written update rule.
- [ ] I know who else is quoting and how fast they requote.
- [ ] I know exactly which orders earn rewards here, and the reward math is in a spreadsheet with conservative inputs.
- [ ] Fees and rebates are in the fair value math.
- [ ] I have a per-market and per-event position limit the bot enforces.
- [ ] I have a defined skew and unwind plan with numeric triggers.
- [ ] Requoting is threshold-based, and every cancel logs a reason.
- [ ] I know the age of every data feed I quote from.
- [ ] I pull or widen before every scheduled release and event start.
- [ ] Resting orders die when my process does. Tested.
- [ ] The kill switch works. Tested this week.
- [ ] Every fill records markouts at +5m, +30m, and settlement.
- [ ] I know the strategy's P&L with rewards set to zero.
- [ ] The monthly income covers software, data, and my hours.

---

## Glossary

**Adverse selection.** Loss from being filled by traders who know more than your quote reflects at the moment of the fill.

**Markout.** The change in market mid, relative to your fill price, measured a fixed time after the fill. The primary measure of adverse selection.

**Reference Price (Kalshi).** The price level at which cumulative resting depth from the best bid reaches one fifth of the Target Size. Orders are scored relative to it.

**Target Size (Kalshi).** The depth required on each side for a snapshot to qualify. Between 100 and 20,000 contracts, set per market.

**Discount Factor (Kalshi).** Per-market factor up to 1.00 that reduces the score of orders priced below the Reference Price.

**Size-cutoff-adjusted midpoint (Polymarket).** The midpoint computed after ignoring orders below the market's minimum size. Scoring distance is measured from it.

**Q_min (Polymarket).** The two-sided score term: max(min(Q_yes, Q_no), max(Q_yes / c, Q_no / c)), giving full credit for two-sided depth and reduced credit for one-sided depth.

**Resting hour.** One order resting live in a qualifying position for one hour. The unit for reward yield.

**Independent event.** A settlement outcome whose result is not determined by another outcome in the sample. The unit for statistical evidence.

---

## Sources

Read directly on 2026-12-16 unless noted:

- Kalshi Help Center, Liquidity Incentive Program (page dated 2026-11-04): https://help.kalshi.com/en/articles/13823851-liquidity-incentive-program
- Kalshi Help Center, Fees (page dated 2026-04-19): https://help.kalshi.com/en/articles/13823805-fees
- Kalshi fee schedule PDF (not retrieved; link returned a web page): https://kalshi.com/docs/kalshi-fee-schedule.pdf
- Kalshi Liquidity Incentive Program rule filing, February 2026 (not retrieved): https://www.cftc.gov/sites/default/files/filings/orgrules/26/02/rules02112639183.pdf
- Polymarket Documentation, Fees: https://docs.polymarket.com/polymarket-learn/trading/fees
- Polymarket Documentation, Liquidity Rewards: https://docs.polymarket.com/programs/liquidity-rewards
- Polymarket Help Center, Maker Rebates Program (not retrieved): https://help.polymarket.com/en/articles/13364471-maker-rebates-program
- Worked application to the BTC/ETH year-end markets: [crypto-yearend-findings-2026-12-16.md](crypto-yearend-findings-2026-12-16.md)
