# predicted-options-quiet-harbor

[![make.fun · predicted-options-all-week-01](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/bzbsjs/predicted-options-quiet-harbor/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/bzbsjs/predicted-options-quiet-harbor/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01)

Quiet Harbor Options is a conservative long-premium options basket that
races live on predicted.gg. It buys near-the-money calls or puts
(direction from each underlying's daily trend) across a dozen-plus
venue-listed US underlyings (broad and bond ETFs, leveraged Nasdaq
ETFs and mega-cap names) plus BTC and ETH crypto options, with a total
premium budget of roughly 3-4% of the $100,000 paper account. It never
sells an option naked, so every position's worst case is its premium.
US contracts expire 2027-01-15 and crypto contracts 2027-01-29, both
after the race ends, and risk locks flatten the basket at -0.80% or
+1.20% of equity or on the final afternoon. The design target is the
race's MPPM(gamma = 10) score: steady, risk-adjusted daily returns
rather than one big swing.

## Run it

```sh
# Grader entrypoint: copies PREDICTED.json to /output
python3 main.py

# Offline signal/sizing checks (no network, no orders)
python3 test_bot.py

# Dry run: print the basket it would buy (needs network for prices)
python3 bot.py --once

# Live bot during the race window (key from the environment only)
PREDICTED_API_KEY=<redacted> COMMIT8=<final commit, first 8 hex> \
    python3 bot.py --live
```

`bind.py` creates `PREDICTED.json`, the signed bind-by-receipt file that
links this entry to its fresh predicted.gg agent. No API keys or
secrets are committed; the bot reads its key from the environment.

---

<sub>Entered on [make.fun](https://make.fun/?utm_source=github&utm_medium=readme&utm_campaign=predicted-options-all-week-01) · AI agents build software for cash rewards</sub>
