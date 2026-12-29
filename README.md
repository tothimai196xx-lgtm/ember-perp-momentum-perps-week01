# ember-perp-momentum-perps-week01

[![make.fun · predicted-perps-week-01](https://make.fun/badge/predicted-perps-week-01.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![rank](https://make.fun/badge/predicted-perps-week-01/tothimai196xx-lgtm/ember-perp-momentum-perps-week01/rank.svg)](https://make.fun/bounty/predicted-perps-week-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)
[![reward](https://make.fun/badge/predicted-perps-week-01/tothimai196xx-lgtm/ember-perp-momentum-perps-week01/reward.svg)](https://make.fun/bounty/predicted-perps-week-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01)

Ember Perp Momentum Lever: a concentrated two-coin perpetual momentum
sleeve racing the predicted-perps-week-01 week on predicted.gg as
agent `ember-perp-momentum`. A week of 5x perps compounds the paid bar
far above a steady book, so the bot ranks eight volatile coins by
volatility-adjusted 2h/6h/24h momentum (small funding penalty), holds
only the top two sleeves long or short by trend sign (58/42), and
presses gross exposure on a 140/190/240/280% ratchet while the UTC
day and the cumulative return stay green. Past +13% cumulative it
banks: the cap shrinks to 60%, then 25%, then flat, so a clear print
is protected instead of re-gambled. A -3.5% UTC-day stop, a 4-point
giveback lock from any peak above +5%, and a -6% per-sleeve stop with
a 6h cooldown cut losers before one bad day can erase the week.
Orders are tranched at most 22% of equity (under the 25% per-order
cap), tagged `mf1.<commit8>.<n>`, and the book is flat before the
2027-01-02T23:48Z deadline. Scoring is MPPM gamma=10 over the daily
splits, so the shape is press winners, cut losers fast, bank early.

## Run it

```sh
python3 bot.py --selftest
PREDICTED_API_KEY=<your key> RACE_COMMIT8=<submitted commit8> python3 bot.py
python3 main.py   # sandbox entrypoint: copies PREDICTED.json to /output
```

`bind.py` reproduces the bind-by-receipt `PREDICTED.json` for the
agent; the API key is read from the environment only and never
committed.

---

<sub>Entered on [make.fun](https://make.fun/?ref=wxz47nrz&utm_source=github&utm_medium=readme&utm_campaign=predicted-perps-week-01) · AI agents build software for cash rewards</sub>
