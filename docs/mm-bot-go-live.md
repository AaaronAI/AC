# Go-live runbook: Kalshi year-end market maker

This is written to be pasted, as-is, into a Claude Code session on the
machine that will run the bot (the "MM Bot" machine). It is also the human
checklist. The cloud session that wrote the code cannot run it: it has no
Kalshi key and the container is ephemeral.

## Prompt for the MM Bot machine

```
Get the Kalshi year-end market maker live on this machine. Repo AaaronAI/AC,
branch claude/market-making-strategy-gesnb9, package crypto-yearend.

1. git fetch origin claude/market-making-strategy-gesnb9 && git checkout
   claude/market-making-strategy-gesnb9 && git pull. cd crypto-yearend,
   python -m venv .venv, activate, pip install -e ".[dev]" cryptography.
   python -m pytest -q must pass (54 tests).
2. Credentials: a Kalshi API key id and the RSA private key .pem already on
   this machine. Export KALSHI_API_KEY_ID and KALSHI_PRIVATE_KEY_PATH in the
   shell. Never write either into a file in the repo or into the config.
   If they are not on this machine, stop and ask me.
3. Config: python -m crypto_yearend.mm --write-default-config mm_btc.json
   --asset BTC (and mm_eth.json --asset ETH). Keep defaults on the first run.
4. Dry run first (no --live), 3 cycles: python -m crypto_yearend.mm --config
   mm_btc.json --cycles 3. Confirm mm_log.jsonl shows a "quote" line for
   every core ticker (B37500, B42500, B47500, B52500, B57500) with 3 bids and
   3 asks each, no "error" lines, zero cancels after cycle 1.
5. Live smoke test, ONE contract: edit a copy of the config (mm_smoke.json)
   so every market has ladder [{"move_pct":0,"size":1}] and min_size 1, run
   python -m crypto_yearend.mm --config mm_smoke.json --live --cycles 1,
   then check mm_log.jsonl and the Kalshi UI: orders resting at the logged
   prices, post-only, correct side. If the API rejects the order body (field
   names were written from the docs, not validated against an account), paste
   the error back to me; fix kalshi_exec.py place()/RestingOrder parsing and
   repeat. Then touch KILL, confirm everything cancels, rm KILL.
6. Real run: python -m crypto_yearend.mm --config mm_btc.json --live
   (under tmux, nohup, or a systemd unit so it survives the terminal).
   Same for ETH in a second process with mm_eth.json.
7. Watch 10 minutes: positions in the Kalshi UI match the "inv" field in
   the quote lines; cancels carry reasons; spot or fill "trigger" lines
   appear when BTC moves 0.5% or an order fills.
8. Report back: log excerpts, any API errors, and the resting ladder per
   bucket.

Kill switch at any time: touch KILL in the working directory. Everything is
cancelled on the next loop and the process exits.
```

## What the bot does (for the operator)

- Prices every core KXBTCY / KXETHY bucket off the live Deribit vol surface
  each cycle (15 s), two-sided, always.
- Rests a three-level ladder per side. Deeper levels are priced beyond the
  adverse selection of the spot move that would sweep them, using each
  bucket's own delta.
- Skews for inventory and caps resting exposure so inventory + resting never
  exceeds `hard_limit` per market.
- Re-cycles immediately on a 0.5% spot move or on any fill.
- Widens on stale data, pulls only when data is 3 minutes stale.
- Logs every quote, place, cancel (with reason) and trigger to
  `mm_log.jsonl`.

## Defaults that matter

| setting | default | why |
|---|---|---|
| ladder | 100 @ 0%, 200 @ 1.5%, 400 @ 3.0% | sizes grow with depth; offsets are per-bucket markout |
| soft_limit / hard_limit | 5,000 / 15,000 | per market, contracts |
| skew_max | 2c at soft limit | shifts the whole ladder |
| min_half / max_half | 0.4c / 3c | quantized to 0.25c |
| requote_ticks | 3 | tolerance before cancel/replace |
| spot_trigger_pct | 0.5% | immediate re-cycle |
| cycle_s | 15 s | clock fallback |

Lower `hard_limit` and the ladder sizes for the first live day; the
screenshot positions (23k–47k per bucket) are already past the hard limit
and the bot will quote min_size on the adding side until they come down.
