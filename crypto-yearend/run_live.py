"""Start the maker live with the desk's Kalshi credentials, read at run time from the desk .env.

No key or key id is stored here or passed on a command line. Usage: python -X utf8 run_live.py mm_btc.json
"""
import os, sys
ENV = os.path.expanduser(r"~/Documents/mm-systems/lip-quoter/.env")
with open(ENV, encoding="utf-8-sig") as f:
    for line in f:
        k, _, v = line.strip().partition("=")
        if k in ("KALSHI_API_KEY_ID", "KALSHI_PRIVATE_KEY_PATH") and v:
            os.environ[k] = v.strip().strip('"').strip("'")
if not os.environ.get("KALSHI_API_KEY_ID"):
    sys.exit("KALSHI_API_KEY_ID not found")
from crypto_yearend.mm import main
main(["--config", sys.argv[1], "--live"])
