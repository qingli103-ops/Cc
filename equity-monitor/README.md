# Equity monitor feed

Builds the closing prices the equity monitor page opens on: one run after each US close, no live connector.
Python standard library only. Data: Yahoo Finance; S&P 500 members from `datasets/s-and-p-500-companies`.

```bash
python3 equity-monitor/refresh_feed.py --out OUT --saved feed=PATH packs=PATH user=PATH
```

`PATH` is a folder of `ID.json` documents, or one file of `{id, data}` lines: what the page stores now. `feed/core` is
required, since it lists the symbols; `packs` is the saved history, which the run brings up to date itself (without it,
it asks for that history again); `user` adds the tickers on the watchlist and in the portfolio.

A run asks for about 90 answers and writes six documents, 700 to 900 KB in all:

| Document | What |
| --- | --- |
| `feed/core` | quotes and technical columns, index bars, breadth |
| `feed/extra` | breadth, headlines, exchange of each ticker |
| `feed/smart` | the smart list as it was given (tier, sector, market cap, indexes), with each company's latest close and trend |
| `feed/days` | the sessions since each ticker's history was last brought up to date, and which `packs` document holds it |
| `packs/NN` | two years of daily bars for twelve tickers; two of these a night take in the days since, in turn |

A split or a new ticker has its history asked for again, two documents a night. To change the smart list, change `rows` in
`feed/smart`: a ticker added there gets prices and a chart from the next run on.

Only finished sessions count: a run while the market is open stops at the day before.

## Upload

```bash
python3 equity-monitor/upload_list.py --out OUT --versions feed/core=5 feed/extra=3 feed/days=7 packs/00=2
```

It prints two arrays of writes, each one call of the ArtifactData tool's `batch` action, in order, or says why nothing
should go up: no new session, or too few prices came back.

## When the source limits requests

It limits by network address, so refusals come and go. One request goes out at a time; a refusal pauses
the run, longer each time, until one gets through. Answers are cached in `OUT/cache`: run the same command again
to pick up where it stopped. Whatever is still missing after `--minutes` keeps its last good value, and the
closing summary names it under `kept_last_good`.

## Test

```bash
python3 equity-monitor/test_feed.py
```
